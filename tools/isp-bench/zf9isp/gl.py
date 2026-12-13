"""Run the libcamera softisp debayer shaders with EGL (surfaceless) + GLES 2.

Mirrors src/libcamera/software_isp/debayer_egl.cpp and egl.cpp:
- shader sources are read at run time from the libcamera tree, prefixed with
  the same environment lines (pushEnv adds a trailing newline to each);
- the RAW buffer is a GL_LUMINANCE texture of stride x height bytes,
  GL_NEAREST, clamp to edge (texture unit 0);
- the LSC LUT is a 17x17 GL_RGBA texture, GL_LINEAR, clamp (unit 2);
- the output is an RGBA8 texture attached to an FBO (the phone imports the
  XRGB8888 dmabuf as DRM_FORMAT_ARGB8888, so R/G/B land in the same slots);
- glViewport(0, 0, width, height) of the INPUT with the projection matrix
  that scales by max(out/native) and translates by -(1 - scale): the output
  pixel (i, j) samples RAW pixel floor((i + 0.5) / scale), i.e. nearest
  decimation, no filtering, anchored at the top-left of the sensor frame.
"""
from __future__ import annotations

import os

os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
os.environ.setdefault("EGL_PLATFORM", "surfaceless")

import ctypes  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402
from OpenGL import EGL  # noqa: E402
from OpenGL import GLES2 as gl  # noqa: E402

from .frames import RawFrame, native_output_size  # noqa: E402,F401
from .tuning import LSC_GRID  # noqa: E402

FIRST_RED = {"BGGR": (1.0, 1.0), "GBRG": (0.0, 1.0), "GRBG": (1.0, 0.0), "RGGB": (0.0, 0.0)}

_ctx = None


def _context():
    global _ctx
    if _ctx is not None:
        return _ctx
    dpy = EGL.eglGetDisplay(EGL.EGL_DEFAULT_DISPLAY)
    major, minor = EGL.EGLint(), EGL.EGLint()
    if not EGL.eglInitialize(dpy, ctypes.pointer(major), ctypes.pointer(minor)):
        raise RuntimeError("eglInitialize failed (is EGL_PLATFORM=surfaceless honoured?)")
    EGL.eglBindAPI(EGL.EGL_OPENGL_ES_API)
    attrs = (EGL.EGLint * 3)(EGL.EGL_CONTEXT_CLIENT_VERSION, 2, EGL.EGL_NONE)
    ctx = EGL.eglCreateContext(dpy, None, EGL.EGL_NO_CONTEXT, attrs)
    if not ctx or not EGL.eglMakeCurrent(dpy, EGL.EGL_NO_SURFACE, EGL.EGL_NO_SURFACE, ctx):
        raise RuntimeError("cannot create a surfaceless GLES2 context")
    _ctx = (dpy, ctx)
    return _ctx


def gl_info() -> dict:
    _context()
    s = lambda e: ctypes.string_at(gl.glGetString(e)).decode()  # noqa: E731
    return {"renderer": s(gl.GL_RENDERER), "version": s(gl.GL_VERSION),
            "glsl": s(gl.GL_SHADING_LANGUAGE_VERSION)}


def _compile(kind, src: str) -> int:
    sh = gl.glCreateShader(kind)
    gl.glShaderSource(sh, [src])
    gl.glCompileShader(sh)
    if not gl.glGetShaderiv(sh, gl.GL_COMPILE_STATUS):
        log = gl.glGetShaderInfoLog(sh)
        log = log.decode() if isinstance(log, bytes) else log
        raise RuntimeError(f"shader compile failed:\n{log}\n--- source ---\n{src}")
    return sh


def _texture(unit: int, fmt, w: int, h: int, data, filt) -> int:
    tex = gl.glGenTextures(1)
    gl.glActiveTexture(gl.GL_TEXTURE0 + unit)
    gl.glBindTexture(gl.GL_TEXTURE_2D, tex)
    gl.glPixelStorei(gl.GL_UNPACK_ALIGNMENT, 1)
    gl.glTexImage2D(gl.GL_TEXTURE_2D, 0, fmt, w, h, 0, fmt, gl.GL_UNSIGNED_BYTE, data)
    gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MIN_FILTER, filt)
    gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MAG_FILTER, filt)
    gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_WRAP_S, gl.GL_CLAMP_TO_EDGE)
    gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_WRAP_T, gl.GL_CLAMP_TO_EDGE)
    return tex




class Debayer:
    """One compiled shader program; render() can be called for many frames."""

    def __init__(self, libcamera_tree: str | Path, bits: int = 10, lsc: bool = True,
                 defines: list[str] | None = None, frag: str | Path | None = None,
                 vert: str | Path | None = None):
        _context()
        sd = Path(libcamera_tree) / "src/libcamera/shaders"
        self.frag_path = Path(frag) if frag else sd / "bayer_1x_packed.frag"
        self.vert_path = Path(vert) if vert else sd / "identity.vert"
        env = ["#version 100", "#extension GL_OES_EGL_image_external: enable"]
        if lsc:
            env.append("#define APPLY_LSC")
        env.append({10: "#define RAW10P", 12: "#define RAW12P"}[bits])
        for d in defines or []:
            env.append(d if d.startswith("#") else "#define " + d.replace("=", " ", 1))
        # debayer_egl.cpp pushes APPLY_LSC and the output swizzle before the
        # RAW10P define; the order of #defines does not matter to GLSL.
        prefix = "".join(e + "\n" for e in env)
        self.env = env
        vs = _compile(gl.GL_VERTEX_SHADER, prefix + self.vert_path.read_text())
        fs = _compile(gl.GL_FRAGMENT_SHADER, prefix + self.frag_path.read_text())
        self.prog = gl.glCreateProgram()
        gl.glAttachShader(self.prog, vs)
        gl.glAttachShader(self.prog, fs)
        gl.glLinkProgram(self.prog)
        if not gl.glGetProgramiv(self.prog, gl.GL_LINK_STATUS):
            raise RuntimeError("link failed: " + str(gl.glGetProgramInfoLog(self.prog)))
        gl.glDeleteShader(vs)
        gl.glDeleteShader(fs)
        self.lsc = lsc

    def _loc(self, name: str) -> int:
        return gl.glGetUniformLocation(self.prog, name)

    def _set_uniform(self, name: str, value) -> bool:
        loc = self._loc(name)
        if loc < 0:
            return False
        v = np.asarray(value, dtype=np.float32)
        if v.shape == (3, 3):
            # debayer_egl.cpp uploads combinedMatrix.transpose() row-major with
            # transpose=GL_FALSE, so the GLSL mat3 equals the matrix itself.
            gl.glUniformMatrix3fv(loc, 1, gl.GL_FALSE, np.ascontiguousarray(v.T).ravel())
        elif v.shape == (4, 4):
            gl.glUniformMatrix4fv(loc, 1, gl.GL_FALSE, np.ascontiguousarray(v).ravel())
        elif v.ndim == 0 or v.size == 1:
            gl.glUniform1f(loc, float(v.ravel()[0]))
        elif v.size == 2:
            gl.glUniform2f(loc, *map(float, v.ravel()))
        elif v.size == 3:
            gl.glUniform3f(loc, *map(float, v.ravel()))
        elif v.size == 4:
            gl.glUniform4f(loc, *map(float, v.ravel()))
        else:
            gl.glUniform1fv(loc, v.size, v.ravel())
        return True

    def render(self, raw: RawFrame, params, out_size: tuple[int, int] = (1024, 768)) -> np.ndarray:
        """Return the RGB uint8 (h, w, 3) output for `raw` with `params`."""
        out_w, out_h = out_size
        width, height, stride = raw.width, raw.height, raw.stride
        native_w, native_h = native_output_size(width, height)
        gl.glUseProgram(self.prog)

        textures = []
        textures.append(_texture(0, gl.GL_LUMINANCE, stride, height,
                                 np.ascontiguousarray(raw.data), gl.GL_NEAREST))
        out_tex = _texture(1, gl.GL_RGBA, out_w, out_h, None, gl.GL_NEAREST)
        textures.append(out_tex)
        if self.lsc:
            textures.append(_texture(2, gl.GL_RGBA, LSC_GRID, LSC_GRID,
                                     np.ascontiguousarray(params.lsc_lut), gl.GL_LINEAR))
        unit = 3
        extra_units = {}
        for name, (arr, filt) in params.textures.items():
            a = np.ascontiguousarray(arr, dtype=np.uint8)
            if a.ndim == 2:
                a = np.repeat(a[..., None], 4, axis=2)
            elif a.shape[2] == 3:
                a = np.concatenate([a, np.full(a.shape[:2] + (1,), 255, np.uint8)], axis=2)
            a = np.ascontiguousarray(a)
            textures.append(_texture(unit, gl.GL_RGBA, a.shape[1], a.shape[0], a,
                                     gl.GL_LINEAR if filt == "linear" else gl.GL_NEAREST))
            extra_units[name] = unit
            unit += 1

        fbo = gl.glGenFramebuffers(1)
        gl.glBindFramebuffer(gl.GL_FRAMEBUFFER, fbo)
        gl.glFramebufferTexture2D(gl.GL_FRAMEBUFFER, gl.GL_COLOR_ATTACHMENT0,
                                  gl.GL_TEXTURE_2D, out_tex, 0)
        if gl.glCheckFramebufferStatus(gl.GL_FRAMEBUFFER) != gl.GL_FRAMEBUFFER_COMPLETE:
            raise RuntimeError("incomplete framebuffer")
        # The output texture must not stay bound to a sampler unit while it
        # is the render target.
        gl.glActiveTexture(gl.GL_TEXTURE1)
        gl.glBindTexture(gl.GL_TEXTURE_2D, 0)

        # --- setShaderVariableValues() ---
        bytes_per_pixel = 1
        shader_stride_pixels = width            # packed: shaderStridePixels_ = width_
        step = (bytes_per_pixel / (stride - 1), 1.0 / (height - 1))
        stride_factor = width / (shader_stride_pixels / bytes_per_pixel)
        scale = max(np.float32(out_w) / np.float32(native_w), np.float32(out_h) / np.float32(native_h))
        scale = np.float32(scale)
        trans = np.float32(-(1.0 - scale))
        proj = np.array([scale, 0, 0, 0, 0, scale, 0, 0, 0, 0, 1, 0, trans, trans, 0, 1],
                        dtype=np.float32)
        vco = np.array([[-1, -1], [-1, 1], [1, 1], [1, -1]], dtype=np.float32)
        tco = np.array([[0, 0], [0, 1], [1, 1], [1, 0]], dtype=np.float32)
        av = gl.glGetAttribLocation(self.prog, "vertexIn")
        at = gl.glGetAttribLocation(self.prog, "textureIn")
        gl.glBindBuffer(gl.GL_ARRAY_BUFFER, 0)
        gl.glEnableVertexAttribArray(av)
        gl.glVertexAttribPointer(av, 2, gl.GL_FLOAT, gl.GL_TRUE, 8, vco)
        gl.glEnableVertexAttribArray(at)
        gl.glVertexAttribPointer(at, 2, gl.GL_FLOAT, gl.GL_TRUE, 8, tco)

        gl.glUniform1i(self._loc("tex_y"), 0)
        self._set_uniform("tex_bayer_first_red", FIRST_RED[raw.order])
        self._set_uniform("tex_size", (width, height))
        self._set_uniform("tex_step", step)
        self._set_uniform("stride_factor", stride_factor)
        # RAW pixels between two adjacent output pixels (sharpening).
        self._set_uniform("sharpness_step", 1.0 / float(scale))
        loc = self._loc("proj_matrix")
        if loc >= 0:
            gl.glUniformMatrix4fv(loc, 1, gl.GL_FALSE, proj)
        if self.lsc and self._loc("lsc_tex") >= 0:
            gl.glUniform1i(self._loc("lsc_tex"), 2)
        for k, v in params.uniform_values().items():
            self._set_uniform(k, v)
        unknown = []
        for k, v in params.uniforms.items():
            if not self._set_uniform(k, v):
                unknown.append(k)
        for name, u in extra_units.items():
            loc = self._loc(name)
            if loc >= 0:
                gl.glUniform1i(loc, u)
            else:
                unknown.append(name)
        if unknown:
            print(f"warning: shader has no active uniform(s): {', '.join(unknown)}")

        gl.glViewport(0, 0, width, height)
        gl.glClearColor(0, 0, 0, 0)
        gl.glClear(gl.GL_COLOR_BUFFER_BIT)
        gl.glDrawArrays(gl.GL_TRIANGLE_FAN, 0, 4)
        err = gl.glGetError()
        if err != gl.GL_NO_ERROR:
            raise RuntimeError(f"draw failed: GL error 0x{err:x}")
        gl.glPixelStorei(gl.GL_PACK_ALIGNMENT, 1)
        img = np.zeros((out_h, out_w, 4), dtype=np.uint8)
        gl.glReadPixels(0, 0, out_w, out_h, gl.GL_RGBA, gl.GL_UNSIGNED_BYTE, img)

        gl.glBindFramebuffer(gl.GL_FRAMEBUFFER, 0)
        gl.glDeleteFramebuffers(1, np.array([fbo], dtype=np.uint32))
        gl.glDeleteTextures(len(textures), np.array(textures, dtype=np.uint32))
        # Row 0 of the FBO is row 0 of the phone's output buffer.
        return np.ascontiguousarray(img[:, :, :3])
