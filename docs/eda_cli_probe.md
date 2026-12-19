# 嘉立创 EDA CLI 实测

2026-12-18，Windows x64。补载用户 PATH 后，`Get-Command lceda-pro.exe` 指向 `%LOCALAPPDATA%\Programs\lceda-pro-4\lceda-pro.exe`。PowerShell 下用管道接收输出，Python 用 `subprocess.run` 捕获字节流。

| 实测命令（省略 lceda-pro 前缀） | 退出码 | 输出要点 |
| --- | --- | --- |
| `--version` | 2 | `UNKNOWN_FLAG`，该版本不支持此参数 |
| `--help` | 0 | `JLCEDA Pro 4.1.128.eafc08c8`，列出 `doc format`、`format validate` 等 |
| `doctor` | 0 | 当时 `connected`、`versionMatch`、`resultChannel` 均为 true，`bridgeVersion` 与帮助首行相同 |
| `doc format`、`doc format --help` | 0 | 返回类型清单，支持 `--search` 和 `--class-name` |
| `doc format --class-name TSchAttr` | 0 | 返回属性字段。另查 `TMSchComponent`、`TMDevice`、`EHeaderType` |
| `format validate --help` | 0 | `--file` 接受单个完整记录流。以下实测保留默认严格校验 |

## 阶段 4 任务 34 实测

在 Windows 本机使用 `4.1.128.eafc08c8`，以 `templates/sample_test` 为只读源。每次打开前都在仓库外的系统临时目录中完整复制并校验，退出后复核原件全部 5 个文件的 SHA-256。没有切换运行模式，也没有对用户会话执行操作。

| 命令或接口 | 实测结果与限制 |
| --- | --- |
| `--help`、`doctor` | 退出码 0。帮助首行和 `bridgeVersion` 一致，`connected`、`versionMatch`、`resultChannel` 均为 true |
| `mode query` | 退出码 0。首次返回 `ONLINE`，后续复测为 `HALF_OFFLINE`。这是两次环境观测，未验证 `OFFLINE` |
| `doc format` | 退出码 0。可列类型、用 `--search lineGroup` / `--search yAxisDirection` 检索，并用 `--class-name` 查 `TWire`、`TSchLine`、`TSchAttr`、`TSchPin` 和 `TMSymbol` |
| `doc api` | 可查静态类、方法和返回类型。实际类名为 `DMT_Project`、`SCH_SourceDocument`、`SCH_Document`。查不存在的 `DMT_Schematic.getAllSchematics` 返回退出码 1 和 `DOC_QUERY_FAILED`，本版列出的方法名为 `getAllSchematicsInfo` |
| `open --headless true --path <副本索引>` | 成功返回 `sessionId`、`renderId`、`path` 和 `headless`。由 `session list` 核对归属 |
| `invoke --session <自建 ID> --code <固定只读代码>` | 首轮 `ONLINE` 下命令可执行，依赖焦点的 `Boolean(await eda.dmt_Project.getCurrentProjectInfo())` 返回 false。另一次尝试直接读取未定义结果的长度，返回退出码 1、`EXECUTION_ERROR`。不能据命令退出码判断工程数据可读 |
| `DMT_Project.waitForReady` / `getReadyState` | 内置文档标记为 v4.1.79 起的 beta 方法。`HALF_OFFLINE` 下立即查询曾得到 `loading`。传副本索引路径，先等待最多 10 秒再读取状态，实测 `ready`，探测报告 `opened / invoked / closed / supported` 均为 true。该结果仅证明只读就绪查询可用 |
| `session close --session <自建 ID> --destroy` | 退出码 0，回执 ID 一致且 `status="closed"`。列表可保留已关闭记录。只读调用异常后也完成了清理 |

会话保护先取已有 ID，再核对新 ID 的 `origin="cli"`、隐藏状态、存活状态和副本路径。调用及关闭前重新核验。既有 ID、用户会话和归属不明的会话一律拒绝操作。报告不输出会话列表、标题或原始日志。若环境拒绝打开或调用，返回 `supported=false`、`error_code` 和脱敏后的 `reason`。未传样例路径时只检查基础 CLI 和桥接，`opened / invoked / closed` 保持 false。

## PowerShell 5.1 复验

在仓库根目录执行。Python 的 `find_lceda_pro()` 优先查 PATH，再查环境变量或当前目录 `.env` 的 `LCEDA_PRO_PATH`，最后查默认安装位置。

```powershell
if (-not (Get-Command lceda-pro -ErrorAction SilentlyContinue)) {
    $env:Path += ';' + (Get-ItemPropertyValue -Path 'HKCU:\Environment' -Name Path)
}
lceda-pro doc format --class-name TWire | Out-String
if ($LASTEXITCODE) { throw 'doc format failed' }
lceda-pro doc api --class-name DMT_Project --method-name getReadyState | Out-String
if ($LASTEXITCODE) { throw 'doc api failed' }
.\.venv\Scripts\python.exe -c "from pathlib import Path; from powerpilot.eda import probe_cli_capabilities; print(probe_cli_capabilities(Path('templates/sample_test')).model_dump_json())"
if ($LASTEXITCODE) { throw 'probe failed' }
.\.venv\Scripts\python.exe -m pytest -q tests/test_eprj3_reader.py tests/test_eda_cli_bridge.py
if ($LASTEXITCODE) { throw 'EDA tests failed' }
```

## 临时副本格式校验

| 文件 | value.ok | 错误 / 警告 / 提示 |
| --- | --- | --- |
| sch/Schematic1_1/P1.esch2 | true | 0 / 1 / 1 |
| sch/Schematic1_1/Schematic1_1.ecfg | true | 0 / 0 / 1 |
| pcb/PCB1.epcb2 | true | 0 / 1 / 1 |
| panel/Panel1.epan2 | true | 0 / 1 / 0 |

三条 `COMPANION_MISSING` 指向缺省 CANVAS，编辑器采用默认画布。三条 `REF_UNVERIFIABLE` 是单文件无法独立解析的 META 跨文档引用。保留原工程，不补造记录。

在完整临时副本的 `P1.esch2` 末尾追加损坏行后，退出码仍为 0 且外层 `ok=true`，但 `value.ok=false`、`summary.error=1`，出现 `DATA_NOT_JSON`。桥接同时检查进程状态、两层成功标记和错误数，并保留 `summary` 和 `problems`。

对 `sample_test.eprj3` 单独执行 `format validate --file` 时，进程仍返回 0、外层 `ok=true`，但 `value.ok=false`，原因为 `UNSUPPORTED_FORMAT`。该 JSON 清单由 [只读解析器](eprj3_schema.md) 解析。上述数据只覆盖文件结构，不证明整板电气正确。

## 官方 Skill 对齐

核对 [easyeda-cli-skill 的 SKILL.md](https://github.com/easyeda/easyeda-cli-skill/blob/0bbcd31e0903db6b4ca2db35129d8a68fea27bb0/SKILL.md)。国内版使用 `lceda-pro`，国际版为 `easyeda-pro`，接口细节以本机帮助与内置文档为准。先查类型，再按需查 `doc api` 的方法。纯读取与格式校验不需要新建编辑器会话。

本步未通过编辑器写入。内置 `doc api --search` 查到 `SCH_SourceDocument.waitForPersistReady` 和 `SCH_Document.waitForAllDocsConsistent`。后续若写副本，必须先用 `eda.sch_SourceDocument.waitForPersistReady` 确认落盘，依赖画布、派生网表或 DRC 时再等 `eda.sch_Document.waitForAllDocsConsistent`。两项接口本次只核对文档，未验证写入能力。
