# PowerPilot 开发环境

## 本次验证基线

2026-12-18 在 Windows x64 上使用 CPython 3.10.7（64 位）验证。项目声明 Python ≥ 3.10。`py -0p` 只列出 3.10，系统的 `python.exe` 指向 WindowsApps 占位程序，因此用 `py -3.10` 创建环境。`python --version` 在虚拟环境的 Scripts 目录优先时返回 3.10.7。

| 用途 | 包与实测版本 |
| --- | --- |
| 本项目 | powerpilot 0.1.0，可编辑安装 |
| 数值计算 | numpy 2.2.6、scipy 1.15.3 |
| 控制系统 | control 0.10.2（PyPI 包名为 `control`） |
| 图表 | plotly 7.2.0 |
| 模型接入与数据校验 | litellm 1.114.0、pydantic 2.14.4 |
| 开发测试 | pytest 9.2.0、ruff 0.17.7 |
| 安装与构建 | pip 26.3.1、setuptools 84.2.1 |

[pyproject.toml](../pyproject.toml) 声明直接依赖和 CLI 入口。[requirements.lock.txt](../requirements.lock.txt) 锁定本次环境的 84 个第三方发行包，包括传递依赖、测试工具和构建后端。pip 单独指定版本，PowerPilot 从当前 Git 检出安装。锁文件不含本机路径或凭据。Windows x64、CPython 3.10 是本次复现范围，其他解释器或平台需另做验证。

## 从干净检出复现

在项目根目录打开 PowerShell。以下命令适用于尚未创建 `.venv` 的工作区。已有环境可直接跳至验证部分，无须修改系统执行策略。每条命令成功后再执行下一条。

```powershell
py -0p
py -3 --version
Get-Command python -All | Select-Object Source
py -3.10 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py --version
& $py -m pip install --upgrade "pip==26.3.1"
& $py -m pip install --only-binary=:all: -r requirements.lock.txt
& $py -m pip install --no-build-isolation --no-deps -e ".[dev]"
& $py -m pip check
```

先装锁定版本，再让 pip 用环境中已锁定的 setuptools 构建可编辑项目。`--no-deps` 仅用于依赖已经装齐的复现步骤。如果默认源下载失败，可在当前会话设置 `$env:PIP_INDEX_URL = 'https://pypi.tuna.tsinghua.edu.cn/simple'` 后重试。本次使用该镜像，pip 安装包的 SHA-256 已与 PyPI 核对。遇到哈希不匹配时弃用该下载并核查来源，保留完整性校验。

## 验证当前环境

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m pip check
& $py -m pip list --editable
.\.venv\Scripts\powerpilot.exe --version
.\.venv\Scripts\powerpilot.exe --help
& $py -m pytest -q -s tests/test_env_imports.py
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\ruff.exe format --check src tests
```

预期 PowerPilot 版本为 `0.1.0`，pip 无依赖冲突，8 项测试通过。`-s` 显示各包的版本。测试从安装环境导入 PowerPilot 和 6 个运行库，再实际调用 CLI 核对版本。测试启用 [LiteLLM 本地模型价格表与离线选项](https://docs.litellm.ai/docs/proxy/outbound_requests)，不传入密钥或发起模型推理。当前 CLI 只支持帮助和版本查询。

对照锁文件检查缺失、多余或版本不一致的包。最后一条命令无输出表示一致。

```powershell
$installed = & $py -m pip freeze --all --exclude-editable --exclude pip
if ($LASTEXITCODE -ne 0) { throw 'pip freeze failed' }
Compare-Object (Get-Content -LiteralPath requirements.lock.txt) $installed
```

## 维护依赖

只有需要更新版本时才重新解析依赖。日常复现使用锁文件，避免无意更新依赖。下方全量测试需安装 [两款 SPICE 仿真器](spice_compatibility.md)。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install "setuptools==84.2.1"
& $py -m pip install -e ".[dev]"
& $py -m pip check
if ($LASTEXITCODE -ne 0) { throw 'pip check failed' }
& $py -m pytest -q
if ($LASTEXITCODE -ne 0) { throw 'pytest failed' }
$pins = & $py -m pip freeze --all --exclude-editable --exclude pip
if ($LASTEXITCODE -ne 0 -or !$pins -or ($pins -notmatch '^[A-Za-z0-9_.-]+==[A-Za-z0-9_.+!-]+$')) {
    throw 'Unexpected lockfile content'
}
(($pins -join "`n") + "`n") | Set-Content -NoNewline -Encoding ascii -LiteralPath requirements.lock.txt
git diff -- requirements.lock.txt
```

版本行只含 ASCII，显式指定编码和 LF 换行，避免 Windows PowerShell 的 UTF-16 重定向和行尾差异。提交前在现有环境测试并比对版本，同步更新本页记录。`.venv/`、`*.egg-info/` 和测试缓存留在本地。
