# PowerPilot

开关电源智能设计与仿真优化助手 · AI Agent 赛道

#嘉立创EDA AI生态热身赛

PowerPilot 面向同步 Buck 降压电源的设计和调试。首版从两个问题出发。

- **按指标正向生成**　给定输入范围、输出要求与纹波上限，计算功率级参数，生成工程与仿真网表，逐项验证设计目标。
- **存量工程故障诊断修复**　从已有嘉立创 EDA 工程复现异常，根据波形和电路机理提出改动，在副本中回写参数并以同一工况复验。

当前进度为阶段 1 的仓库初始化。已提供工程骨架、验收口径与 EDA 测试工程。设计引擎、自动仿真和 Agent 入口尚未实现。可从 [项目范围](docs/project_scope.md)、[验收清单](ACCEPTANCE.md) 和 [贡献规范](docs/CONTRIBUTING.md) 开始。

## 设计基准与验证方式

标称设计为 12 V 输入、5 V / 3 A 输出、200 kHz 开关频率，验证范围为 9～16 V。目标包括输出纹波 ≤ 50 mV pp、电感电流纹波约 0.9 A pp、满载效率 ≥ 90%、PM ≥ 45°、GM ≥ 10 dB。1 A ↔ 3 A 阶跃的过冲与跌落限于 ±5%，恢复时间 ≤ 200 µs。

大模型负责理解需求和调用工具，确定性模块负责计算、仿真、判定和保存证据。计划用 ngspice 批处理、LTspice 交叉验证、嘉立创 EDA 专业版 CLI 读写工程副本。已有 F280049C 开环实板仅用于对标。最终以三个案例展示稳态与实板对标、宽输入故障修复、双向阶跃与模数补偿。

## Windows 本地检查

在仓库根目录打开 PowerShell。优先使用 Windows Python 启动器，避免误用 Microsoft Store 的占位程序。当前可检查包结构，不需要模型密钥。

```powershell
git branch --show-current
py -3 --version
py -3 -B -c "import sys, importlib; sys.path.insert(0, 'src'); names='design control eda simulation analysis optimization agent mcp_server report'.split(); [importlib.import_module('powerpilot.'+n) for n in names]; print(len(names), 'packages OK')"
```

预期可见 `main`、Python 3 的版本号及 `9 packages OK`。在已安装工具的机器上，可另行检查可执行文件路径。

```powershell
Get-Command ngspice_con.exe, LTspice.exe, lceda-pro.exe | Select-Object Name, Source
```

如果安装前打开的终端找不到命令，可新开 PowerShell，或执行以下命令补载当前用户的 PATH。它仅作用于当前会话。若仍有缺项，先检查安装路径和对应的可执行文件。

```powershell
$env:Path += ';' + (Get-ItemPropertyValue -Path 'HKCU:\Environment' -Name Path)
Get-Command ngspice_con.exe, LTspice.exe, lceda-pro.exe | Select-Object Name, Source
```

[测试工程索引](templates/sample_test.eprj3) 与 `templates/sch/`、`templates/pcb/`、`templates/panel/` 需一同保留。使用嘉立创 EDA 专业版半离线模式打开索引，可查看 LC 输出滤波和 MOSFET 可切换负载电路。该样例用于检查位号、网络和工程读取，不承担完整 5 V / 3 A 同步 Buck 的性能验收。

`.env.example` 只列出预留的配置名。未来使用时把私有值放在本地 `.env`。每次运行应独立保存输入、网表、日志、原始波形和 JSON 指标。`runs/` 默认不入库，公开案例另附脱敏材料与复现命令。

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
