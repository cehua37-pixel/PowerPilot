# F280049C 同步 Buck 实板参数卡说明

本目录存放实测对标所用的硬件平台参数卡（[f280049c_sync_buck.json](f280049c_sync_buck.json)）。

## 实板边界（严守 `docs/project_scope.md`）

- 本实验板卡为 **开环固定占空比控制（`control_mode = "open_loop"`）**。
- 实板示波器采样仅用于 **案例 A2 开环功率级对标**（稳态电压、输出纹波、开关频率、SW 过冲与振铃），**不能**用于声称闭环稳压、PM/GM 或闭环双向负载阶跃达标。

## 实验室核对清单

在实验室上电前/后按实物核对并填回参数卡（未核对项保持 `null` 或 `"TBD_LAB_VERIFY"`，严禁猜测）：

1. **ePWM 寄存器实值**：开关频率 `fsw_hz`、占空比指令 `duty_command`、上下管死区 `dead_time_hl_s` / `dead_time_lh_s`。
2. **功率级实物参数**：电感丝印与 100 kHz LCR 实测感量/DCR、输出电容型号/颗数/材质、上下管 MOSFET 型号。
3. **测试工况**：直流电源输入 `Vin`、万用表实测输出电容两端 `Vout_dmm_dc_v`、电子负载电流 `Iout`（或阻值）、室温。
