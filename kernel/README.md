# Kernel

`patches/` holds the camera series (`git am`).

Base: [linux-perpetua](https://github.com/denialwm/linux-perpetua)
`perpetua/v7.3` plus the AI2202 board support (SM8475 dtsi, the
`sm8475-asus-ai2202.dts` board file, display, audio, modem, ...). The
device-tree patches touch `sm8475-asus-ai2202.dts`, so they need that
board file. The driver, CAMSS, CCI, camcc and binding patches apply to
plain `perpetua/v7.3`.

Contents, in order:

- camcc-sm8450: SM8475 GDSC and RCG fixes
- CAMSS: SM8475 support and binding, SM8450 C-PHY lane settings
  (CSIPHY 2.1.3), C-PHY selection in CSID 680
- i2c: qcom-cci: retry a transfer once after a queue timeout
- drivers: Sony IMX363, IMX766, IMX663; onsemi LC898249/LC898262 VCM
- AI2202 DT: PM8010 camera rails, CCI, CAMSS, the three sensors,
  lens actuators, rear flash LED, rotation

Kernel config (all built in on the phone):

```
CONFIG_SM_CAMCC_8450=y
CONFIG_I2C_QCOM_CCI=y
CONFIG_VIDEO_QCOM_CAMSS=y
CONFIG_VIDEO_IMX363=y
CONFIG_VIDEO_IMX663=y
CONFIG_VIDEO_IMX766=y
CONFIG_VIDEO_LC898249=y
CONFIG_LEDS_QCOM_FLASH=y
```
