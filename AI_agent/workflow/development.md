# 开发、检查与发布

## 开发范围

代码按当前使用能力组织。数据模型定义在 `geometry_model`，几何算法在 `geometry`，运行基础设施在 `agent_runtime`，建筑分工与任务集成在 `agent`。开发集成、评价和维护工具留在 SDK 与 `scripts/dev`。

退出功能的代码、入口、依赖和对应旧测试一并从当前树移除；Git 保留其历史。现役性质和必要数据合同继续验证。不能用无调用的兼容层、自动修补数据或忽略异常维持旧设计。

## 文件位置

开发根目录是 `repo` 的父目录。案例、运行和缓存分别放在其下的 `cases`、`runs`、`cache`，长期归档放在 `archive`。未经归属核对，不删除用户资料或旧实验结果。

在 `acceptance/Sim BIM Agent` 验收候选，正式安装位于开发根目录旁的 `Sim BIM Agent`。构建暂存位于 `cache/release-staging`，成品 Git 缓存、发布状态与验收证据位于 `cache/product-publish`。保留工具管理的状态和报告。`repo/product/` 只存用户说明、配置与启动模板。详见[会话与环境](session_setup.md)。

## 检查

```powershell
python -B -m scripts.dev.check
python -B -m scripts.dev.check targeted tests/test_release_paths.py
python -B -m scripts.dev.check node
python -B -m scripts.dev.check all --workers 2
```

`tests/check_groups.json` 显式登记当前检查范围。默认快检验证运行、恢复、预算与关键几何性质；定向检查按改动选择，节点检查覆盖当前接口集成，`all` 运行全部登记模块。测试由 `no_billed_gate` 在导入前阻止非本地网络，不调用真实模型。

同一代码和范围的有效结果可以复用。只在新改动、失败或未解决风险需要时扩大检查，避免为收工重复全量。报告实际通过、失败、跳过和覆盖范围。

`scripts/dev/check.py` 默认在开发根目录的 `cache/pytest` 下保留每次运行的 `results.xml`，并让 pytest 回收通过用例的 `tmp_path`。失败用例的临时目录留给复现。准备好本地历史样本和 DeepSeek Harness 后，可运行 `python -B -m scripts.dev.smoke_dsh_delivery` 验证模拟交付与恢复。全量清单与样本位置见[双机工作流程](two_pc_migration.md)。

## 真实模型与独立验收

真实建模按本次用户指定的案例、模型、线路和范围执行。服务连接、模型请求、完整交付和建筑质量分别记录，不能互相代替。新发布完成实现后，由未参与修改的代理独立审查代码结构、使用说明、安装配置、输入、运行、恢复、输出与查看器。

已记录的 DeepSeek Flash 验收范围为 sm24 图纸与利苑 mesh，优先 OpenCode Go，再 Paratera，再官方 API。该任务先验证运行与交付完整性，建筑质量另行评阅。其他任务按各自授权执行。

## 提交与发布

正常提交、推送、tag 和可恢复的工作树操作已经授权。主助手统一集成，不强推共享历史，不提交用户未归属修改。源代码或行为变化后登记新的 runtime/domain 身份，既有登记不追改。

```powershell
python -B -m scripts.dev.agent_versions register
python -B -m scripts.dev.agent_versions verify
```

按[发布流程](product_repository.md)从固定的开发提交构建，先在候选自身环境验收，再发布同一份文件。输入、凭据、环境和运行结果不上传。更新保留上一版程序备份，失败时由更新器回退。

## 收尾

保存简短交接和验收证据位置，核对用户原文件、提交和远端状态，收回本轮完成且干净的工作树。任何未完成项或服务限制都如实说明。
