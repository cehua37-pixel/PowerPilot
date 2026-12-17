# PowerPilot 贡献规范

每周安排多次小步提交，每次围绕一个可独立核验的改动。先记录预期结果，完成改动后运行检查，再提交证据。保留真实开发顺序，避免把数周工作积到一次提交或事后补造记录。

## 分支与提交

- `main` 保留可复现版本。常规开发从最新的 `main` 新建短期分支，例如 `feat/buck-sizing`、`fix/ripple-window`、`docs/case-a`。
- 一次提交只处理一个主题，分开提交接口变化、模型调整和评测结果。合并前核对差异、验证命令、已知限制和关联验收项。不要强制覆盖共享历史。
- 使用 Conventional Commits 格式 `type(scope): summary`，可省略作用域。常用类型为 `feat`、`fix`、`test`、`docs`、`refactor`、`chore` 和 `ci`。破坏兼容性的改动用 `!` 标识并说明迁移方式。
- 示例为 `feat(design): calculate nominal buck inductance` 和 `test(analysis): cover both load step directions`。提交说明写清原因、测试结果和未验证项。

## 仿真与验收记录

- [ ] 输入参数带单位，物理假设、模型版本和适用范围清楚。确定性模块能在没有模型密钥的条件下复测。
- [ ] `runs/<run_id>/` 保存该次的网表、日志、原始波形、`metrics.json` 和运行环境。失败记录退出状态与原因。保留本地证据，禁止把缺失数据写成通过。
- [ ] 每项调参有波形依据和预期副作用。固定工况比较改动前后结果。只写工程副本，确认原件校验值未变。
- [ ] 关联 [验收清单](../ACCEPTANCE.md) 中的命令、实测结果、证据位置和被测提交。实板与仿真分栏记录。跨厂商比较固定代码、样例和提示词版本。

## 提交前脱敏自查

- [ ] 确认当前分支、作者身份和远端所有者。公开仓库建议使用账号对应的 GitHub 隐私邮箱。
- [ ] 只暂存明确选定的文件。排除私钥、令牌、凭据、`.env` 及变体。`.env.example` 只保留空值或非敏感占位符。
- [ ] 检查本地路径、姓名、电话、邮箱、账号标识和设备序列号。逐项查看 EDA 元数据、模型交互记录、截图及报告。
- [ ] 排除 Word 规划文档及锁文件、虚拟环境、工具缓存、IDE 配置、`runs/`、临时网表和原始波形。公开案例应提供可重建输入，先核对第三方授权。
- [ ] 检查已追踪文件与暂存差异。`.gitignore` 不会自动取消已追踪文件。发现误入暂存区的敏感文件时停止提交，先取消暂存。若凭据已公开，立即吊销并轮换。

### PowerShell 复核

在仓库根目录运行。先检查工作区，再对明确路径执行 `git add --`。以下命令用于复核，最后一条应无输出。

```powershell
git status --short --untracked-files=all
git branch --show-current
git remote -v
git diff --cached --name-status
git diff --cached --check
git diff --cached
git ls-files -- '.env' '.env.*' '*.key' '*secret*' '*.docx' '*.raw' '*.log' '*.fft' '*.net' 'runs/**' ':(exclude).env.example'
```

对新增二进制、超长行或自动生成文件另做内容检查。不要在公开日志中打印密钥值。提交后运行 `git show --stat -1` 和 `git status --short`，核实本次范围和剩余改动。
