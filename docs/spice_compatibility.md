# 双仿真器 RC 批处理核验

2026-12-18，Windows x64。两款工具分别在独立目录中运行同一份 [rc_smoke.cir](../examples/smoke_test/rc_smoke.cir)。本机用户目录以环境变量表示，避免公开用户名。

| 项目 | ngspice | LTspice |
| --- | --- | --- |
| 版本 | `ngspice_con.exe -v` 报告 47 | 日志 26.1.1，EXE 文件版本 26.1.1.0 |
| 本机位置 | `%LOCALAPPDATA%\Programs\ngspice-47\Spice64\bin\ngspice_con.exe` | `D:\Users\%USERNAME%\AppData\Local\Programs\ADI\LTspice\LTspice.exe` |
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
