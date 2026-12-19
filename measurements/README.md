# F280049C 实板示波器采样归档规范（任务 42）

> **红线声明**：本目录只存放**真实 F280049C 同步 Buck 实板示波器采样**及其脱敏元数据。严禁用 SPICE 仿真波形或合成 CSV 冒充实板数据；`powerpilot bench validate` 默认拒绝任何 `data_origin != "real_oscilloscope"` 的输入。

## 目录与文件命名约定

每次实验室采样单独建一个不含个人姓名/学号的子目录：

```text
measurements/
└── f280049c_vin12v_iout2a_200khz_openloop/
    ├── metadata.json          # 必填：工况、ePWM 参数、探头设置、实板参数覆写
    ├── vout_ripple.csv        # 必填：输出电容两端 Vout 原始 CSV（建议 20 MHz 限带 + 短接地弹簧）
    ├── sw_node.csv            # 必填：SW 节点原始 CSV（建议全带宽 + 短接地弹簧）
    ├── scope_vout_ripple.png  # 建议：脱敏示波器截图
    └── scope_sw_node.png      # 建议：脱敏示波器截图
```

## 采样最低口径

- **窗口长度**：覆盖 **≥ 20 个完整开关周期**（200 kHz 下至少 `100 µs`）；
- **采样率**：单周期采样点 ≥ 25 点（200 kHz 下至少 `5 MSa/s`，推荐 `≥ 50 MSa/s`）；
- **Vout 直流均值**：若 `vout_ripple.csv` 采用 AC 耦合，必须在 `metadata.json` 中填写万用表实测 `vout_dmm_dc_v`；
- **探头接地**：优先使用短接地弹簧针，若使用鳄鱼夹须在 `ground_method` 如实标注 `alligator_lead`。

## 脱敏与一键校验命令

归档前确认 CSV 与截图中不含个人姓名、学号、本地用户名路径或未公开设备标识，然后在仓库根目录执行：

```powershell
.\.venv\Scripts\powerpilot.exe bench validate --dir measurements\<capture_id>
.\.venv\Scripts\powerpilot.exe bench align --dir measurements\<capture_id>
```
