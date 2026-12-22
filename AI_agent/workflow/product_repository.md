# 候选验收与成品发布

所有程序修改都在开发仓完成。开发机把固定提交构建为候选，在独立安装中验收，再将同一份文件发布到 CRIBE-Lab 成品仓。各机从正式标签安装或更新，用各自的环境复核。成品问题回开发仓修复。图纸和 mesh 两条输入路线共用 Sim-BIM 与 HTML 查看器。

## 目录与身份

以下路径以开发根目录（`repo` 的父目录）为基准。命令均在 `repo` 中运行。Windows 上优先使用本机的 `打开开发终端.cmd`，其进程级 `RemoteSigned` 策略会传给更新器。若从其他终端操作，先确认当前会话允许运行本地 PowerShell 脚本。

| 位置 | 职责 |
|---|---|
| `repo` | 开发主库，包含产品源码、生成规则和必要检查 |
| `repo/product/` | 用户说明、配置及启动模板 |
| `acceptance/Sim BIM Agent` | 独立候选安装，自带 `.venv`，供 `stage`、`status` 和 `publish` 使用 |
| `cache/release-staging` | 本次构建与更新的暂存目录 |
| `cache/product-publish` | 发布状态、验收报告和成品 Git 缓存 `repository` |
| `archive/candidate-product-backup` | 候选上一版程序备份和更新恢复状态 |
| `../Sim BIM Agent` | 开发机上与开发根并列的正式安装，有独立环境，按标签更新并绑定地块 |

其他机器按实际位置指定正式安装目录。候选只使用开发测试工作区，正式建模和地块登记见[双机工作流程](two_pc_migration.md)。发布仓检出和暂存区均不建立运行环境。历史导出留在原位。

开发远端保留为个人账号下的 [Sim-BIM-Agent-dev](https://github.com/hortonyyx/Sim-BIM-Agent-dev)，仓库 ID `1216622598`；成品远端为实验室组织下的 [Sim-BIM-Agent](https://github.com/CRIBE-Lab/Sim-BIM-Agent)，仓库 ID `1440941560`。首次设置或更换 remote 时核对仓库身份，不能混用两个 origin。个人账号下的旧成品 URL 重定向到实验室成品仓库，不能用于定位开发历史。

## 日常操作

先用 `python -B -m scripts.release.desktop_release --help` 核对参数。默认路径由工具推导，可分别用 `--install-root`、`--cache-root`、`--staging-root`、`--backup-root` 指定独立的候选、发布缓存、暂存与备份目录。不要把绑定地块的正式安装指定为候选。首次准备候选时，从已核验的发布包解压并执行其中的 `setup.ps1`。

1. `status` 拉取成品远端，会在发布缓存中创建或刷新 Git 检出与状态文件。`desktop_verified` 表示当前候选具备有效验收证据，`git_synced` 表示候选清单与云端 Git 一致，`release_ready` 表示已核验发布标签、Release 和 ZIP 摘要。后两项同时成立才显示 `status=published`。远端不可用时，只能报告已核实的本地状态。
2. `stage` 从已提交、已登记的来源构建候选，调用更新器安装，再由候选自身 Python 完成隔离验收。使用已有冻结发行包时传入 `--release "<existing-release-directory>"`，仍进行本机验收。`--offline` 只限制更新器下载依赖，发布状态仍需访问 GitHub。
3. `publish` 复核候选清单、文件哈希、通过报告和开发来源，随后将受管文件同步到成品 Git 缓存，完成提交、标记、推送及 GitHub Release 附件上传。发布复用本轮验收的文件。

```powershell
python -B -m scripts.release.desktop_release status
python -B -m scripts.release.desktop_release stage
python -B -m scripts.release.desktop_release status
```

发布前完成定向检查、提交程序改动，按程序变化登记 runtime/domain。确保候选的开发来源提交已纳入开发仓 `origin/main`。合并或 squash 如果改变打包 SHA，应从最终提交重新构建验收。文档或发布编排变化不自动改产品版本。保留旧登记，区分清单里的开发 `source_commit`、成品 Git 提交和 Release 标签。

准备好新标签 `$tag` 与对应的发布说明文件后，在授权范围内执行以下命令。

```powershell
$notesFile = Join-Path '..' "cache/product-publish/$tag.md"
python -B -m scripts.release.desktop_release publish --tag $tag --notes-file $notesFile
python -B -m scripts.release.desktop_release status
```

候选与云端清单相同时不创建空提交。若同一标签的 Release 或附件尚未完成，用相同命令补齐。保留 `cache/product-publish/state.json` 以及 `verification` 中与实际候选路径、清单哈希绑定的报告。长期归档可在 `archive/verification` 另存副本，保留工具管理的原件。

自动验收与人工体验分开记录。离线验收覆盖程序/资源隔离、图纸与 mesh 配置和输入、合成 BIM、mesh 工具及中断恢复，不证明真实模型整案质量或性能。候选自动验收通过、文件及报告核对一致后，即可按已有授权继续发布，不新增人工审批门槛。人工体验只记录“未做”或用户已明确声称完成及其范围；未调用模型、用户尚未手测均如实说明。真实模型验收仍按用户批准的输入、模型和预算另行执行，发布工具不自动发请求。

## 发布内容与字节一致性

成品由当前入口、真实工具和必要资源的运行闭包生成。旧 GT/独立评测、历史编排、RAG、EnergyPlus 服务/转换/运行以及 IDD/天气数据不进入包；退出的代码和版本通过 Git 历史追溯。案例、答案、实验记录、开发报告、tests、凭据和用户运行产物也不进入成品。

构建从固定 Git 提交读取文件。普通源码保持提交字节，Windows `.cmd`、`.bat`、`.ps1` 显式输出 CRLF。产品依赖文件和当前版本登记由同一提交中的声明规则生成，manifest 的 `projection.file_origins` 记录每个文件的来源和转换。候选受管文件与发行 ZIP 均为 manifest 中列出的文件加 `release-manifest.json`。成品 Git 另跟踪 `.gitattributes` 和 `.gitignore`，以 `* -text` 保留已验收字节，并用 `export-ignore` 将这两项排除于发行 ZIP。历史版本按各自的清单核验。发布用户说明来源于 `product/README.md`。

`scripts/release/product_profile.json` 定义入口、动态资源、禁入子系统及依赖映射；`product_projection.py` 计算运行闭包，未声明的动态导入或禁入子系统会阻止构建。依赖范围变化时先运行 `python -B -m scripts.release.prepare_product_dependencies ../cache/<new-dependency-stage>`，审阅生成的锁与元数据再提交。生成器复用开发锁版本，不能静默升级共同包。

成品使用单独生成的依赖锁及当前内容身份，保留源提交、源版本与完整哈希关系。不能沿用旧 ID 同时改文件表，也不能补旧版本 alias 或跳过核验来强行恢复旧运行；需要旧版本时使用原 tag。父包、动态资源和当前工具仍受成员及哈希核验约束。

`build_product.py`、`sync_product_repo.py` 和 `update_product.ps1` 是编排层使用的底层工具。日常使用 `stage`、`publish`、`status`；只有明确的恢复或维护任务才直接调用底层命令。发布后回读成品 Git 清单、远端提交/tag 及 Release 附件状态，确认与已验收候选内容一致，不为回读另外建立可运行安装。

## 失败恢复与暂存清理

更新前结束对应候选的运行，维护期间不启动新实例。更新器先检查清单、本地修改、文件冲突和路径边界。依赖不变时复用原路径环境，变化时按锁同步，不能复制虚拟环境。更新不覆盖外部用户数据。验收失败恢复原版，若发生中断，先检查恢复状态，确需回退时再运行第二条命令。

```powershell
./scripts/release/update_product.ps1 -Action status
./scripts/release/update_product.ps1 -Action rollback
```

上述默认命令只用于候选。若指定过非默认路径，恢复时使用原 `-InstallRoot`、`-BackupRoot` 和 `-WorkRoot`，其中工作路径为所选暂存目录下的 `update`。正式安装的更新与回退必须显式传入其独立路径，见[正式安装示例](two_pc_migration.md)。

备份仅保留上一版程序及恢复状态，不长期备份环境、案例或凭据。成功后仅清理本次受管暂存，失败或中断的内容留待核查。保留历史 `releases` 和尚未核实的缓存。

成品 Git 同步的正常异常会恢复本次所属文件。强制终止或断电可能留下未提交改动、`cache/product-publish/maintenance.lock` 或 `.git/sim-bim-publish.lock`；它不具备安装更新器的持久化崩溃恢复。先确认进程已结束，核对并保留本地差异，再恢复上一提交、只移除本次明确新增文件和锁，不能无差别清空目录。push 失败时先核对远端实际结果再重试，不覆盖既有 tag；候选已通过的验收证据仍应保留。若 push 已成功而 Release 或附件失败，使用相同 tag 和发布说明重试 `publish` 补齐，不把 Git 同步成功写成附件已上传。
