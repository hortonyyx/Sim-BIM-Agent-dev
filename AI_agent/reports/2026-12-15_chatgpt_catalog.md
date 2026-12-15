# 2026-12-15 开发版 ChatGPT 订阅模型验收

开发工作台刷新并重新读取本机目录后，9 个可选模型的标识、显示名和顺序与授权账号的在线目录完全一致。模型选择仍以[当前账号的目录](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference)为准。未登记的型号仍须先核对本地预算配置。完整名单和操作步骤见[订阅说明](../workflow/chatgpt_subscription_runtime.md#模型目录与资格边界)。

## 新增模型的真实验证

使用 [smoke_chatgpt_vision.py](../../scripts/dev/smoke_chatgpt_vision.py) 和 `chatgpt-subscription` 线路，推理强度设为 `low`。每个型号各读取一张随机排列的三色色块图，调用一次本地只读工具，再返回颜色顺序和工具生成的随机值。每次响应中的型号均与请求一致。

| 型号 | 真实请求 | 工具调用 | 服务端报告的 tokens | 结果 |
| --- | ---: | ---: | ---: | --- |
| [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra) | 2 | 1 | 665 | 通过 |
| [GPT-6.2 Astra](https://developers.openai.com/api/docs/models/gpt-6.2-astra) | 2 | 1 | 673 | 通过 |
| [GPT-5.6 Luna](https://developers.openai.com/api/docs/models/gpt-5.6-luna) | 2 | 1 | 703 | 通过 |
| 合计 | 6 | 3 | 2,041 | 全部通过 |

三次测试均未重试、切换模型或调用按量付费 API。表内数字是响应中的用量统计，套餐实际扣减以 ChatGPT 用量页为准。本轮没有上传建筑资料、运行完整建模案例或重测原有 6 款模型的推理。

## 预算和兼容性

- 三款模型的原生上下文均为 1,050,000 tokens。当天订阅目录给出的默认值是 272,000，上限字段为 872,000。本地按默认值预检，输出预留为 32,000。未验证扩展窗口。
- [官方图片规则](https://developers.openai.com/api/docs/guides/images-vision#model-sizing-behavior)列明 GPT-5.6 Luna 高细节图片先限制最长边为 2,048 像素，再限制为 2,500 个 32 像素图块，估算倍率为 1.2。原始图片仍按请求的细节等级发送。表内没有单列新版 Astra 的倍率，两者暂按 GPT-6 Astra 的图块估算值预留双倍用量。
- 原有 6 款的模型配置保持不变，以保留已有任务记录的预算参数。新字段只在设置图片边长限制的型号上写入恢复配置。

## 版本与证据

开发源码提交 `81d0a586`，运行时 `runtime-v93-20261215`，领域版本 `domain-v220-20261208`。版本校验通过，18 个相关模块共 488 项离线测试通过。正式安装和候选安装均未更新。

本机证据位于开发根目录的 `cache/subscription-catalog-20261215-326afa30/live/<型号>/smoke_result.json`。离线测试报告位于 `cache/pytest/474b43e318a3/results.xml`。
