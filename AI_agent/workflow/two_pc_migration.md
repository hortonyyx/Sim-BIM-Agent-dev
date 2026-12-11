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

## 本机整理与切换顺序（2026-12-11）

1. **已建立独立地块。** 新项目位于 `C:/Users/Horton/Desktop/香港九龙湾地块`。初始内容取自旧主样本的筛选清单、离线底图、`样本资料/` 和 `高清建筑/`。89 个文件均已与原件核对 SHA-256，83 个 GLB 另与高清建筑清单核对。地图和案例索引均可读取，83 栋建筑各有 0 次跑测。`香港九龙湾地块样本/建筑素材库` 继续提供图纸等原始材料。旧主样本的建筑工作区、历史成果、模型选择和地块展示快照留在原处供开发复盘。12 月 7–8 日九龙湾十案的来源见[开发实跑记录](../reports/2026-12-08_kowloon_ten_case_recovery.md)。
2. **已撤下开发测试桌面入口，正式版待接入。** 原 `Sim-BIM 工作台.lnk` 指向 `D:/Sim-BIM-Agent/releases/local-only-desktop-trace-20261210/Start.cmd`，已移至 `D:/Sim-BIM-Agent/archive/desktop-entry-20261211/`。旧主样本的 `打开地块工作台.lnk` 仍用另一份安装 `Desktop/Sim BIM Agent` 启动 `workbench --parcel`，供回看历史。两份安装均为本地专用构建。当日成品仓的最新 tag 为 `release-2026-11-30.3`。后续按选定的正式 tag 从成品 Git 取回并核验安装，再创建本机日常使用的 Agent 入口。
3. **已接入原有交互地块页。** 双击项目根的 `打开香港地块.cmd`，由项目内的 `地块程序/` 独立启动地图。页面提供建筑搜索、地图定位、建筑详情和跑测记录。项目的 83 栋建筑从 `样本资料/单元总表.csv` 读取中英文名。原场景数据保存在 `样本资料/九龙湾底图.html`。原文件入口 `九龙湾地块.html` 会在服务运行时打开实时地块，服务关闭时提供基础地图预览。页面右上角可另行导出包含当时案例的离线快照。
4. **正式跑测交接待接通。** 当前独立页面提供浏览，建筑页在“新建跑测”处提示需要接入正式 Agent。后续由本机经核验的正式安装打开对应建筑工作区，按实际运行写入 `正式跑测登记/<建筑编号>/<运行ID>.json`。地块读取登记中的建筑、运行、正式 tag、成品提交、manifest SHA-256 和冻结输入摘要，与工作区相符时显示记录。开发历史仍由旧项目查看。成品接通后，再用本机正式运行验证从启动、登记到展示的全过程。
5. **按案例回传开发机。** 从本机地块导出选定案例的运行记录，包含正式版来源、冻结输入或可校验的输入引用、模型或失败信息及所需轨迹。使用独立私有 Git 同步目录或云空间传输，实际运行工作区放在 Git 检出以外。包含旧机绝对路径的记录，需要一并带上所引用的材料并检查在另一目录能否读取。现有面向展示的离线导出与用于复现的测试资料用途不同。开发机产出的新运行存入开发测试目录。

维护独立页面时，在开发环境中执行 `python scripts/release/install_parcel.py --project <地块项目目录>` 更新项目内的程序。首次设置或移动项目路径后，执行 `python scripts/release/parcel_entry.py --project <地块项目目录>` 生成启动文件及兼容的 HTML 入口。重新启动项目服务后使用更新的页面。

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

下方 `stage --release` 会原位更新默认桌面安装。当前该位置仍服务于旧地块快捷方式。首次切换应先为历史地块保留可用的查看入口，并确认验收用的目标安装。此处命令适用于完成入口切换后的常规同步。

为每次验收选新的成品 Git 检出和发行目录。`$tag`、`$expectedCommit`、`$expectedManifest` 来自新机的发布回执。下例需要对应版本的验收脚本，可用独立的开发源仓检出运行，保留本机已搁置的开发副本。先取开发仓 `main` 以识别 manifest 中的来源提交，在该来源提交上执行本次验收。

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
python scripts/release/desktop_release.py stage --release $frozen
if ($LASTEXITCODE -ne 0) { throw '本机桌面更新或验收失败' }
$install = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Sim BIM Agent'
& (Join-Path $install '.venv\Scripts\python.exe') -I -B scripts/release/verify_product.py --product $install --output (Join-Path $job 'verification')
if ($LASTEXITCODE -ne 0) { throw '本机独立验证失败' }
```

先关闭正在运行的桌面工作台再进行原位更新。正式 Git 检出、发行文件和桌面安装使用各自的目录。本机保留新生成的 `verification/report.json`，核对 `passed`、`product`、`release_manifest_sha256` 和 `live_model_requests`。这组测试覆盖环境隔离、图纸和 mesh 输入、合成演示、工作台和运行恢复。真实建模的建筑质量和耗时用选定案例另行验证。
