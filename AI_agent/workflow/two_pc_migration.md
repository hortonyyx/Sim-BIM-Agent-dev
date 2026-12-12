# Sim-BIM Agent 双机开发、成品发布与香港地块

新机承担开发、完整回归、成品打包测试及正式发布。本机从已有成品仓 `CRIBE-Lab/Sim-BIM-Agent` 取回指定 Release 的 Git tag，用本机桌面安装独立验证。新机的打包成品测试通过后即可发布，本机复验随后进行。两台机器分别保存各自的验证报告。

## 三部分与两个使用入口

| 部分 | 入口与职责 | 数据归属 |
|---|---|---|
| 开发版 | 迁移前在本机、迁移后在新机。Codex 或其他开发 AI 按需从源码、CLI 或测试脚本发起局部测试和完整案例；发布前另验收打包成品 | 测试结果留在开发工作区，包括使用香港建筑输入生成的结果 |
| 正式成品 | 本机独立的 Sim-BIM Agent 工作台，使用已发布 tag 对应的程序，可打开普通建筑工作区 | 程序按成品 Git 更新。使用者的输入、模型、轨迹存放在各自的工作区 |
| 香港地块 | 本机独立的地块页面，管理建筑资料、正式跑测记录及选中的展示模型 | 本机用户为该地块用正式成品发起的运行，按建筑 ID 登记。成功、失败和中断保留各自终态，展示模型从有交付的记录中选择 |

同一栋楼可以在两台机器上测试。开发机取回地块案例后，在单独工作区复现和修改。即使开发测试完整交付模型，也只保留在开发侧。修复随下一个正式 tag 发布后，本机从正式版重跑，才会在地块产生该版本的新记录。

开发迁移完成后，本机开发副本原位搁置，日常开发和回归转到新机。本机的日常工作是从成品 Git 同步正式版、运行香港地块案例，并将地块跑测数据同步给开发机。本机此前用开发版跑过的九龙湾十案及其他测试均归开发历史，具体带哪些工作区、模型、轨迹和材料，在迁移开发版时再定。

## 本机整理与切换顺序（2026-12-12）

1. **桌面并列放两个项目文件夹。** 本机桌面的 `香港九龙湾地块` 集中保管筛选清单、底图、83 栋高清 GLB、建筑素材库（497 份附件、选案资料、44 张已备建模 PNG 和 10 份来源清单）、地块程序与工作区。资料按建筑编号组织，建筑详情中的“建筑素材”可查看原件和建模输入。资料在提交跑测时由使用者选择。旧样本的历史工作区、模型和快照继续留在原处。12 月 7–8 日九龙湾十案的来源见[开发实跑记录](../reports/2026-12-08_kowloon_ten_case_recovery.md)。
2. **本机成品按 Git tag 独立安装。** 打开 `C:/Users/Horton/Desktop/Sim-BIM Agent（正式版）`，双击目录内的 `Sim-BIM Agent（正式版）.lnk`。此入口调用成品自带的 Python 和本机 `%LOCALAPPDATA%/Sim-BIM-Agent/integration/` 适配程序，支持地块跑测登记。每次按 Git tag 完整核验后，绑定脚本在成品目录内生成本机入口。当前版本为 `release-2026-11-30.3`，成品提交 `c2f4a564f828adf8cb755db89672f399d101f1ee`。正式程序文件与 Git 发行清单逐项一致。普通成品窗口和建筑窗口使用原产品界面，连接设置可共用，普通成品的上次工作区与旧桌面安装分别保存。旧主样本目录的快捷方式仍可回看开发历史。
3. **地块通过本机服务查看。** 双击项目根的 `打开香港地块.cmd`，由项目内的 `地块程序/` 启动地图。原场景数据在 `样本资料/九龙湾底图.html`，83 栋建筑的中英文名来自 `样本资料/单元总表.csv`。页面右上角可按需下载当时的展示快照。
4. **成品与地块共用建筑工作区。** 地块点“新建跑测”会在新窗口打开该楼的正式 Agent 工作区。首次由地块创建的草稿带该楼高清 GLB，已有草稿沿用保存的材料和设置。已有交付的版本可点“从此版本编辑”，在成品查看器中确认修改并保存为子运行。直接从成品目录打开正式版时，选择 `香港九龙湾地块/工作区/KB-xxx` 作为工作区，首次在空工作区中按需添加输入。两种入口都在该目录读写原生草稿、运行和模型。正式启动程序在对应运行建立时将发行身份和输入摘要写入项目的 `正式跑测登记/`。用户可以先关地块服务，随后打开地图查看首建、修订关系和失败记录。地块继续从各栋已登记的运行中选择展示模型。
5. **结束后增量回传。** 在地块项目内双击「导出新增跑测.cmd」，按正式跑测登记生成「跑测增量/KB-xxx/运行编号.zip」。每份含版本、冻结输入、轨迹、交付模型或失败信息，Edit 另含父本快照。已存在且身份相符的包跳过，冲突报错。未结束、未登记和开发测试均跳过。只将「跑测增量」通过独立私有同步目录或云服务传给开发机，也可在命令行加 --output 指向专用目录。目的目录要保留已导出的包。地块项目和素材全集留在本机，开发机解压到独立的回归测试目录。页面右上角下载的展示快照单独使用。

维护独立页面时，在开发环境中执行 `python scripts/release/install_parcel.py --project <地块项目目录>` 更新项目内的程序。首次设置项目时，执行 `python scripts/release/parcel_entry.py --project <地块项目目录>` 生成服务启动器、增量导出工具和 83 个可在成品中选择的建筑工作区。重新启动项目服务后使用更新的页面。

## 迁移日再选基线和资料

1. 从核验过的正式 tag 读取成品提交、`source_commit` 和 manifest SHA-256，作为成品对照基线。开发源仓为 `hortonyyx/Sim-BIM-Agent-dev`。迁移当日另行确认要接续的开发分支与提交，保留其在正式版本之后的开发进度。
2. 盘点当日的未提交修改、未跟踪报告、未推送的开发分支和 stash。按实际需要私下复制，沿用开发检出内的原相对路径。个人文档、案例、真值和连接凭据均留在 Git 发行内容之外。模型服务在新机重新授权。
3. Windows 新机准备 Git、uv、Python 3.12、Node.js、GitHub CLI 及发布权限。需要真实建模或 DSH 离线恢复回归时安装 DeepSeek Harness。在 `D:\Sim-BIM-Agent\repo` 克隆开发仓，检出迁移当日选定的开发分支与提交。运行 `uv sync --frozen --python 3.12` 并点载 `. .\scripts\activate_windows.ps1`。
4. 新机首次建桌面安装时，用正式 Release 解压到系统桌面下的 `Sim BIM Agent` 并运行其中的 `setup.ps1`。以后的 `desktop_release.py stage` 使用这份既有安装和它自己的 Python 环境。

2026-12-01 的实测基线为 `release-2026-11-30.3`，成品提交 `c2f4a564f828adf8cb755db89672f399d101f1ee`，开发提交 `41810c9f47457d0b465312c49b9e05121378aa61`。干净检出时，该历史提交登记的 7 个文件字节含特殊换行。迁移日先运行 `python scripts/dev/agent_versions.py verify`。若仍复用此登记，三个文件 `src/workbench/revisions.py`、`src/workbench/static/viewer-host.js`、`src/workbench/static/viewer.html` 仅末行使用 CRLF；另四个文件 `scripts/tool_scripts/bim_display_language.py`、`scripts/tool_scripts/bim_viewer_legacy_names.py`、`scripts/tool_scripts/render_geometry_viewer.py`、`src/agent/geometry/openings.py` 全文使用 CRLF。可私下复制旧机对应文件，逐个核对当前登记中的 SHA-256 及其 LF 规范化后的 Git blob，再通过版本校验。此次按此条件还原后，干净检出重建的 280 个程序文件及 manifest 与已装桌面版逐字节相同。若迁移日版本已变化，以上文件名单仅作旧版诊断。

## 完整测试所需资料

| 测试用途 | 来源、复制位置和验证方法 |
|---|---|
| 当前全部离线模块 | 开发仓内的 `tests` 和已跟踪 fixtures；用下方命令从当日清单动态选取全部模块。 |
| SM25 和利苑冷启动、质量对照 | 当日仍采用 11/19 基准时，按 `runs/unified-review-20261119/review.py verify` 的依赖收取输入、冻结记录、评价及参照产物，保留原 `cases`、`runs` 相对路径。此次核实最小集合 44 份。原始清单含绝对 D 盘路径。模型仅接收对应案例的 inputs，评价端另读真值。 |
| DSH 交付、恢复 | `cases/lee-garden-six-full-dsh-sol61-fixed-20261106/private/dsh/work/bim` 原结构，当前 335 份；运行 `python scripts/dev/smoke_dsh_delivery.py --fixture <目录> --dsh-executable <程序路径>`。测试使用本地模拟模型服务。 |
| 幸福中心实测 | 新跑仅需原工作区 `materials` 的三份输入。若要接着编辑某个历史模型，另迁 `project.json`、`materials` 和完整 `runs`；现版工作台的已有链接绑定旧项目绝对路径。 |
| 历史取证 | `repo/case_tests`、`AI_agent/logs`、外层历史 `runs`、发布验收档案按具体问题取用。迁移日选定需复现的实验后再制包。 |

在新机开发库根目录执行以下 PowerShell。当前快检 53 个模块、节点检查 70 个，完整清单 268 个。完整脚本结束时查看本次 JUnit 报告里的失败和跳过项。

```powershell
$allModules = @((Get-Content -Raw tests/check_groups.json | ConvertFrom-Json).modules.PSObject.Properties.Name)
python scripts/dev/check.py node @allModules
```

## 新机直接发布打包成品

按开发流程登记本次变更，把已测试开发来源提交纳入开发仓的 `origin/main`。若合并或 squash 改变了最终用于打包的 SHA，从最终提交重跑成品测试。`gh` 登录需能够向成品仓写入 Git 并创建 Release，Git 的开发库 origin 应为 `https://github.com/hortonyyx/Sim-BIM-Agent-dev.git`。

```powershell
python scripts/dev/agent_versions.py verify
python scripts/release/desktop_release.py stage
python scripts/release/desktop_release.py publish --tag $tag --notes-file $notesFile
python scripts/release/desktop_release.py status
```

`$tag` 为本次正式版本号，`$notesFile` 为发布说明文件。`stage` 将固定来源构建的发行内容安装到新机桌面，用安装版自己的 Python 完成隔离测试。发布复用这一份通过测试的字节。新机向本机提供正式 tag、成品 Git 提交、开发来源提交、manifest SHA-256，以及新机验证报告的位置。发布后核对 `git_synced` 和 `release_ready`。

## 本机从成品 Git 取回后独立验证

本机从正式 tag 更新固定安装 `C:/Users/Horton/Desktop/Sim-BIM Agent（正式版）`。预先结束该安装的普通工作台和各建筑窗口所用的服务进程，等待正在进行的运行结束。开发机仍用自己的桌面安装验收候选。

为每次验收选新的成品 Git 检出和发行目录。`$tag`、`$expectedCommit`、`$expectedManifest` 来自新机的发布回执。下例需要对应版本的验收脚本，可用独立的开发源仓检出运行，保留本机已搁置的开发副本。先取开发仓 `main` 以识别 manifest 中的来源提交，用该来源提交对应的验证器核对成品。下例的更新和绑定工具来自包含本机独立入口的维护版本。

```powershell
git fetch origin refs/heads/main:refs/remotes/origin/main
$job = Join-Path 'D:\Sim-BIM-Agent\cache\independent-acceptance' ([guid]::NewGuid().ToString('N'))
$gitCopy = Join-Path $job 'product-git'
$frozen = Join-Path $job 'release'
git clone --depth 1 --branch $tag https://github.com/CRIBE-Lab/Sim-BIM-Agent.git $gitCopy
if ($LASTEXITCODE -ne 0 -or (git -C $gitCopy rev-parse HEAD) -ne $expectedCommit) { throw '成品提交不符' }
python scripts/release/sync_product_repo.py export --repository $gitCopy --destination $frozen
if ($LASTEXITCODE -ne 0) { throw 'Git 成品导出校验失败' }
if ((Get-FileHash (Join-Path $frozen 'release-manifest.json')).Hash -ne $expectedManifest) { throw '清单 SHA-256 不符' }
$install = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Sim-BIM Agent（正式版）'
./scripts/release/update_product.ps1 -Action update -Release $frozen -InstallRoot $install -BackupRoot 'D:/Sim-BIM-Agent/archive/official-product-backup' -WorkRoot 'D:/Sim-BIM-Agent/cache/official-product-update'
if (-not $?) { throw '本机正式安装更新失败' }
& (Join-Path $install '.venv\Scripts\python.exe') -I -B scripts/release/verify_product.py --product $install --output (Join-Path $job 'verification')
if ($LASTEXITCODE -ne 0) { throw '本机独立验证失败' }
python scripts/release/bind_official_product.py --repository $gitCopy --product $install --tag $tag --verification (Join-Path $job 'verification/report.json')
if ($LASTEXITCODE -ne 0) { throw '本机正式版本登记失败' }
```

先关闭正在运行的桌面工作台再进行原位更新。正式 Git 检出、发行文件和桌面安装使用各自的目录。本机保留新生成的 `verification/report.json`，核对 `passed`、`product`、`release_manifest_sha256` 和 `live_model_requests`。这组测试覆盖环境隔离、图纸和 mesh 输入、合成演示、工作台和运行恢复。真实建模的建筑质量和耗时用选定案例另行验证。
