#!/usr/bin/env python3
"""Dump the entry table of a QTI Chromatix "Parameter Parser V3" sensormodule .bin."""
import struct, sys

def load(path):
    b = open(path, 'rb').read()
    tab_off, = struct.unpack_from('<I', b, 0xa4 + 8)   # 0xcc in the files seen
    data_off, = struct.unpack_from('<I', b, 0xb8)
    data_len, = struct.unpack_from('<I', b, 0xbc)
    n, = struct.unpack_from('<I', b, 0xc8 - 0)  # unused
    ents = []
    o = 0xcc
    while o + 56 <= data_off:
        idx, = struct.unpack_from('<I', b, o)
        if idx != len(ents) + 1:
            break
        name = b[o+4:o+36].split(b'\0')[0].decode('latin1')
        a, bb, c, off, size = struct.unpack_from('<IIiII', b, o + 36)
        ents.append((idx, name, a, bb, c, off, size))
        o += 56
    return b, data_off, ents

if __name__ == '__main__':
    b, d, ents = load(sys.argv[1])
    for idx, name, a, bb, c, off, size in ents:
        v = b[d+off:d+off+size]
        if c == -1:
            if size in (1, 2, 4, 8) and not (size > 1 and v.rstrip(b'\0').isascii() and v[:1].isalpha()):
                val = int.from_bytes(v, 'little')
                s = f'{val} (0x{val:x})'
            else:
                s = repr(v.split(b'\0')[0].decode('latin1')) if v[:1].isalpha() else v.hex()
            print(f'{idx:5d} {name} = {s}')
        else:
            print(f'{idx:5d} [{name}] a={a} b={bb} c={c} off=0x{off:x} size=0x{size:x}')
