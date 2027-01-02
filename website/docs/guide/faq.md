---
id: faq
title: 常见问题
description: 快速查找安装、登录、模型与 Agent 排障、任务恢复、备份和授权的常见问题解答。
sidebar_position: 12
---

# 常见问题 {#faq}

本页汇总安装、配置、制作与排障中的高频问题，每个条目指向对应的完整指南。首次使用请先阅读[完整入门教程](./getting-started.md)。

## 安装、登录与数据 {#install-login-data}

### 支持哪些平台？有手机 App 吗？ {#supported-platforms}

ArcReel 提供桌面版（macOS Apple Silicon 与 Windows x64）和 Docker 自托管 Web 版（Linux、macOS、Windows WSL2 或 Docker Desktop），没有 iOS 或 Android 原生 App。安装步骤见[安装桌面版](./getting-started.md#install-desktop)与[部署与运维](../ops/deployment.md)。

### 默认登录账号是什么？忘记密码怎么办？ {#default-login}

桌面版的「本机模式」无需登录。Docker 与源码部署默认用户名为 `admin`（由 `.env` 的 `AUTH_USERNAME` 控制）。`AUTH_PASSWORD` 留空时，首次启动会自动生成密码并回写到 `.env`，不会打印到日志。Linux 和 macOS 会在回写前将文件权限收紧为仅所有者可读写（`0600`）。`AUTH_TOKEN_SECRET` 为可选项，留空会自动保存到 `projects/runtime/auth-token-secret`。

忘记密码时，修改 `.env` 中的 `AUTH_PASSWORD`，然后在 Compose 目录重建容器以载入新环境变量（普通 `restart` 不会生效）：

```bash
docker compose up -d --force-recreate
```

远程访问请保持认证开启并通过 HTTPS 反向代理、VPN 或安全隧道接入，详见[远程访问](../ops/remote-access.md)。

### Docker 镜像拉取失败或启动异常怎么办？ {#docker-issues}

拉取 Docker Hub 失败时，将镜像改为 `ghcr.io/arcreel/arcreel:latest`、配置代理或从源码构建，步骤见[镜像拉取失败时的替代方案](../ops/deployment.md#image-pull-alternatives)。容器无法启动或反复重启时，运行 `docker compose ps` 和 `docker compose logs arcreel` 检查错误，详见[部署与运维](../ops/deployment.md)。

### 项目数据存在哪里？如何升级和全站备份？ {#where-is-data}

桌面版默认保存在 macOS 的 `~/Library/Application Support/ArcReel/data` 或 Windows 的 `%LOCALAPPDATA%\ArcReel\data`（可在「全局设置 → 存储与回收站 → 本地数据目录」查看）。默认 Docker 部署保存在 Compose 目录下的 `projects/`、`.env` 及各 Harness 状态目录。升级前请先备份，步骤见[备份与升级](../ops/backup-and-upgrade.md)；从 Docker 迁到桌面版见[迁移到桌面版](../ops/deployment.md#migrate-to-desktop)。

### 项目 ZIP 与全站备份有什么区别？ {#project-zip-vs-full-backup}

项目 ZIP 用于迁移单个项目，在「项目设置 → 文件与备份」点击「导出备份…」生成，可选「仅当前版本」或「全部数据」。项目 ZIP 不包含全局供应商配置、任务和费用记录、Agent 会话与记忆、项目回收站以及成片或剪映草稿等交付文件。导入时若项目 ID 已存在，选「自动重命名导入」可保留原项目。整机灾难恢复请使用[备份与升级](../ops/backup-and-upgrade.md)中的全站备份方式。

## 供应商、模型与 Agent {#providers-and-agent}

### 开始制作前需要配置哪些凭据？遇到「配置不完整」怎么办？ {#required-credentials}

在「全局设置 → 供应商与模型」配置 API 密钥后，媒体生成与使用供应商模型的 ArcReel Agent 可共用同一套密钥；若使用订阅账号或本地程序（ACP）驱动 Agent，则在「全局设置 → Agent → 我的 Agent」单独配置。设置页的「配置不完整」提示检查三项基础能力：

1. **图片生成**：至少配置一个可用的图片供应商。当自动选择已覆盖所需生图用途（文生图、图生图）时可保留自动选择，仅在未覆盖或需要固定型号时，再到「默认模型」手动选定默认图片模型。
2. **视频生成**：至少配置一个可用的视频供应商。同样可保留自动选择，仅在未覆盖对应用途（分镜图生视频、参考生视频）或需要固定型号时，再到「默认模型」手动选定默认视频模型。
3. **ArcReel Agent**：尚无任何 Agent 时，在兼容供应商中启用受支持的文本模型会自动创建默认 Agent；也可在「我的 Agent」添加订阅账号或本地程序直连。若已有 Agent 但其绑定的供应商已失效，仅在另一供应商启用文本模型不会自动修复该 Agent——请前往「我的 Agent」将供应商 Agent 改绑到可用的兼容供应商（订阅账号与本地程序 Agent 不支持改绑，需要删除后重建或新建一个可用 Agent）。

旁白配音（TTS）对基础配置检查为可选项，任何项目使用「TTS 配音」或用 TTS 为角色生成参考音频时，都需要配置音频供应商。文本、图片、视频与配音可以跨不同供应商混搭；不要把第三方中转站密钥填进内置厂商卡片，也不要拿仅支持文本的套餐密钥（如 Coding Plan）调用图片或视频模型。在「供应商」页顶部出现缺失供应商提示时，点击能力标签（如「图片」「视频」）可直接按缺失能力筛选供应商。详见[供应商与模型配置](./providers.md)。

### 只有 OpenAI 兼容接口，能用 ArcReel Agent 吗？ {#openai-compatible-agent}

可以。在「全局设置 → 供应商与模型」添加自定义供应商并核对文本模型的调用端点（Chat Completions 由内置 Pi Harness 承载，Responses 默认由 Codex 承载），再在「全局设置 → Agent」确认就绪，并实际新建一条会话发消息验证。详见[供应商与模型配置](./providers.md)与[Harness、MCP 与记忆](./agent-engines.md)。

### 怎样接入第三方中转站？中转视频模型提示「不接受参考图」怎么办？ {#custom-provider-setup}

第三方中转站或聚合平台的 API Key 请通过[自定义供应商](./providers.md#custom-providers)（或「赞助商」预设卡片）添加接口地址、凭证和模型，不要填入内置厂商卡片（内置供应商默认请求官方地址，混填密钥可能导致 401/403）。同步或添加模型后，在模型设置中核对媒体类型和调用端点。

中转视频模型在选择器中显示「不接受参考图」，通常是因为当前所选调用端点不声明参考图输入，或模型信息、供应商参数限制将参考图上限设为 `0`。例如「NewAPI Video」（`POST /v1/video/generations`）仅支持文生视频和首帧图生视频，不能用于参考生视频。需要参考生视频时，请检查模型参数限制并按中转站实际支持的协议切换为对应原生端点、「V2 Video Generations」（`POST /v2/video/generations`，端点声明支持首尾帧、默认最多 `4` 张参考图，实际能力以模型配置为准）或「OpenAI 视频 (Sora)」（`POST /v1/videos`，最多 `1` 张参考图且与首帧互斥），也可到[市场](./market.md)查找或在「自定义端点」新建声明式端点。详见[中转站与聚合视频接口](./providers.md#custom-providers)。

如果 `POST /v1/videos` 返回 `size` 不受支持，请在[模型设置](./providers.md#model-capabilities)中按中转站要求填写具体的像素宽高。横屏和竖屏都要用时，请分别列出两种尺寸。

### Agent 无法启动或提示「服务器无法创建子进程」怎么办？ {#agent-startup-failure}

先依次核对文本模型凭证或订阅登录状态、「全局设置 → Agent」中的 Harness 探测状态、容器到上游 API 的网络与 TLS，以及 OAuth 对应的状态卷是否挂载。如果在 Windows 从源码运行后端时看到「服务器无法创建子进程」，请按[贡献指南](../dev/contributing.md)中的说明关闭热重载后启动。

### 为什么测试连接成功，实际生成还是失败？ {#connection-ok-generation-fails}

「测试连接」只执行轻量只读探测，不会发起真实付费生成，因此不能保证目标模型的实际生成权限，也无法覆盖密钥与具体媒体接口或套餐范围不匹配（例如把中转站密钥填进内置厂商卡片，或用仅支持文本的套餐密钥调用图片/视频模型引发 HTTP 401/403）、余额限流（HTTP 429）、参考图上限、时长档位或异步轮询下载问题。请展开失败任务查看上游完整状态码和错误信息，详见[供应商与模型配置](./providers.md)。

### 海外账号如何用 BytePlus ModelArk 接入 Seedream 和 Seedance？ {#byteplus-modelark}

内置火山方舟面向中国大陆站接口。海外 BytePlus ModelArk 账号请按自定义供应商添加对应区域的 ModelArk API 地址与密钥，在模型设置中绑定 Seedream 或 Seedance 调用端点并试生成；如需在 Seedance 使用素材库引用，再在「素材库账号」添加 BytePlus 账号并绑定，详见[供应商与模型配置](./providers.md)与[素材库与对象存储](./asset-storage.md)。

### 如何选择和配置决策模型？ {#choose-decision-model}

决策模型使用专用决策接口（Gemini Decisions、Vertex AI Decisions、OpenAI Decisions 或 SystemOne），不能直接用普通文本或对话模型代替。后台媒体评分与自动优选需要模型支持「评分题」并启用「图片输入」或「视频输入」（其中图片评估、超限视频回落联系表以及「自动」模式选型都需要启用「图片输入」）。若希望审片时直接核对视频动作与角色原声台词，优先选用同时支持「图片输入」「视频输入」和「音频输入」的模型（仅支持图片输入的模型会对视频抽取带时间戳的联系表核对画面，不核听原声）。

如果「设置 → 供应商与模型 → 默认模型 → 默认决策模型」显示暂无可用模型，请在供应商列表筛选「决策」或打开支持决策通道的内置供应商（Google · AI Studio、Google · Vertex AI、OpenAI、阿里百炼、Agnes）或兼容自定义供应商，点击「添加模型」完成添加并核对输入能力（如有调整再点击「保存」）。完整选型对比与配置步骤见[默认决策模型](./providers.md#decision-model)。

### 每次都要输入 `/` 才能使用创作技能吗？ {#agent-skills-triggering}

不用。Agent 可以根据你的需求自动选择匹配的技能。如果安装了多套风格技能，可以在「项目设置 → 技能」中关闭这部作品用不到的风格。详见[技能自动发现与多风格共存](./agent-engines.md#skill-triggering-and-styles)。

## 创作流程、任务与恢复 {#workflow-tasks-recovery}

### 创作类型和生成方式创建后能改吗？ {#change-mode-or-route}

不能。创作类型和生成方式在创建项目时锁定。拿不准时请先对照[模式选择表](./workflows.md#mode-selection-table)。

### 源文件支持哪些格式？ {#supported-source-formats}

支持 `.txt`、`.md`、`.docx`、`.epub` 和 `.pdf`（抽取为 UTF-8 文本）。纯扫描版 PDF 需先做 OCR，旧版 `.doc` 需先转为 `.docx`。

### 为什么流程卡住，或 Agent 没有继续执行？ {#stage-blocked}

先检查会话是否在等你确认或审批（见[权限档位](./agent-engines.md#permissions)），并确认对话中是否只委托了预览或单场戏。再点击顶栏的「下一步」打开「待处理清单」，按阶段定位缺少脚本、设定图、分镜图或视频的条目。

### 任务失败、取消或服务重启后怎么恢复？ {#task-states}

只有排队中的任务可点击「取消任务」或「全部取消」，已开始运行的任务会继续跑完以避免浪费额度。如果视频已在供应商侧生成完成只是下载失败，点「重试下载」取回结果，不会重复提交或再次计费。其他失败请先修好配置或输入再重跑，默认批量生成只补缺失项。服务重启后，已记录上游任务 ID 的可恢复视频任务会自动继续轮询；遇到读超时或 HTTP 502、504 时，手动重试前先到供应商控制台核对是否已建任务，避免重复扣费。

### 删错了内容还能找回吗？ {#recover-deleted-content}

可以。项目内被删的镜头、资产、分集或剪辑时间线会留在「项目设置 → 文件与备份」的「项目回收站」30 天；整个被删的项目留在「全局设置 → 存储与回收站」的「已删除项目」30 天。详见[文件视图与项目回收站](./files-and-trash.md)。

## 画面、配音与导出 {#visuals-audio-export}

### 怎样提高角色一致性和相邻分镜连贯性？ {#character-consistency}

先生成并审核设定图再批量出分镜和视频，确保镜头正确引用资产。工作台的分镜图生视频流程默认只传本镜分镜图作为首帧（以及可选尾帧），不自动附带角色或场景设定图；需要视频模型直接参考多张资产图时，创建项目请选择「参考生视频」。同场连续镜头可用宫格联合图统一构图，支持尾帧的视频模型可指定尾帧。详见[一致性实践](./workflows.md#consistency-practices)与[资产与分镜制作](./assets-and-storyboard.md)。

### 怎么制作长镜头？ {#long-shots}

单镜时长受当前视频模型支持的时长档位限制。只需要略微加长单镜时，可在镜头检查器单独切换支持更长时长的视频模型。超过单镜上限的连续长镜头需要拆成相邻多镜，在分镜图生视频项目中配合「宫格」（非广告项目）或「构图参考」对齐分镜图，再用「选择尾帧」指向下一镜的分镜图，最后在剪辑页修剪切点并使用「硬切」。参考生视频不提供「选择尾帧」，需按节拍拆镜并引用相同资产。完整步骤见[制作长镜头与连续衔接](./assets-and-storyboard.md#long-shots)。

### ArcReel 支持哪些配音和角色声音方式？ {#voice-over-support}

剧情、旁白和广告项目都能用 TTS 生成旁白配音。生成视频时不会合成画外音。先在「项目设置」的「配音」页选好 TTS 模型和音色，保存镜头文案后，在「分镜」点击「生成旁白配音」，或在「剪辑」选中承载旁白的片段，点击「生成配音」。在「全集」可勾选多个镜头批量生成，导出时也可只补齐当前剪辑时间线缺少的配音。详见[旁白配音与角色声音](./editing-and-export.md#voiceover-and-speech)。

角色台词默认采用「文字描述音色」。分镜图生视频和参考生视频都可以使用「参考音频」，前提是视频模型能同时接收该镜头的画面输入和角色样音。可在「项目设置」的「配音」页查看支持情况。

### 在哪里查看费用？如何控制成本？ {#view-and-control-cost}

打开「全局设置 → 用量与费用」按项目、模型和时间查看统计，切换到「Agent 会话」可按当前筛选条件汇总各会话消耗，展开行可查看该会话全部用量记录的 Token 与参考费用。按量付费调用按单价估算（缺少单价或用量时标为「未定价」），订阅套餐调用标为「订阅内」且不折算金额，最终扣费以供应商账单为准。先跑少量样片验证再批量提交，控制 Agent 长会话、推理强度与审片开销见[控制会话上下文与消耗](./agent-engines.md#session-cost-and-context)，计费与媒体成本控制见[计费与费用估算](./providers.md#billing)与[成本控制思路](./workflows.md#cost-control-practices)。

### Windows 渲染成片提示路径过长，或剪映草稿看不到怎么办？ {#export-troubleshooting}

遇到 Windows 路径过长错误时，等任务结束并退出应用，将数据目录复制到较短路径（如 `C:\ArcData`），重新打开应用在「全局设置 → 存储与回收站 → 本地数据目录」点「更改目录」指向新路径（源码部署同时更新 `ARCREEL_DATA_DIR`，若显式设置了指向旧目录的 SQLite `DATABASE_URL` 也一并更新并重启），确认项目正常后再删除旧目录并重新渲染。剪映草稿不可见或缺少片段见[剪映草稿导出](./jianying-export.md)。

## 许可与排障求助 {#license-and-support}

### 可以商用或二次开发吗？ {#commercial-use}

ArcReel 按 [AGPL-3.0](https://github.com/ArcReel/ArcReel/blob/main/LICENSE) 开源，并附带 [NOTICE](https://github.com/ArcReel/ArcReel/blob/main/NOTICE) 中的署名与修改声明要求。ArcReel 名称与 Logo 不在 AGPL-3.0 授权范围内。如需商业授权，请联系 [support@arc-reel.com](mailto:support@arc-reel.com)。本说明不构成法律意见。

### 遇到错误时如何收集诊断信息并提交 Issue？ {#diagnostics-and-support}

展开失败任务查看详情，查看 `docker compose logs arcreel`，或在「全局设置 → 关于」下载「诊断包」。分享到 [GitHub Issues](https://github.com/ArcReel/ArcReel/issues) 前，务必人工检查并删除所有 API Key、Token、密码、`.env`、私有地址和敏感项目内容，同时附上 ArcReel 版本、运行方式、复现步骤、所选供应商与模型以及上游状态码。
