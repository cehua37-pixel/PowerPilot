# PowerPilot 验收清单

按 [首版范围与测量口径](docs/project_scope.md) 核验。阶段、指标和案例分开勾选。阶段 1 通过限于本地工具链与标称开环示例，完整案例及闭环性能仍须独立验证。

- 状态使用 `[ ] 待验证`、`[ ] 进行中`、`[ ] 未通过`、`[ ] 证据不足` 或 `[x] 通过`。未冻结的判据标注“待确认”。
- “自动验证命令”填写从仓库根目录可执行的 PowerShell 命令。尚无实现时留“待实现”。涉及实板时另附采集步骤和离线复算命令。
- “实测数值”须区分计算、仿真、实板与模型评测，注明单位、工况、运行 ID 和证据位置。`—` 表示尚无记录，不代表零或已通过。
- “关联 Commit”填写被测代码的提交哈希。保存原始证据和脱敏后的复现材料索引，每次复验追加记录，不覆盖旧结果。

## 阶段 1–8

| 阶段 | 完成条件 | 状态 | 自动验证命令 | 实测数值 | 关联 Commit |
| --- | --- | --- | --- | --- | --- |
| 1 · 环境与骨架 | 任务 01–10，含双仿真器 RC、EDA 试读和开环 Buck 离线报告 | [x] 通过 | `.\.venv\Scripts\powerpilot.exe demo-buck` | 5.00017 V / 3.00056 A，15.586 mV pp / 0.91868 A pp，CCM，20 项测试通过 | `1d7138f`，分项见下 |
| 2 · 设计计算 | 校验输入与单位，计算占空比、L/C、器件应力和裕量，可复算标称值选择 | [x] 通过 | `.\.venv\Scripts\powerpilot.exe design` 及 `.\.venv\Scripts\python.exe -m pytest -q` | 计算：标称 12 V 耦合 `D_loss=0.42357`、`dIL=0.9145 A (30.48%)`、16 V `Vout` 精确 RC 纹波 `16.62 mV pp`（上界 `18.70 mV pp`）、输入电容覆盖 `D=0.5` 最坏 `1.509 A @ 10.17 V`、建模效率上界 `97.27%`（16 V 最坏 `97.02%`，不含 36 mW 栅驱动及板级寄生），`15 PASS / 2 WARN / 0 FAIL`，87 项测试通过 | `6e6b3d0`，分项见下 |
| 3 · 自动仿真 | 参数化网表、批处理、波形解析、指标 JSON 与 LTspice 复核可追溯，失败可定位 | [x] 通过 | `.\.venv\Scripts\powerpilot.exe simulate --suite full` 及 `.\.venv\Scripts\python.exe -m pytest -q` | 仿真（开环功率级）：15/15 执行成功、全套稳态收敛；理想基准 vs L1 最大偏差 `0.2167%`；标称寄生 `Vout=4.98123 V`、`ESR` 反演 `2.000 mΩ`（`capacitive_dominant`，`R²=0.99974`）；双端 `ngspice` vs `LTspice` `agreement_pass=True`（最大必验偏差 `0.8039%`）；软启动过冲降 `97.01%` / 冲击电流降 `59.20%`；保留 `16 V` `ls_vds_v=FAIL`（`25.144 V > 24 V`）、开环阶跃超限、端点 `il_ripple_ratio` 及 `Cin` 刚性源边界；`186` 项测试通过 | `cd8a5c8`，分项见下 |
| 4 · EDA 与实测 | 真实工程读写、原件保护、差异和回读验证通过，开环实板数据可对齐 | [ ] 待验证 | 待实现 | — | — |
| 5 · 控制与优化 | 模数补偿、环路裕度、阶跃与调参复验有成对证据，头文件系数可核对 | [ ] 待验证 | 待实现 | — | — |
| 6 · Agent 与多模型 | 两入口可经 MCP 或 Skill 调用，固定案例跨厂商复测，无模型时引擎可独立运行 | [ ] 待验证 | 待实现 | — | — |
| 7 · 报告与界面 | 生成可离线打开的 Plotly HTML，指标可回溯原始证据，异常与限制明确 | [ ] 待验证 | 待实现 | — | — |
| 8 · 封版提交 | 干净环境复现 A/B/C，公开仓库、中文说明、验收表、视频、话题与提交回执齐全 | [ ] 待验证 | 待实现 | — | — |

### 阶段 1 · 2026-12-18 验收记录

在仓库根目录的 PowerShell 中先执行 `$py = '.\.venv\Scripts\python.exe'`。表中 Commit 指可复验对应功能的提交。报名由参赛者确认，公开仓库不保存个人回执。

| 任务 | 状态 | 自动验证命令 | 实测数值 | 关联 Commit |
| --- | --- | --- | --- | --- |
| 01 首版范围 | [x] 通过 | `Get-Content docs/project_scope.md -Encoding UTF8` | 同步 Buck，2 个入口、3 个案例 | `944330c` |
| 02 报名与清单 | [x] 通过 | `Get-Content ACCEPTANCE.md -Encoding UTF8` | 已报名，8 阶段清单，报名状态由本人确认 | `944330c` |
| 03 Git 与协作 | [x] 通过 | `git ls-remote origin refs/heads/main` | origin 的 main 可读，MIT 许可 | `944330c` |
| 04 工程骨架与脱敏 | [x] 通过 | 见下方骨架检查 | 9 个子包导入，4 条忽略路径命中 | `944330c` |
| 05 Python 与锁文件 | [x] 通过 | `& $py -m pytest -q tests/test_env_imports.py` | Python 3.10.7，84 项锁定，pip check 通过 | `db907d0` |
| 06 ngspice RC | [x] 通过 | `& $py -m pytest -q tests/test_spice_smoke.py::test_ngspice_rc` | 47，10 ms 时 11.999454664 V | `5e36a27` |
| 07 LTspice RC | [x] 通过 | `& $py -m pytest -q tests/test_spice_smoke.py::test_ltspice_rc` | 26.1.1，10 ms 时 11.999454498 V | `5e36a27` |
| 08 EDA CLI | [x] 通过 | `lceda-pro doctor`，见 [CLI 记录](docs/eda_cli_probe.md) | 4.1.128.eafc08c8，4 个记录流，0 错误、3 警告 | `7203094` |
| 09 工程只读解析 | [x] 通过 | `& $py -m pytest -q tests/test_eprj3_reader.py` | sample_test 读出 7 个器件 | `7203094` |
| 10 Buck 端到端 | [x] 通过 | `.\.venv\Scripts\powerpilot.exe demo-buck` | 12 V、200 kHz、2 ms、90,323 点，离线 HTML 11,458,013 字节 | `1d7138f` |

本次运行 `runs/phase1_buck/20261218_010211_711391/` 保存网表、日志、RAW、JSON 与 HTML。重跑会生成新目录。末 1.9～2.0 ms 共 20 周期，均值按时间积分，纹波取全窗峰峰值。启动峰值约 7.56 V、9.41 A，未建模软启动与死区。闭环稳压、效率、阶跃、宽输入和实板结果均待验证。

全量复验通过 `& $py -m pytest -q`（20 passed）及 `.\.venv\Scripts\ruff.exe check src tests`（无问题）。

### 阶段 1 的骨架检查

在仓库根目录执行。以下命令仅验证 Git 和包结构，不能替代仿真或 EDA 功能验收。`git check-ignore` 应列出四条路径，最后一条命令应只列出 `.env.example`。

```powershell
git branch --show-current
git diff --check HEAD
py -3 -B -c "import sys, importlib; sys.path.insert(0, 'src'); names='design control eda simulation analysis optimization agent mcp_server report'.split(); [importlib.import_module('powerpilot.'+n) for n in names]; print(len(names), 'packages OK')"
git check-ignore --no-index -- '.env' '.env.local' 'runs/demo/data.raw' '~$.docx'
git ls-files -- '.env*' '*.key' '*secret*' '*.docx' '*.raw' '*.log' '*.fft' '*.net'
```

### 阶段 2 · 2026-12-18 验收记录

在仓库根目录的 PowerShell 中先执行 `$py = '.\.venv\Scripts\python.exe'`。表中数值均标注“计算：”以区别于后续阶段的仿真与实板实测。

| 任务 | 状态 | 自动验证命令 | 实测数值 | 关联 Commit |
| --- | --- | --- | --- | --- |
| 11 SI 单位设计与校验 Schema | [x] 通过 | `& $py -m pytest -q tests/test_design_schema_and_op.py` | 45 passed；`BuckDesignSpec` / `BuckModelAssumptions` / `DeratingPolicy` 全 SI 单位、`extra="forbid"`、严格拦截 `NaN/Inf` 与电压/死区冲突 | `00808f8` |
| 12 多输入点占空比与 CCM/DCM | [x] 通过 | `& $py -m pytest -q tests/test_design_schema_and_op.py` | 计算：9 / 12 / 16 V 理想占空比 `5/9`、`5/12`、`5/16`；代入阶段 1 `demo-buck` 参数 12 V 得 `D_loss=5.09/12`、`dIL=0.91593 A`；轻载 `0.3 A` 判别 `DCM_OR_FCCM_REVERSAL` | `00808f8` |
| 13 电感计算与 E24 对齐选型 | [x] 通过 | `& $py -m pytest -q tests/test_design_catalog.py tests/test_design_sizing.py` | 计算：标称耦合 `L_target=16.26 µH`、E24 最近 `16 µH` / 向上 `18 µH`，自动选 `IND-E24-16U-8A`（16 V 负容差峰值 `3.677 A`，Isat 利用率 `38.70%`）；5 A / 6 A 灵敏度自动升档 | `91c7f74`、`c1433d7` |
| 14 输出电容 ESR/容性拆解与偏压选型 | [x] 通过 | `& $py -m pytest -q tests/test_design_catalog.py tests/test_design_sizing.py` | 计算：`esr_max=23.09 mΩ`、`c_min_ripple=27.06 µF`、`c_dyn_ref=51.20 µF`；自动选 `2x CAP-MLCC-22U-25V-1210-X7R`（5 V 偏压 `0.930`、`C_eff=40.92 µF`），16 V 精确 RC `16.62 mV pp` / 上界 `18.70 mV pp` | `91c7f74`、`c1433d7` |
| 15 输入电容与宽输入 `D=0.5` 最坏点 | [x] 通过 | `& $py -m pytest -q tests/test_design_sizing.py` | 计算：自动捕获 `D=0.5` 最坏点（`10.17 V` 处 `1.509 A >= 1.5 A`，高于 9 V 离散点），`c_in_min=22.32 µF`；自动选 `2x CAP-MLCC-22U-25V-1210-X7R`（16 V 耐压利用率 `64.00%`）；24～36 V 灵敏度自动升档 50 V | `c1433d7` |
| 16 MOSFET 应力与溯源器件库映射 | [x] 通过 | `& $py -m pytest -q tests/test_design_catalog.py tests/test_design_sizing.py` | 计算：计振铃 `Vds_ring=20.00 V`，HS 最坏 `2.260 A @ 9 V`、LS 最坏 `2.492 A @ 16 V`；自动选 `MOS-N-30V-10M-PDFN3X3` / `MOS-N-30V-6M-PDFN5X6`；`sample_test` 3 颗 `verified_eprj3` 料号零漂移，模板项全部 `lcsc=None` | `91c7f74`、`c1433d7` |
| 17 MOSFET 导通 / 开关 / 死区损耗 | [x] 通过 | `& $py -m pytest -q tests/test_design_losses_and_margins.py` | 计算：固定参数手算对照 `rel=1e-6` 通过，双边沿死区损耗 CCM 对称退化 `2*Vf*Iout*td*fsw`；标称 12 V 导通 `48.02 + 39.21 mW`、HS 开关 `63.70 mW`、死区 `45.00 mW` | `4c7da8b` |
| 18 磁性/电容损耗、效率与未计入边界 | [x] 通过 | `& $py -m pytest -q tests/test_design_losses_and_margins.py` | 计算：标称 12 V 建模总损 `420.92 mW`（效率上界 `97.27%`），16 V 最坏 `460.35 mW`（`97.02%`）；独立列示 `p_gate_drive_ref_w=36.00 mW` 且披露 5 类未计入损耗边界 | `4c7da8b` |
| 19 分级裕量与降额预警校核 | [x] 通过 | `& $py -m pytest -q tests/test_design_losses_and_margins.py` | 计算：17 项校核零硬编码魔法数；标称自动选型 `15 PASS / 2 WARN (light_load_mode, catalog_provenance_notice) / 0 FAIL`；`sample_test` 负样本准确触发电感 Isat/Irms/纹波 `FAIL` 并给建议 | `4c7da8b` |
| 20 耦合计算引擎、计算书与 CLI | [x] 通过 | `.\.venv\Scripts\powerpilot.exe design` 及 `& $py -m pytest -q tests/test_design_report_and_cli.py` | 计算：闭环耦合复算逐位自洽，输出无 `NaN/Inf` 的 `design_report.json` 与 6 章节 `design_report.md`；20～36 V / 6 A 灵敏度联动及 `--iout` 友好同步通过 | `6e6b3d0` |

本次运行 `runs/phase2_design/20261218_162014_479109/` 生成 `design_report.json` 与 `design_report.md`（重跑会生成新目录，`runs/` 默认不入库）。阶段 2 为纯确定性解析/集总模型计算结果，默认选型器件为 `template_estimate`（`lcsc=None`，投板与 BOM 定型前须替换为本地核验数据手册料号），建模效率为不含栅极驱动（36.00 mW 参考）、控制器静态功耗、$Q_{rr}/C_{\text{oss}}$、电感交流绕组及 PCB 寄生的功率级上界估计；宽输入稳态、实板整机效率、闭环直流精度及双向阶跃动态指标的仿真与实板验收仍留待阶段 3–5 独立完成。

全量复验通过 `& $py -m pytest -q`（87 passed，含阶段 1 全部 20 项回归）、`.\.venv\Scripts\ruff.exe check src tests examples`、`.\.venv\Scripts\ruff.exe format --check src tests examples` 及 `& $py -m pip check`（零新增依赖，`requirements.lock.txt` 零漂移）。

### 阶段 3 · 2026-12-19 验收记录

阶段 3 验收范围为开环功率级的自动仿真、测量、告警与证据复核。表中 `[x] 通过` 表示对应任务已通过独立实机终验，电气超限仍按原判据记录。以下命令在仓库根目录的 PowerShell 中执行。

```powershell
$py = '.\.venv\Scripts\python.exe'
$pp = '.\.venv\Scripts\powerpilot.exe'
```

| 任务 | 状态 | 自动验证命令 | 实测数值 | 关联 Commit |
| --- | --- | --- | --- | --- |
| 21 参数化功率器件宏模型 | [x] 通过 | `& $py -m pytest -q tests/test_sim_models_and_runners.py` | `powerpilot_models.lib` v1.0.0 的电感、电容、MOSFET 开关及软启动 PWM 共 4 个子电路在 ngspice 47 和 LTspice 26.1.1 均通过器件与启动测试 | `8423d12` |
| 22 设计驱动的理想 Buck 基准 | [x] 通过 | `& $pp simulate --suite ideal` | 标称 12 V、3 A、200 kHz 下，输出均值 4.99992 V、电感均值 2.99996 A，纹波分别为 13.950 mV pp、0.91343 A pp，四项相对 L1 最大偏差 0.2167% | `97a8d6c` |
| 23 寄生参数与功率回路 | [x] 通过 | `& $py -m pytest -q tests/test_sim_netlist_and_fidelity.py` | 标称 16 µH、Cout 有效值 40.92 µF、回路寄生电感 5 nH，寄生与死区模型输出均值 4.98123 V，较理想基准降低 18.697 mV | `97a8d6c` |
| 24 互补 PWM、死区与 SW 过冲 | [x] 通过 | `& $py -m pytest -q tests/test_sim_netlist_and_fidelity.py::test_parasitics_dead_time_and_overshoot` | 标称有效占空比 42.3664%，HL / LH 死区均为 50.00 ns，未检出直通，SW 峰值 18.712 V | `97a8d6c` |
| 25 双端执行器与批处理隔离 | [x] 通过 | `& $py -m pytest -q tests/test_sim_models_and_runners.py tests/test_sim_batch_and_sweeps.py::test_batch_fault_isolation` | 全套 15/15 执行成功。另行注入缺失模型、语法错误、不收敛、超时及瞬态截断等故障，失败工况独立留档，后续工况正常执行 | `8423d12`、`3ba2a98` |
| 26 统一 RAW 解析与稳态窗 | [x] 通过 | `& $py -m pytest -q tests/test_sim_waveform_and_attribution.py` | 标称寄生 RAW 分别为 ngspice 16,140 点、LTspice 23,857 点。15 个工况的末窗均收敛，标称 ngspice 逐周期最坏纹波 13.623 mV pp、0.91584 A pp | `234f9d5` |
| 27 纹波物理归因与导通模式 | [x] 通过 | `& $py -m pytest -q tests/test_sim_waveform_and_attribution.py` | 标称 `capacitive_dominant`，反演 ESR 2.000 mΩ、Ceff 42.32 µF、R²=0.99974。ESR、容值、残差分量依次为 1.829、13.476、0.700 mV pp | `234f9d5` |
| 28 功率、效率与降额应力 | [x] 通过 | `& $py -m pytest -q tests/test_sim_waveform_and_attribution.py` | 标称输入 15.226 W、输出 14.888 W、功率级效率 97.7805%。16 V 时低边 VDS 峰值 25.144 V，超过 24 V 降额线，`ls_vds_v=FAIL` | `234f9d5` |
| 29 宽输入扫描 | [x] 通过 | `& $pp simulate --suite vin-sweep` | 9 / 12 / 16 V 满载均收敛，输出纹波依次为 10.296 / 13.629 / 16.085 mV pp。16 V 电感纹波最大 1.0840 A pp，SW 峰值最高 25.144 V | `3ba2a98` |
| 30 全负载扫描 | [x] 通过 | `& $pp simulate --suite load-sweep` | 12 V 下 0.3 / 0.5 / 1 / 2 / 3 A 共 5 点均收敛。0.3 A 检出 `FCCM_REVERSE`，输出纹波最大 13.914 mV pp，其余 4 点均为 CCM | `3ba2a98` |
| 31 双向负载阶跃 | [x] 通过 | `& $pp simulate --suite load-step` | 升载 1 → 3 A 最低 3.7818 V、恢复 2805.41 µs。卸载 3 → 1 A 最高 6.2461 V、恢复 1533.07 µs。两向开环幅度与恢复时间均超限 | `1f1b593` |
| 32 软启动与硬启动对照 | [x] 通过 | `& $pp simulate --suite soft-start` | 零初态、1 ms 软启动，10%～90% 上升时间 810.65 µs。硬启动到软启动的电压峰值从 7.5057 降至 5.0749 V，电感峰值从 8.9124 降至 3.6360 A，过冲降低 97.01%，冲击电流降低 59.20% | `1f1b593` |
| 33 LTspice 交叉复核、综合报告与 CLI | [x] 通过 | `& $pp simulate --suite full` 及 `& $py -m pytest -q tests/test_sim_cross_verify_and_cli.py` | 同网表、同模型，`agreement_pass=True`。输出均值、电感均值、电感纹波、输出纹波双端相对偏差依次为 0.1161%、0.1161%、0.0175%、0.8039%。综合报告收录 15 份工况证据 | `cd8a5c8` |

**终验证据**保存在本地 `runs/phase3_sim/20261219_152310_491427/`，对应 `cd8a5c8`，`git_dirty=false`。`design_report.json` 保存设计快照，`sim_report.md` 与 `sim_report.json` 以相对 POSIX 路径索引各工况网表、模型副本、日志、RAW 和 `metrics.json`。`cross-verify/cross_verify.json` 保存三方对照。重跑会生成新目录，原始产物不入库。

**测量口径与模型边界**

- 全套为 `control_mode="open_loop"`。除双端对照外，表中仿真值取自 ngspice。稳态取末端连续 20 个完整开关周期（200 kHz 下 100 µs），时间加权积分，分别记录全窗峰峰值与逐周期最坏值。末窗收敛只反映波形稳定性。
- 理想模型仅对标 L1。寄生模型以 `V(vin) × I(Vsense_in)` 和 `V(out) × I(Vsense_load)` 的时间均值计算输入、输出功率，计入馈线、热态导通、电感 DCR、电容 ESR、体二极管、CDS 和吸收回路。阶段 2 理论另含估算铁损和开关交叠损耗。仿真未完整覆盖铁损、真实开关交叠、反向恢复、栅极驱动、控制器静态及板级损耗。`can_claim_hardware_efficiency_pass=false`，实板满载效率 ≥ 90% 待验证。
- 标称满载电感纹波比 30.53%，落在 25%～35% 目标带内。固定电感下 9 V / 16 V 分别为 23.07% / 36.13%，两端保留 `il_ripple_ratio=FAIL`。`pp_mosfet_sw` 阶跃开关可能保守高估 di/dt 过冲，16 V 仍保留低边耐压告警。宽输入全范围达标待验证。
- 刚性输入源只有 `Rfeed=5 mΩ`，无馈线电感。标称 Cin 仿真 RMS 约 0.429 A，选型仍按阶段 2 最坏 1.509 A 校验。
- LTspice 默认给每个 L 附加 1 mΩ，Cout 等效 ESR 从 2 增至 3 mΩ，主电流通路约增加 2 mΩ。标称 LTspice 输出均值较 ngspice 低 5.777 mV。双端相对偏差以 LTspice 为分母，直流、电感纹波、输出纹波分别要求小于 0.5%、3%、5%，SW 峰值与建模效率仅作参考。详见[双端兼容性记录](docs/spice_compatibility.md)。
- 双向阶跃分别从独立稳态起步，实测边沿均为 5 µs。从边沿中点计至首次进入 5 V ±1% 且连续保持至少 10 周期（50 µs）的入带时刻。升载和卸载首次合格入带后分别保持 103.59 µs 和 78.31 µs，随后再次越界。两向均超过 ±5% 幅度和 200 µs 恢复限制。闭环稳压、PM/GM、阶跃达标、实板对标及 A/B/C 案例仍待独立验证。

全量复验 `& $py -m pytest -q` 得到 186 passed、0 skipped。`.\.venv\Scripts\ruff.exe check src tests examples`、`.\.venv\Scripts\ruff.exe format --check src tests examples` 和 `& $py -m pip check` 均通过。

## 标称指标核对

标称输入为 12 V。另列 9 V、16 V 两端工况结果。纹波须注明测量窗口，效率须注明损耗范围，稳定裕度须注明交越频率，动态指标须注明边沿与恢复带。

| 项目 | 目标或核对内容 | 状态 | 自动验证命令 | 实测数值 | 关联 Commit |
| --- | --- | --- | --- | --- | --- |
| 输入电压 | 9～16 V，覆盖 9 / 12 / 16 V | [ ] 待验证 | 待实现 | — | — |
| 输出电压 | 闭环 5 V ±1%（4.95～5.05 V），开环最小样例免验 | [ ] 待验证 | `.\.venv\Scripts\powerpilot.exe demo-buck` | 开环参考 5.00017 V | `1d7138f` |
| 满载电流 | 3 A | [x] 通过 | `.\.venv\Scripts\powerpilot.exe demo-buck` | 标称开环 电感均值 3.00056 A | `1d7138f` |
| 开关频率 | 200 kHz | [x] 通过 | `.\.venv\Scripts\powerpilot.exe demo-buck` | 标称开环 100 µs 内 20 周期 | `1d7138f` |
| 输出纹波 | ≤ 50 mV pp | [x] 通过 | `.\.venv\Scripts\powerpilot.exe demo-buck` | 标称开环 15.586 mV pp | `1d7138f` |
| 电感电流纹波 | 满载 25%～35%（0.75～1.05 A pp），标称目标 30%（0.9 A pp） | [x] 通过 | `.\.venv\Scripts\powerpilot.exe demo-buck` | 标称开环 0.91868 A pp（30.62%） | `1d7138f` |
| 满载效率 | ≥ 90%，须有损耗依据 | [ ] 待验证 | 待实现 | — | — |
| 相位裕度 | PM ≥ 45° | [ ] 待验证 | 待实现 | — | — |
| 增益裕度 | GM ≥ 10 dB | [ ] 待验证 | 待实现 | — | — |
| 1 A → 3 A 峰值 | 全程 4.75～5.25 V，记录最大跌落和反弹 | [ ] 待验证 | 待实现 | — | — |
| 3 A → 1 A 峰值 | 全程 4.75～5.25 V，记录最大过冲和回落 | [ ] 待验证 | 待实现 | — | — |
| 1 A → 3 A 恢复 | 边沿固定 5 µs，从边沿中点至回到 5 V ±1% 且连续保持至少 10 个开关周期（50 µs）的入带时刻 ≤ 200 µs | [ ] 待验证 | 待实现 | — | — |
| 3 A → 1 A 恢复 | 边沿固定 5 µs，从边沿中点至回到 5 V ±1% 且连续保持至少 10 个开关周期（50 µs）的入带时刻 ≤ 200 µs | [ ] 待验证 | 待实现 | — | — |

## 三案例验收证据

各工况保存网表、日志、原始波形和 `metrics.json`。表内填写脱敏材料路径或可复现运行 ID，硬件证据须附测量条件。现有 [templates/sample_test/sample_test.eprj3](templates/sample_test/sample_test.eprj3) 仅用于接口测试。运行 `.\.venv\Scripts\python.exe -m pytest -q tests/test_eprj3_reader.py` 可复核 7 个器件和 4 份记录文件，详见 [CLI 实测](docs/eda_cli_probe.md)。

| 案例与核验项 | 必交证据及通过条件 | 状态 | 自动验证命令 | 实测数值 | 关联 Commit |
| --- | --- | --- | --- | --- | --- |
| A1 · 稳态生成 | 输入快照、计算书、器件映射、两款仿真器稳态数据，指标逐项核对并解释偏差 | [ ] 待验证 | 待实现 | — | — |
| A2 · 开环对标 | F280049C 占空比、死区、负载、探头设置、原始采样、同条件仿真叠图及偏差 | [ ] 待验证 | 待实现 | — | — |
| B1 · 故障复现 | 原件校验值、故障注入差异、触发工况、异常波形与物理归因一致 | [ ] 待验证 | 待实现 | — | — |
| B2 · 副本修复 | 副本回读、网络差异、9 / 12 / 16 V 前后指标矩阵，原件未改，改善显著且无新增违规 | [ ] 待验证 | 待实现 | — | — |
| C1 · 模拟补偿 | 平均模型及工作点、补偿参数、环路曲线、交越频率、PM / GM 达标 | [ ] 待验证 | 待实现 | — | — |
| C2 · 数字补偿 | 离散化、延迟、量化与 F280049C 头文件系数核对，数字环路裕度达标 | [ ] 待验证 | 待实现 | — | — |
| C3 · 双向阶跃 | 模拟与数字补偿各跑两种方向，提交前后波形、最坏峰值和恢复时间，逐项达标 | [ ] 待验证 | 待实现 | — | — |

## 多厂商模型评测记录

每轮固定同一个提交、提示词版本、A/B/C 输入集、工具权限和通过标准。记录评测日期、模型完整版本、重复次数及失败原因。同厂商多个模型只计一家。以下为五个预留栏位，厂商名和结果在实测后填入。

| 厂商 | 模型与版本 | 日期、配置及证据索引 | 测试集与预期 | 状态 | 自动验证命令 | 实测数值 | 关联 Commit |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 01 · 待填 | — | — | A/B/C 逐项满足上表 | [ ] 待验证 | 待实现 | — | — |
| 02 · 待填 | — | — | A/B/C 逐项满足上表 | [ ] 待验证 | 待实现 | — | — |
| 03 · 待填 | — | — | A/B/C 逐项满足上表 | [ ] 待验证 | 待实现 | — | — |
| 04 · 待填 | — | — | A/B/C 逐项满足上表 | [ ] 待验证 | 待实现 | — | — |
| 05 · 待填 | — | — | A/B/C 逐项满足上表 | [ ] 待验证 | 待实现 | — | — |

实测列至少列出各案例成功次数 / 总次数、重复运行的指标差异，以及误调工具、错误改参和未支持输入的处理结果。可另附耗时和调用成本。模型自述或无日志的演示不能作为通过证据。
