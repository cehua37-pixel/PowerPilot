# PowerPilot

开关电源智能设计与仿真优化助手 · AI Agent 赛道

#嘉立创EDA AI生态热身赛

PowerPilot 面向同步 Buck 降压电源的设计和调试。首版从两个问题出发。

- **按指标正向生成**　给定输入范围、输出要求与纹波上限，计算功率级参数，生成工程与仿真网表，逐项验证设计目标。
- **存量工程故障诊断修复**　从已有嘉立创 EDA 工程复现异常，根据波形和电路机理提出改动，在副本中回写参数并以同一工况复验。

阶段 1–3 已验收通过。已验证本地工具链、EDA 试读、开环 Buck 示例、确定性功率级设计计算和[双仿真器自动复核](docs/spice_compatibility.md)。EDA 联动回写、实板对标、闭环补偿和 Agent 入口留待后续阶段。参阅[项目范围](docs/project_scope.md)、[验收清单](ACCEPTANCE.md)和[贡献规范](docs/CONTRIBUTING.md)。

## 一键运行同步 Buck

按 [环境搭建](docs/env_setup.md) 完成可编辑安装，确保能定位 `ngspice_con.exe`。在仓库根目录运行以下 PowerShell 命令，无需模型密钥。

```powershell
.\.venv\Scripts\powerpilot.exe demo-buck
```

等价脚本为 `.\.venv\Scripts\python.exe examples/phase1_buck_demo.py`。终端打印稳态摘要及 HTML 绝对路径。每次在 `runs/phase1_buck/<时间戳>/` 留存 `buck_minimal.cir`、`stdout.log`、`stderr.log`、`buck_minimal.raw`、`metrics.json` 和 `waveform.html`。双击 HTML 即可离线对比启动全过程与末 20 周期，拖动放大、双击复位。

[网表模板](templates/netlists/buck_minimal.cir) 采用 16 µH、47 µF、1.6667 Ω 负载。按 3 A 补偿开关导通电阻与电感 DCR 的压降，固定占空比约 42.417%。最大步长 25 ns，仿真 2 ms。末 100 µs 实测约 5.00017 V、3.00056 A，纹波为 15.586 mV pp 和 0.91868 A pp。模型无软启动、无死区，启动峰值约 7.56 V 和 9.41 A。该示例仅验证开环仿真流程。

## 功率级设计计算书 (`powerpilot design`)

阶段 2 确定性电源计算引擎支持离线完成多输入点稳态占空比与 CCM/DCM 边界求解、L/Cout/Cin/MOSFET 解析计算与溯源器件匹配、分项损耗建模与分级裕量预警，输出可复算的 JSON 与中文 Markdown 计算书（无需联网或模型密钥）。

```powershell
# 默认标称工况：9～16 V（标称 12 V）-> 5 V / 3 A，200 kHz
.\.venv\Scripts\powerpilot.exe design

# 自定义宽输入 / 负载工况（所有 CLI 数值均为 SI 基本单位）
.\.venv\Scripts\powerpilot.exe design --vin-min 20 --vin-nom 24 --vin-max 36 --vout 5 --iout 6 --fsw 200000 --vout-ripple 0.05

# 使用自定义规格 JSON、外部已核验器件库 JSON 及指定输出目录
.\.venv\Scripts\powerpilot.exe design --spec-json spec.json --catalog-json verified_parts.json --out-dir runs/my_design
```

等价示例脚本为 `.\.venv\Scripts\python.exe examples/phase2_buck_design.py`。默认在 `runs/phase2_design/<时间戳>/` 下生成 `design_report.json`（严格无 `NaN/Inf` 的 SI 单位结构化快照）与 `design_report.md`（包含输入约束、模型假设与未计入损耗边界、多点占空比/纹波、选型溯源、损耗拆解及分级预警表）。

## 开环功率级自动仿真 (`powerpilot simulate`)

在仓库根目录确认能定位 `ngspice_con.exe` 和 `LTspice.exe`，然后运行全套仿真。默认使用阶段 2 的标称设计，无需预先生成计算书。

```powershell
.\.venv\Scripts\powerpilot.exe simulate --suite full
```

全套覆盖理想基准、寄生与死区、宽输入和负载扫描、双向阶跃、软硬启动对照及 LTspice 交叉复核。每次在 `runs/phase3_sim/<时间戳>/` 生成 `sim_report.md` 和 `sim_report.json`，可从报告追溯到每个工况的网表、日志、RAW 和指标。也可用 `--design-json` 指定阶段 2 生成的 `design_report.json`。

阶段 3 终验的 15 个工况均执行成功。16 V 输入时低边 MOSFET 峰值 25.144 V 超过 24 V 降额限值，开环双向阶跃也超限。闭环性能和实板效率仍待验证。

## 设计基准与验证方式

标称设计为 12 V 输入、5 V / 3 A 输出、200 kHz 开关频率，验证范围为 9～16 V。目标包括输出纹波 ≤ 50 mV pp、电感电流纹波约 0.9 A pp、满载效率 ≥ 90%、PM ≥ 45°、GM ≥ 10 dB。1 A ↔ 3 A 阶跃的过冲与跌落限于 ±5%，恢复时间 ≤ 200 µs。

大模型负责理解需求和调用工具，确定性模块负责计算、仿真、判定和保存证据。现已支持 ngspice 批处理和 LTspice 交叉验证，后续计划通过嘉立创 EDA 专业版 CLI 读写工程副本。已有 F280049C 开环实板仅用于对标。最终以三个案例展示稳态与实板对标、宽输入故障修复、双向阶跃与模数补偿。

## Windows 本地检查

在仓库根目录打开 PowerShell。首次使用请按 [环境搭建与锁定安装](docs/env_setup.md) 创建虚拟环境。全量测试会实际运行两个仿真器，需提前安装并使其可定位。无需激活脚本或模型密钥。

```powershell
git branch --show-current
.\.venv\Scripts\python.exe --version
.\.venv\Scripts\powerpilot.exe --version
.\.venv\Scripts\python.exe -m pytest -q -s
```

预期可见当前分支、Python 版本、PowerPilot 版本及各核心包版本，所有测试均应通过。在已安装工具的机器上，可另行检查可执行文件路径。

```powershell
Get-Command ngspice_con.exe, LTspice.exe, lceda-pro.exe | Select-Object Name, Source
```

如果安装前打开的终端找不到命令，可新开 PowerShell，或执行以下命令补载当前用户的 PATH。它仅作用于当前会话。若仍有缺项，先检查安装路径和对应的可执行文件。

```powershell
$env:Path += ';' + (Get-ItemPropertyValue -Path 'HKCU:\Environment' -Name Path)
Get-Command ngspice_con.exe, LTspice.exe, lceda-pro.exe | Select-Object Name, Source
```

[测试工程索引](templates/sample_test/sample_test.eprj3) 与同目录的 `sch/`、`pcb/`、`panel/` 需一同保留。使用嘉立创 EDA 专业版半离线模式打开索引，可查看 LC 输出滤波和 MOSFET 可切换负载电路。该样例用于检查位号、网络和工程读取，不承担完整 5 V / 3 A 同步 Buck 的性能验收。

全量测试还会调用嘉立创 EDA 专业版的内置 CLI。参阅 [CLI 实测与校验限制](docs/eda_cli_probe.md) 和 [字段映射](docs/eprj3_schema.md)。只读提取器件清单可直接运行以下命令。

```powershell
.\.venv\Scripts\python.exe -X utf8 -c "from powerpilot.eda.eprj3_reader import read_eprj3; print([(c.designator, c.value, c.lcsc) for c in read_eprj3('templates/sample_test')])"
```

若 PATH 中找不到仿真器，可在本地 `.env` 中分别设置 `POWERPILOT_NGSPICE_EXE` 和 `POWERPILOT_LTSPICE_EXE` 指向对应的可执行文件。每次测试独立保存网表、日志、原始波形和 JSON 指标。`runs/` 默认不入库。

## 目录导航

| 路径 | 职责 |
| --- | --- |
| `src/powerpilot/design/`、`control/` | 功率级设计、选型约束、模拟和数字补偿 |
| `src/powerpilot/eda/` | 工程副本、位号和网络映射、回写与回读 |
| `src/powerpilot/simulation/`、`analysis/`、`optimization/` | 仿真适配、波形测量、物理归因和成对复验 |
| `src/powerpilot/agent/`、`mcp_server/`、`.skills/powerpilot/` | 需求解析、工具接口和操作指引 |
| `src/powerpilot/report/` | 指标、图表与 Plotly 交互式 HTML 报告 |
| `models/`、`templates/` | 可分发的器件模型及电路与工程模板 |
| `examples/`、`tests/`、`benchmarks/multi_model/` | 复现案例、回归测试与跨厂商评测 |
| `hardware/`、`measurements/` | 板卡说明、采样条件和脱敏实测证据 |
| `docs/` | 项目边界与协作约定 |

## 阶段路线图

| 阶段 | 交付目标 |
| --- | --- |
| 1 · 环境与骨架 | 仓库、工具链、Buck 最小示例与 EDA 试读记录 |
| 2 · 设计计算 | 具备单位校验、约束和裕量说明的计算书 |
| 3 · 自动仿真 | 多工况网表、波形、指标及双仿真器复核 |
| 4 · EDA 与采样 | 工程双向联动、差异核对与实板开环采样 |
| 5 · 控制与优化 | 裕度、补偿、阶跃复验与 F280049C 头文件 |
| 6 · Agent 与多模型 | MCP 或 Skill 接入、固定案例跨厂商评测 |
| 7 · 报告与界面 | 可追溯的离线 HTML 报告和轻量演示入口 |
| 8 · 封版与提交 | 三案例复现、验收表、演示视频与提交记录 |

## 许可

项目原创代码采用 [MIT 许可证](LICENSE)。第三方模型、元件库与工具生成的附带资料遵循其原有授权。
