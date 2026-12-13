# Camera (AI2202) — survey 2026-12-06

Sources: stock dtbo 04 (PR2, board-id 0x42) and the stock base DT,
stock vendor.img /lib64/camera, docs/hw/pmic-regulators.md (live.dts), kernel linux-perpetua 7.3.

## Sensors
| slot | role | sensor (camx module) | CSIPHY | CCI | MCLK / reset GPIO | supplies |
|---|---|---|---|---|---|---|
| cam-sensor0 (and 3 = 2nd source) | rear main 50 MP, gimbal OIS | Sony IMX766 (`imx766_d`/`_r`, 12m binned variants) | 0 | cci0 master 0 | MCLK0 gpio100, reset gpio25 | vio pm8010i_l1, vana pm8010i_l3, custom1 pm8010i_l6, vdig pm8010j_l6, vaf pm8010i_l7, custom2 pm8010j_l5 |
| cam-sensor2 | rear ultrawide 12 MP | Sony IMX363 (`imx363_d`) | 1 | cci0 master 1 | MCLK1 gpio101, reset gpio24 | vio pm8010j_l6, vana pm8010i_l4, vdig pm8010i_l2, vaf pm8010i_l5 |
| cam-sensor1 | front 12 MP | Sony IMX663 (`imx663_d`/`_r`) | 3 | cci1 master 0 | MCLK3 gpio103, reset gpio120 | vana pm8010j_l1, vdig pm8010j_l4, vio pm8010j_l6, vaf pm8010j_l7 |
MCLK 19.2 MHz on all. Extras: OIS Rohm BU63169GWZ (CCI 0x24, cci0 m0), actuators per sensor, EEPROMs
(GT24P128C2CSLI on IMX766, M24C64X on IMX363/IMX663), 4 camera-flash nodes, ToF/polar irs2381c module present in vendor.

## SoC side
Titan 680: vfe680_110 x3 + vfe-lite x2, csid680_110 x3 + lite x2, csiphy v2.1.3 x6, sfe680, 2 CCI, camcc.
Mainline 7.3: camcc-sm8450 incl. qcom,sm8475-camcc (DT node in sm8450.dtsi); CCI nodes in sm8450.dtsi;
CAMSS has vfe/csid 680 ops (used by x1e80100), but NO sm8450 resources/compatible and no camss node in sm8450.dtsi.
PM8010 RPMh regulators driver exists (qcom,pm8010-rpmh-regulators); AI2202 DT does not declare pmic-id i/j yet.
No mainline driver for IMX766 / IMX363 / IMX663. IMX363: out-of-tree driver in sdm670-mainline/sdm845 trees
(Pixel 3/3a, Poco F1); libcamera has IMX363 helper patches.

## Plan (smallest first)
1. DT: pm8010 i/j RPMh regulators, camcc sm8475, cci0/cci1 + pins; probe-read sensor chip IDs over CCI (i2cdetect/i2ctransfer).
2. CAMSS sm8450/8475 resources (from stock regs/clocks/irqs/icc) + csiphy 2.1.3 lane init; TPG test pattern first (no sensor).
3. IMX363 ultrawide with the sdm670-mainline driver (adjust regulators/clock), raw Bayer capture; then libcamera SoftISP -> Snapshot in Phosh.
4. IMX663 front / IMX766 main: new drivers from the camx sensormodule register tables; OIS/actuator later.

## Findings 2026-12-07 (T12)
- Stock camx modules decoded with `tools/camx-sensormodule/` (dump.py: entry table; regsettings.py: register
  blocks). The decoded outputs are not published: they come from the stock vendor.img.
- Slave info (sensorDriverData record): IMX766 8-bit 0x52 = **7-bit 0x29**, ID 0x0766 @0x0016;
  IMX363 0x34 = **0x1a**, ID 0x0363; IMX663 0x34 = **0x1a**, ID 0x0663. 16-bit register addresses.
- IMX766 is **C-PHY, 3 trios** (stock init writes 0x0111 = 3, laneAssign 0x210). IMX363/IMX663 D-PHY 4 lanes.
- IMX363 analogue gain = 512 / (512 - reg) (stock regToRealGain). Stock init sets 0x0101 = 3 (H+V mirror).
- IMX363 stock modes: 4032x3024@30 (VT 550.4 Mpix/s, link 652.8 MHz), 2016x1136 2x2 bin @120
  (VT 463.36 Mpix/s, link 560 MHz) among others.
- Rail mapping by voltage (stock names are misleading): IMX766 DVDD pm8010i_l1 1.1 V, AVDD i_l3 2.8 V,
  DOVDD j_l6 1.8 V, extra i_l6 1.8 V ("custom1") and j_l5 2.8 V ("custom2"); IMX663 DVDD j_l1 1.1 V,
  AVDD j_l4 2.8 V, DOVDD j_l6; IMX363 DVDD i_l2 (0.952-1.144 V, we use 1.05 V), AVDD i_l4, DOVDD j_l6.
- SoC side reuses the liuqin SM8475 port (github.com/yzddmr6/linux-sm8450-liuqin, camera by reisa):
  camcc SM8475 GDSC/RCG fixes, CAMSS `qcom,sm8475-camss` (CSIPHY0-3, CSID0, IFE0), CSIPHY 2.1.3 D-PHY.
  C-PHY 2.1.3 lane table added by us from the downstream `cam_csiphy_2_1_3_hwreg.h`.
