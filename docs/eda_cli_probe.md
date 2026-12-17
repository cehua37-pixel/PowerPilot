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

## 迁移后复验

在仓库根目录执行以下命令。末行测试会断言进程状态、外层 `ok`、内层 `value.ok` 和错误数。

```powershell
$root = 'templates/sample_test'
lceda-pro --help | Select-Object -First 3
lceda-pro doctor | Out-String
lceda-pro doc format --class-name TSchAttr | Out-String
lceda-pro format validate --file "$root/sch/Schematic1_1/P1.esch2" | Out-String
.\.venv\Scripts\python.exe -m pytest -q tests/test_eprj3_reader.py
```

| 文件 | value.ok | 错误 / 警告 / 提示 |
| --- | --- | --- |
| sch/Schematic1_1/P1.esch2 | true | 0 / 1 / 1 |
| sch/Schematic1_1/Schematic1_1.ecfg | true | 0 / 0 / 1 |
| pcb/PCB1.epcb2 | true | 0 / 1 / 1 |
| panel/Panel1.epan2 | true | 0 / 1 / 0 |

三条 `COMPANION_MISSING` 指向缺省 CANVAS，编辑器采用默认画布。三条 `REF_UNVERIFIABLE` 是单文件无法独立解析的 META 跨文档引用。保留原工程，不补造记录。

对 `sample_test.eprj3` 单独执行 `format validate --file` 时，进程仍返回 0、外层 `ok=true`，但 `value.ok=false`，原因为 `UNSUPPORTED_FORMAT`。该 JSON 清单由 [只读解析器](eprj3_schema.md) 解析。上述数据只覆盖文件结构，不证明整板电气正确。

## 官方 Skill 对齐

核对 [easyeda-cli-skill 的 SKILL.md](https://github.com/easyeda/easyeda-cli-skill/blob/0bbcd31e0903db6b4ca2db35129d8a68fea27bb0/SKILL.md)。国内版使用 `lceda-pro`，国际版为 `easyeda-pro`，接口细节以本机帮助与内置文档为准。先查类型，再按需查 `doc api` 的方法。纯读取与格式校验不需要新建编辑器会话。

后续编辑副本时，`open --headless true --path <索引>` 返回 `value.sessionId`。使用 `invoke --session <id> --code-file <脚本>`，逐层检查业务结果。Source 写入后用 `sch_SourceDocument.waitForPersistReady` 等待落盘，派生网表与 DRC 需等待文档同步。只对自己创建的会话执行 `session close --session <id> --destroy`。
