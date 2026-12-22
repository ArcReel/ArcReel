---
name: adapt-custom-endpoint
icon: terminal
description: 当用户要求把采用 JSON 提交后轮询协议的视频或图片供应商接入 ArcReel，或要求编写、验证、测试、保存自定义调用端点定义时使用。
---

# 适配自定义调用端点

使用技能自带的 `scripts/custom_endpoint.py` 调用 ArcReel HTTP API。按创作者委托和会话生效档位（`approval-required`、`auto-accept-edits`、`auto`、`full-access`）推进。外部会话服从宿主授权。试生成可能扣费，覆盖会替换现有定义。只执行委托范围内获准的操作，遇到审批等待结果，拒绝后停止该操作。命令行确认参数不能代替授权。

## 工作流

1. 读取用户提供的供应商文档 URL；无法读取时请用户粘贴提交、查询任务与响应示例。
   确认协议属于 JSON 请求/响应的「提交后轮询」形态。签名鉴权、multipart 请求或按素材切换路由
   无法由声明式定义表达，直接说明缺口。
2. 需要编写或修正定义时读取[定义格式](references/definition-format.md)，在工作目录创建定义 JSON、
   测试参数 JSON，以及供应商提供的真实响应样本。凭证优先引用 ArcReel 已保存的自定义供应商
   `provider_id`；不得把 API Key 写入项目文件、命令参数或回复。
3. 运行当前技能目录下的 `scripts/custom_endpoint.py`，用 `validate <definition.json>` 子命令校验。
   修正到 `errors` 为空。`schema_version.level` 非 `direct` 或仍有 `warnings` 时，修正或向用户说明接受的原因和影响；用 `hints` 准备测试所需的接口地址和模型。
4. 对供应商的提交与轮询响应分别运行 `check-response`；定义包含 `result` 时也检查取件响应。
5. 运行 `preview-request`，核对 URL、method、打码后的 headers、body 与素材摘要。定义有必需素材时，
   用 `--start-image` / `--end-image` / `--reference-images` / `--reference-audio-files` 附上对应文件。
6. 只要求验证或预览时，到此报告结果。获准试生成时沿用预览素材运行 `trial-run ... --confirm-cost`，用 `trial-status <run-id>` 查询终态。报告脱敏后的结果和错误。测试未成功时标明未验证，只有委托包含保存未验证定义时才继续。
7. 保存前再次运行 `validate`。用 `save` 新建，遇同作者同名定义时默认另存副本。委托覆盖且已获授权时，核对目标后用 `save ... --endpoint-id <id> --confirm-overwrite`。以返回的 `ce-<id>` 核实保存结果。

## 连接

在当前工作区根目录运行脚本。脚本读取 `setup-arcreel-skills` 创建的 `.arcreel/settings.json`，从
`mcp_url` 派生同实例的 `/api/v1` 地址，并用 `api_key` 鉴权；配置缺失或无效时先使用 `setup-arcreel-skills`，
不回退到 localhost。

设置 `ARCREEL_EMBEDDED_AGENT=1` 时，脚本优先使用 `ARCREEL_API_BASE` 与 `ARCREEL_API_TOKEN`；该 JWT
有效期 15 分钟且不续期，API 调用返回 401 时告知用户重开会话获取新 token。
`AUTH_ENABLED=false` 的本地部署可留空 token。
