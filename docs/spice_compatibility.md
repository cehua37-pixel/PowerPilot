# 双仿真器 RC 批处理核验

2026-12-18，Windows x64。两款工具分别在独立目录中运行同一份 [rc_smoke.cir](../examples/smoke_test/rc_smoke.cir)。本机用户目录以环境变量表示，避免公开用户名。

| 项目 | ngspice | LTspice |
| --- | --- | --- |
| 版本 | `ngspice_con.exe -v` 报告 47 | 日志 26.1.1，EXE 文件版本 26.1.1.0 |
| 本机位置 | `%LOCALAPPDATA%\Programs\ngspice-47\Spice64\bin\ngspice_con.exe` | `%LOCALAPPDATA%\Programs\ADI\LTspice\LTspice.exe` |
| 执行命令 | `ngspice_con.exe -b -n -r rc_smoke.raw rc_smoke.cir` | `LTspice.exe -b rc_smoke.cir` |
| 退出码与日志 | 0，stdout 为 ASCII 文本，按 UTF-8 读取，含 `No. of Data Rows`，stderr 为空 | 0，`rc_smoke.log` 为 UTF-8，含 `Total elapsed time:`，中文路径复跑已验证 |
| 瞬态波形 | ASCII RAW，`Values:` 后依次为序号、时间、输出电压 | RAW 头为 UTF-16LE，`Binary:` 后每点为小端 float64 时间和 float32 电压 |
| 10 ms 末值 | 11.999454664 V | 11.999454498 V |

ngspice 实数瞬态解析按 `Variables:` 中的变量名取列。独立测试网表用 `.control` 内的 `set filetype=ascii` 和 `set filetype=binary` 分别 `write` 同一次 RC 仿真，逐点对比通过。`Values:` 含样点序号，`Binary:` 在本机 Windows x64 为逐点小端 float64。两种格式均核对点数、有限值和时间单调性。

`-b` 为批处理。ngspice 的 `-n` 跳过用户初始化文件，`-r` 指定 RAW 文件名。查找顺序为 PATH、环境变量 `POWERPILOT_NGSPICE_EXE`、当前目录 `.env` 中的同名变量。LTspice 从 PATH 查找。完整路径可在 PowerShell 运行 `Get-Command ngspice_con.exe, LTspice.exe | Select-Object Name, Source` 查看。

## 共用网表约束

- 使用 ASCII 标题和节点名、标准 R/C 与 PULSE 源、地节点 0、`.tran`、`.save V(out)` 和 `.end`。参数化时用通用 `.param` 语法并双端复跑。ngspice 的 `.control`、`wrdata` 留在独立包装网表中。
- 本例仅保存时间与 V(out)。按各自格式读取主 `.raw`，不把 LTspice 的 `.op.raw` 当作瞬态结果。更改变量数量、分析类型或输出选项后须重新核验格式。
- 12 V 阶跃延迟 1 µs，上升沿 10 ns。1 kΩ × 1 µF 得到 1 ms 时间常数。按各自采样时刻与理想阶跃响应比较，检查初值、一个时间常数附近和 10 ms 末值，不能用相同采样序号直接对齐。
- 从仓库根目录运行 `.\.venv\Scripts\python.exe -m pytest -q tests/test_spice_smoke.py`。每次在 `runs/rc_*/` 留存网表、日志、波形和 `metrics.json`。退出码 0 之外还须核验日志、数据及电压断言。


## 阶段 3 同步 Buck 双端验证

在 Windows x64 上使用 ngspice 47 和 LTspice 26.1.1 实跑 `powerpilot_models.lib` v1.0.0。运行 `.\.venv\Scripts\powerpilot.exe simulate --suite cross-verify` 可重做标称点对照。每个引擎都从同一个参数快照生成的共用网表副本独立求解。程序逐字节核对两份 `core.cir` 及模型，随后用同一解析器和末端 20 个完整周期提取指标。

| 验证项 | 两端实测与兼容约束 |
| --- | --- |
| 功率器件 | `pp_inductor` 与 `pp_capacitor` 的 R、L、C 均设正值下限。`pp_mosfet_sw` 使用零迟滞 SW，栅极输入由 RG 和 QG/VDRIVE 等效电容表示。体二极管从源极向漏极续流，使用串联偏置源、标准 D 和显式串阻。约 27 °C、1 A 时以 VF 减去结压降约 0.268 V 设定偏置。 |
| 电流方向 | 顶层 `Vsense_*` 均为 0 V 电压源。in 流入输入端，l 从 SW 流向输出，hs 从母线流向 SW，ls 从 SW 流向地，cout 流入输出电容，load 流向负载。Cin 电流由 in 减 hs 得到。 |
| 驱动与负载 | 稳态互补 PULSE 以半幅交点规定死区。`pp_pwm_softstart` 采用对称三角载波、PWL 斜坡和 tanh 比较器。两端均已验证软硬启动和独立双向 5 µs 阶跃。 |
| 引擎包装 | LTspice 的 `.options plotwinsize=0` 只写在独立包装文件中，用 `LTspice.exe -b core_ltspice.cir` 运行。长瞬态的 ngspice 包装用 `.control` 单独写 Binary RAW。共用核心与模型不带这些指令。 |
| RAW | ngspice 可读 ASCII Values 和小端全 float64 Binary。LTspice UTF-16LE 头支持可选 BOM、CRLF 与 LF。Binary 的 double 标志表示全列小端 float64，否则每行时间为 float64，其余 N−1 列为 float32。按变量表和点数核验字节数，恢复 Offset，转 float64 后检查有限值与严格递增时间，再积分和归因。 |

### 默认串联电阻与偏差

LTspice 默认给每个 L 附加 1 mΩ。`pp_capacitor.Llead` 位于合并后的电容组中，默认设计的 Cout 等效 ESR 因此由 2 mΩ 变为 3 mΩ。`XL1.Lw` 与当时导通的一个 MOSFET 的 `Ldrain` 各增加约 1 mΩ，3 A 时预计额外压降约 6 mV。两管并非同时导通。共用网表保留引擎默认差异，不写专用串阻覆盖参数。

12 V 输入、5 V / 3 A、200 kHz 下，ngspice 与 LTspice 反演 ESR 分别约 2.000、3.000 mΩ，输出均值分别为 4.98123、4.97545 V，后者低约 5.78 mV。输出纹波为 13.629、13.739 mV，电感纹波为 0.91585、0.91601 A。开关断点、振铃采样和默认损耗也影响波形。

双端相对差以 LTspice 为分母。两端都须完成仿真且稳态收敛，电压和电流均值偏差均须小于 0.5%，电感纹波偏差小于 3%，输出纹波偏差小于 5%。SW 峰值及效率列作诊断。阶段 2 的 SW 参考来自振铃裕量系数，理论损耗含估算铁损和开关交叠损耗。开环仿真仅覆盖已建模功率级，双端一致性不能证明实板效率、器件应力或闭环响应达标。

### 套件与证据

- `simulate --suite quick` 运行标称理想和寄生两组 ngspice 基准。`--design-json` 可直接指定阶段 2 的 `design_report.json`。
- `simulate --suite full` 另含双端复核、宽输入与负载扫描、独立升降载、软硬启动。`--skip-ltspice` 保留 ngspice 点并将一致性标为未判定。
- 在新的或空的 `--out-dir` 下查看 `sim_report.md` 和 `sim_report.json`。索引均以报告目录为基准，连同子目录一起复制后仍可追溯。仿真失败会返回非零退出码并保留诊断。电气超限写入报告，不能仅凭退出码判断电路合格。
