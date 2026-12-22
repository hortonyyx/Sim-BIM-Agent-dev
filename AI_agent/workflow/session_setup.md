# 会话与环境

用 Codex 或编辑器打开开发仓 `Sim-BIM Agent dev/repo`。从[项目入口](../Agent.md)和[当前任务](../project/roadmap.md)开始，按需查阅设计和历史报告。先核对工作区状态、当前分支和近期提交，保留本地修改。

## 在开发仓启动

在 `repo` 目录打开 PowerShell。首次检出使用 Git、uv 和 Python 3.12，完整回归另需 Node.js。先运行 `uv sync --frozen --python 3.12` 建立本机环境，依赖已缓存时可以加 `--offline`。迁移或改名后在新路径重新建立虚拟环境，避免复用指向旧目录的可编辑安装。日常开发直接激活现有环境。

```powershell
git status --short --branch
. ./scripts/activate_windows.ps1
python -B -m scripts.dev.agent_versions verify
python -B -m scripts.dev.check
```

确认 Python 和 `PYTHONPATH` 来自当前检出。主开发分支为 `codex/unified-orchestrator`，发布时另核对受测提交是否已在开发仓 `origin/main` 的历史中。版本登记与定向检查见[开发方式](development.md)。

## 本机目录

各机可以选用不同盘符和用户目录。脚本从开发仓的父目录推导开发根目录。下面展示开发机的相对布局。

```text
Sim-BIM Agent dev/
├── repo/                       开发 Git 仓及本机 .venv
├── cases/                      案例输入与基准
├── runs/                       开发运行与复盘资料
├── acceptance/Sim BIM Agent/   独立候选安装
├── cache/                      检查缓存、发布暂存和工具管理的发布状态
├── archive/                    验收归档和更新备份
└── handoff/                    私有交接资料
Sim BIM Agent/                  正式安装，按成品 Git 标签更新
香港九龙湾地块/                  Seafile 双向同步项目
```

开发测试只读取获准的资料副本，结果留在开发根目录内。两台机器分别配置模型连接，凭据不入 Git。地块的运行记录、交接条件与正式安装步骤见[双机工作流程](two_pc_migration.md)。

## 发布与恢复

`repo/product/` 存放发布模板。按[候选验收与成品发布](product_repository.md)执行 `stage`、`status` 和 `publish`。候选安装和正式安装分别使用自己的 Python 环境。发布工具默认核对候选与云端的状态，可用 `python -B -m scripts.release.desktop_release status` 查看，无需因更换助手重建。

`cache/release-staging` 存放暂存文件。`cache/product-publish` 含工具管理的发布状态、验收证据和成品 Git 缓存，清理临时文件时保留这一目录。另存的长期验收记录放在 `archive/verification`。旧 `releases` 仅供历史追溯。更新中断时用[更新器](../../scripts/release/update_product.ps1)按对应安装及其备份执行恢复。

换模型或收工时更新仓库交接，助手记忆只留入口索引。
