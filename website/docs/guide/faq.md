---
id: faq
title: 常见问题
sidebar_position: 11
---

# 常见问题 {#faq}

本文汇总 ArcReel 当前版本中最常见的安装、配置、制作与排障问题。第一次使用时，建议先阅读[完整入门教程](./getting-started.md)。具体供应商和模型能力以设置页当前显示为准。

## 使用 ArcReel 前需要了解哪些能力边界？ {#capability-boundaries}

- 媒体生成依赖第三方模型服务，生成速度、可用性、内容策略和成本受供应商影响。
- 长篇内容仍需要人工审核分集、角色资产和关键剧情节点，ArcReel 的目标是增强创作者，而不是完全取消审核。
- 不同视频模型对参考图数量、视频时长、首尾帧、音频和地区可用性的支持不同。
- 单机使用可安装 macOS（Apple Silicon）或 Windows（x64）桌面版。服务器部署优先推荐 Linux 或 WSL2 上的 Docker。
- 生产环境应使用 PostgreSQL、HTTPS、强密码和定期备份，不建议直接把未加保护的 `1241` 端口暴露到公网。

## 安装、部署与更新 {#install-deploy-update}

### 推荐怎样安装？Windows 可以直接运行吗？ {#how-to-install}

可以。按使用场景选择：

- **在自己的电脑上使用**：[安装桌面版](./getting-started.md#install-desktop)。支持 Windows（x64）和 macOS（仅 Apple Silicon）。Windows 安装包暂未签名，首次运行时 SmartScreen 可能弹出警告。
- **在服务器上长期运行，或使用 Intel Mac、Linux**：按[入门教程的 Docker 步骤](./getting-started.md#clone-repository)部署。Windows 上可使用 WSL2 或 Docker Desktop。
- **从源码运行**：适合开发和调试。Windows 原生环境可以直接运行 Python 后端，但需自行准备依赖，并避开 [`--reload` 的限制](#windows-reload-agent)。日常使用请选择桌面版或 Docker。

Docker 的运行与权限边界见[容器权限与运行边界](../ops/deployment.md#container-permissions-and-sandbox)。

### Docker 镜像拉取失败怎么办？ {#docker-pull-fails}

将 Compose 中的镜像改为 `ghcr.io/arcreel/arcreel:latest`，或为 Docker 配置代理，也可以从源码构建。见[镜像拉取失败时的替代方案](../ops/deployment.md#image-pull-alternatives)。

### Docker 启动后打不开，或者容器反复重启怎么办？ {#docker-wont-start}

在使用的 Compose 目录查看 `docker compose ps` 与 `docker compose logs arcreel`，先查[服务无法启动](../ops/deployment.md#service-wont-start)；容器权限与多 Harness 状态卷配置见[容器权限与运行边界](../ops/deployment.md#container-permissions-and-sandbox)。

### 默认登录账号是什么？忘记密码怎么办？ {#default-login}

桌面版的本机模式无需登录。Docker 和源码部署的默认用户名是 `admin`，可通过 `.env` 中的 `AUTH_USERNAME` 修改。`AUTH_PASSWORD` 留空时，首次启动会生成密码并回写到当前部署目录的 `.env`，不会把明文密码打印到日志。

忘记密码时，修改 `.env` 中的 `AUTH_PASSWORD`。Docker 部署需要重建容器以重新载入环境变量：

```bash
docker compose up -d --force-recreate
```

源码部署则直接重启 ArcReel 服务。切勿在公网部署环境中关闭身份认证。

### 修改 `.env` 后为什么没有生效？ {#env-changes-not-applied}

修改 Compose 目录中的 `.env` 后，执行 `docker compose up -d` 重新创建受影响的容器。普通重启沿用创建容器时的环境变量。变量说明见[环境变量](../ops/deployment.md#environment-variables)。

### Docker 怎样更新？更新会丢失项目吗？ {#docker-update}

先备份，再按[升级步骤](../ops/deployment.md#upgrade)拉取镜像并启动。启动时会迁移数据库和项目结构。需要回到旧版本时，请恢复升级前的备份。设置页「关于」可以检查更新并打开发布页。

### 项目和配置存在哪里？怎样备份或迁移？ {#where-is-data}

桌面版的数据目录默认为 macOS 的 `~/Library/Application Support/ArcReel/data` 或 Windows 的 `%LOCALAPPDATA%\ArcReel\data`，可在「设置 → 存储与回收站 → 本地数据目录」查看。备份时先退出桌面版，再复制整个目录。从 Docker 或源码部署迁移见[迁移到桌面版](./upgrade-1.0.md#migrate-to-desktop)。

默认 Docker 部署的数据根为 Compose 目录下的 `projects/`，同目录下还有 `.env` 与各 Harness 状态目录（`claude_data/`、`codex_data/`、`gemini_data/`、`pi_data/`）。使用 PostgreSQL 部署时还需备份数据库，启用图片对象存储后还需保留存储桶中的对象。参见[持久化目录](../ops/deployment.md#sqlite-volumes)和[备份与恢复](../ops/deployment.md#backup-and-restore)。

## 首次配置与 Agent {#setup-and-assistant}

### 开始制作前需要配置哪些凭据？ {#required-credentials}

在「设置 → 供应商与模型」配置[统一供应商](./providers.md#media-and-text-providers)的 API 密钥即可同时满足文本、图片、视频、配音与 ArcReel Agent 所需；若希望使用官方订阅 OAuth 账号或本地 ACP 命令驱动 Agent，也可在「设置 → Agent」单独配置[智能体直连](./providers.md#assistant-providers)。如果生成失败，请先检查项目设置中实际选用的模型。

### 只有 OpenAI 兼容接口，能用 ArcReel Agent 吗？ {#openai-compatible-agent}

可以。先确认供应商支持的是 Chat Completions 还是 Responses。只提供 `/chat/completions` 的服务也能用，无需另配 Anthropic 接口。

1. 在「设置 → 供应商与模型」[接入自定义 API 网关](./providers.md#agent-gateway)，启用文本模型。在「模型设置」核对主调用端点，仅通过模型发现还不能确认协议匹配。
2. 在「设置 → Agent」检查[Harness CLI](./agent-engines.md#cli-lifecycle)。Chat Completions 使用 Pi，Responses 默认使用 Codex。
3. 新建会话，选中该模型并发送一条消息。供应商页的「发送测试消息」只验证文本调用，实际对话才能验证 Agent 是否能启动并回复。

### 怎样让 Agent 开始或继续制作？ {#start-or-resume-assistant}

在项目右侧打开 Agent，直接说明「开始制作」或「继续制作」即可。Agent 会检查项目当前状态，从尚未完成的阶段继续，并在需要审核剧本、资产或分镜时等待确认。

如果 Agent 提示未登录、无法启动或没有可用模型，先确认：

- 使用统一供应商模型时，在「设置 → 供应商与模型」已配置有效凭证并启用至少一个受支持的文本模型，且在「设置 → Agent」已安装对应承载 Harness 的 CLI；
- 使用 OAuth 订阅直连时，在「设置 → Agent」确认直连已保存、OAuth 已登录且对应 CLI 已安装就绪；
- 使用本地 ACP 直连时，在「设置 → Agent」确认直连已保存且本地 ACP 命令配置正确、可执行。

模型发现告警不一定阻断消息调用，但应核对实际模型 ID。

### 出现智能体启动失败、启动超时或 `Control request timeout` 怎么办？ {#assistant-startup-failure}

这些提示表示底层智能体 CLI 进程没有正常启动或未能及时完成初始化，不等同于剧本内容错误。依次检查：

1. 确认供应商凭证和文本模型已启用，或订阅账号已登录、本地 ACP 命令可用。核对模型 ID 与服务端提供的 ID 是否一致。可在「设置 → Agent → Harness」查看本机 CLI 探测状态并[配置路径](./agent-engines.md#cli-lifecycle)（桌面版和 Docker 镜像已内置 Pi CLI）。
2. Docker 容器或服务器能否访问目标上游 API 或 OAuth 授权地址，代理、DNS 和 TLS 是否正常。
3. OAuth 接入在容器重建后是否挂载了对应 Harness 的状态卷（`claude_data/`、`codex_data/`、`gemini_data/`、`pi_data/`）。
4. 在「设置 → 关于 → 诊断包」下载诊断包，查看报错时间点附近的具体上游状态码。

连通性检查只代表最小请求成功；长会话仍可能受到额度、上下文长度、限流或代理超时影响。

### Windows 从源码启动后，Agent 提示事件循环不支持创建子进程怎么办？ {#windows-reload-agent}

在 Windows 原生环境用 `--reload` 启动后端时，uvicorn 会改用不支持子进程的事件循环，Agent 无法拉起 Claude Code。界面显示「后端的事件循环不支持创建子进程」，旧版本只显示 `Failed to start Claude Code:`，冒号后为空。

去掉 `--reload` 重新启动后端：

```bash
uv run uvicorn server.app:app --port 1241
```

也可以运行 `uv run python -m server.app`，它在 Windows 上不启用 reload，监听地址取 `LISTEN_HOST` 与 `LISTEN_PORT`。不启用 reload 时，修改代码后需要手动重启后端。

### 子 Agent 需要独立的 Git 工作目录吗？ {#subagent-isolation-worktree}

内嵌 Agent 通过 `delegate_task` 委派一层子会话。子 Agent 在同一项目内工作，沿用主会话的模型、连接和权限上限。主会话先确定共用资产，再把独立分集交给子 Agent。子会话不能继续委派。

如果遇到 `Refusing to use … as an isolation worktree`，先核对是否在使用旧版或宿主原生的委派流程。当前项目会话的委派无需迁移数据目录或创建 Git 工作树。

## 供应商、模型与 API {#providers-models-api}

### ArcReel 支持哪些供应商和模型？ {#supported-providers}

支持范围以设置页当前的内置供应商、模型列表和能力标记为准。一个供应商被支持，不代表它的所有模型、账号区域和输入形式都可用；图片、视频、文本、语音以及参考图、尾帧、时长和分辨率能力都按具体模型判断。

不要仅根据模型名称猜测能力。新增或调整模型后，应重新确认其媒体类型、调用端点和账号权限。

### 海外账号可以用 BytePlus（ModelArk）接入 Seedream 和 Seedance 吗？ {#byteplus-modelark}

可以。内置「火山方舟」面向中国大陆站接口地址与国内模型 ID；海外 BytePlus ModelArk 账号请按自定义供应商接入：

1. 在「设置 → 供应商与模型」添加[自定义供应商](./providers.md#custom-providers)，接口地址填 BytePlus 控制台对应区域的 ModelArk API 地址（例如 `https://ark.ap-southeast.bytepluses.com/api/v3`），填 BytePlus API Key，添加 BytePlus 模型 ID 或推理接入点 ID。
2. 在「模型设置」核对调用端点：Seedream 选「Seedream (1K)」或「Seedream (2K)」，Seedance 选对应的「火山方舟 (Seedance 1.x / 2.0 / 2.5)」，按需在「模型信息」关联目录条目，再用「试生成」验证真实调用。
3. 如需在 Seedance 2.0 / 2.5 使用素材库 `asset://` 引用，在「设置 → 供应商与模型 → 素材库账号」添加「BytePlus（国际站）」账号并绑定到该自定义供应商，见[素材库与对象存储](./asset-storage.md#configure-asset-storage)。

### Base URL 应该怎样填写？ {#base-url-format}

优先选择内置供应商，让 ArcReel 使用内置地址。自定义供应商应填写服务商 API 文档给出的协议根地址，不要填写控制台网页地址，也不要盲目为所有地址追加同一个 `/v1` 或 `/v1/messages` 后缀。

如果请求返回 `404 page not found`，通常需要核对：

1. 当前选择的是哪种发现协议和调用协议。
2. Base URL 是否指向正确区域和 API 根路径。
3. 服务端是否真的实现了对应的模型列表和生成端点。

### 怎样接入自定义供应商？ {#custom-provider-setup}

按[自定义供应商](./providers.md#custom-providers)添加接口地址、凭证和模型。获取到模型列表后，为实际生成所用的模型核对媒体类型和调用端点。

### 获取模型列表失败，或者出现 `model_not_found` 怎么办？ {#model-list-failure}

按以下顺序检查：

1. 使用服务端公布的精确模型 ID，不要使用展示名称。
2. 确认 Base URL、账号区域与 API Key 匹配。
3. 确认账号已开通该模型，并有相应模态的调用权限。
4. 确认模型已启用，媒体类型和调用端点配置正确。
5. 检查项目级设置是否仍覆盖着旧模型。

部分兼容服务没有实现模型列表接口，此时可以手动登记模型；但如果真实调用仍返回 404，应由服务提供方确认路由和权限。

### 为什么连通性检查成功，实际生成仍然失败？ {#connection-ok-generation-fails}

连通性检查主要验证凭据、网络和模型发现是否可用，不会完成一次真实的付费图片或视频生成，因此无法覆盖：

- 模型的生成权限、余额和并发额度
- 参考图、尾帧、分辨率、宽高比和时长限制
- 自定义模型的媒体类型与调用端点
- 异步任务的轮询和结果下载

先确认项目实际使用的供应商和模型，再查看失败任务中的完整上游状态码与错误信息。

### 遇到 401/403、429 或网络超时怎么办？ {#auth-rate-limit-timeout}

- **401/403**：检查 API Key 是否有效、是否与 Base URL/区域匹配，以及账号是否开通目标模型。
- **429**：检查余额、套餐额度、RPM 和并发限制；降低对应图片、视频或语音通道的并发，等待额度窗口恢复后再试。
- **网络或超时**：从部署 ArcReel 的服务器检查 DNS、TLS、代理和 API 域名连通性。浏览器能访问不代表服务器容器可以访问。

提交媒体生成请求时，如果发生读超时或网关返回 HTTP 502、504，供应商可能已经创建任务并开始计费。手动重试前，先到供应商控制台核对任务和扣费记录，避免重复提交。

## 项目流程与任务 {#project-workflow-and-tasks}

### 项目模式以及分镜和参考生视频怎样选择？创建后能改吗？ {#choose-mode-and-route}

创作类型与生成方式在创建项目时确定，创建后不可更改。需要审核每个分镜的起始画面时选「分镜图生视频」；希望直接把资产图等素材交给视频模型时选「参考生视频」，并先确认所选模型支持对应输入。需要多宫格分镜时，在支持的分镜图生视频项目中开启，详见[模式选择表](./workflows.md#mode-selection-table)。

供应商没有收到预期的图片时，检查该分镜的起始图或视频单元引用的资产图，再核对[模型的生效能力](./providers.md#model-settings)。

### 源文件支持哪些格式？ {#supported-source-formats}

当前支持 `.txt`、`.md`、`.docx`、`.epub` 和 `.pdf`。上传后会统一抽取为 UTF-8 文本。

无法提取文字的扫描版 PDF 不能直接使用，需先做 OCR 识别；旧版 `.doc` 文件请先转换为 `.docx`。若 TXT/Markdown 出现乱码，请转换为常见文本编码后重新上传。

### 为什么下一阶段不能进入，或 Agent 没有继续执行？ {#stage-blocked}

先核对会话里约定的交付范围，以及是否有待处理的[审批](./agent-engines.md#session-permissions)或提问。只委托预览时，Agent 会停在预览。要继续制作，说明下一步和目标集。再查看集页的「制作状态」与失败任务。

1. 检查本集是否已有正式脚本。可以从空稿开始编写，也可以在已有脚本上继续编辑。
2. 检查脚本引用的资产及所需资产图。分镜图生视频还需可用的分镜图。
3. 等待排队或运行中的任务。任务失败时展开详情，按提示修正输入或配置。

各阶段的审核项见[标准生产阶段](./workflows.md#production-stages)。

### 任务排队、运行、失败、取消或服务重启后应该怎么办？ {#task-states}

图片、视频和语音使用独立任务通道。只有处于排队中的任务可以取消；任务一旦开始运行便无法取消，已发出的供应商调用会继续跑完并将结果照常保存为产物，避免已产生的费用白白浪费。对结果不满意时，可以在版本历史里换回旧版本，或重新生成。取消存在依赖关系的任务时，界面会提示将一并取消的排队中下游任务。

可以手动切分原文，也可以点「辅助切分」，让 Agent 在当前项目会话中分集。如果辅助切分中断，先查看对话记录，核对已有分集和最后一集的原文末尾，再让 Agent 从当前切分位置继续处理剩余原文。

任务面板没有适用于所有任务类型的统一重试按钮。失败后先展开错误信息并修正配置或输入，再回到对应资产、分镜或视频入口重新生成。不要在原因未明时重复点击生成。

有一类失败例外：视频已在供应商侧生成成功、只是没能下载回来时，任务面板会给出「重试下载」。这个动作接续原来那笔供应商任务、只重取产物，**不会重新提交、也不再计费**，因此这类失败应当用它恢复，而不是回到生成入口重做——重做会新建一笔付费任务。

重试开始后，各标签页中已打开的「用量与费用」会在同步到任务状态后移除原失败记录。

如果工作台提示服务暂不可用，等服务恢复后再点「重试下载」。

批量任务部分失败时，不需要把已成功的内容全部重做。资产、分镜和整集视频生成会按缺失项补齐，已成功结果不会因单项失败被删除。服务重启后，可安全恢复且已记录上游任务 ID 的视频任务会自动继续轮询；无法恢复的任务则会标记为失败，由你决定是否重新提交。

为避免重复计费，系统不会无条件把所有运行中任务重新入队。重新生成前先检查已有结果和供应商控制台任务。

## 画面、视频与声音 {#visuals-video-audio}

### 怎样提高角色一致性？ {#character-consistency}

1. 先生成并审核角色资产图，再批量生成分镜和视频。
2. 确认剧本中的目标分镜实际引用了该角色。
3. 修改角色资产图后，重新生成受影响的分镜和视频；旧结果不会自动更新。
4. 先用少量分镜验证所选模型的参考图能力，再扩大批量。

生成分镜时，ArcReel 会把该分镜引用的角色、场景和道具资产图作为参考；分镜图生视频的视频再以分镜图作为首帧，参考生视频则直接使用资产图。生成模型仍无法保证逐帧绝对一致。

### 怎样让相邻分镜更连贯？ {#shot-continuity}

每个镜头独立出图。同批镜头可以并行生成，前一张分镜图不会自动用作参考，也不占用模型的参考图名额。需要延续构图或色调时，可以为当前镜头手动添加补充参考图。

先锁定资产和分镜再生成视频，确保相邻分镜的地点、时间、服装和出场角色描述一致。重要转场可以使用支持尾帧的模型，或在剪映等后期工具中处理。

### 首帧和尾帧怎样使用？ {#first-and-last-frame}

分镜图生视频中的分镜图就是视频首帧。每个分镜还可以选择或上传尾帧，但只有当前视频模型明确支持尾帧时才能生成；不支持时系统会拒绝请求，而不是静默忽略。更换分镜或尾帧后，已有视频不会自动更新，需要重新生成对应视频。

参考生视频没有独立尾帧设置。

### 为什么场景资产图里出现了人物？ {#people-in-scene-images}

场景资产图的提示词会要求画面中不出现人物，但图片模型仍可能不完全遵循约束。此时重新生成场景图，或使用指令式图片编辑移除人物。

场景资产图与剧情分镜图不同：场景资产图应聚焦环境，分镜图则会根据剧情显示人物。

### ArcReel 支持配音吗？ {#voice-over-support}

当前 Web UI 的独立旁白配音（TTS）仅对旁白/解说开放，可逐段试听或生成全集旁白配音，并随剪映草稿导出。旁白配音方式是项目设置：选「TTS 配音」时，默认跟随全局模型、音色和配音语速。要固定本项目的声音，在项目设置的「配音」页选择「项目覆盖」。切换模型会清空配音语速并选择新模型的首个建议音色；没有建议时请填写音色 ID。选择「跟随全局」可恢复继承。选「后期配音」时 ArcReel 不生成旁白配音，由你在剪辑时自行配音。切换配音方式会保留项目覆盖。更改模型、音色或配音语速只影响之后提交的配音任务，已有旁白配音的时效状态保持不变。如果任务完成时配音方式已切换为「后期配音」，生成的音频只保存到版本历史。部分模型不支持配音语速调整，此时配音语速输入框不可用。

视频模型自带人声、角色参考音频和旁白配音（TTS）是三种不同的能力。角色声音默认采用「文字描述音色」：把角色的声音描述写进提示词，由视频模型按描述配音，不同片段之间的音色只能大致相近。如需让视频模型直接复用角色的原声，请在项目设置中将「角色声音绑定方式」改为「参考音频」，并满足以下条件：项目使用参考生视频模式、所选视频模型支持参考音频、每个有台词的角色都已配置参考音频。分镜图生视频模式不支持参考音频。

## 费用、数据与导出 {#cost-data-export}

### 在哪里查看费用和 Token？怎样控制成本？ {#view-and-control-cost}

项目用量汇总包含已结束的生成和 Agent 调用。文本生成失败时，已取得用量并完成计价的部分也会计入。可在「设置 → 用量与费用」中按项目、模型和时间查看汇总与调用明细：按量付费（`metered`）调用按 API 价格估算参考费用，各币种分开统计，缺少价格的调用标为「未定价」，不算作 0；套餐 / 订阅（`subscription`，含 OAuth 订阅与套餐 API 密钥）调用标为「订阅内」，只统计次数与用量，不折算成金额；若在供应商控制台开启了超额后付费（例如方舟 Agent Plan），额度用尽后的超额调用仍由供应商另行出账，见[供应商与模型配置 · 套餐计费说明](./providers.md#capability-matrix)。

提交前按本次操作可执行的目标和模型单价估算费用。价格未知时仍可提交。按量调用若对应不上模型目录中的已知模型、供应商未返回 usage 或模型目录里没有适用的单价，则记为「未定价」，不计入合计；订阅套餐调用永不记为「未定价」。不同币种应分别核对，不要直接相加。最终金额以供应商账单为准。

建议先用少量分镜验证模型、提示词和参考图效果，再扩大批量生成；每个阶段审核通过后再进入下一阶段，避免早期资产问题扩散导致大面积返工。生成超时后先检查供应商控制台是否已有任务，不要连续重试。

不存在适用于所有项目的固定“每分钟价格”。应结合各次操作的费用估算、实际调用明细和供应商账单评估。

### 删错了内容还能找回吗？ {#recover-deleted-content}

能。项目内的删除，无论由你还是 Agent 发起，都会成为项目回收站里的一条删除记录，保留 30 天。在「项目设置 → 文件与备份」里打开「项目回收站」分区，选择记录点「恢复」。恢复只新增，不覆盖现有内容；原名或原编号已被占用时，恢复的对象会换名或换编号，提示里会写明新名。

删除整个项目则进入「设置 → 存储与回收站 → 回收站」的「已删除项目」。各类对象怎样删除和恢复、合并资产后的恢复，以及 Agent 的删除与恢复能力，见[文件视图与项目回收站](./files-and-trash.md)。

### 项目 ZIP 与全站备份有什么区别？ {#project-zip-vs-full-backup}

项目 ZIP 用于导入、迁移单个项目，在「项目设置 → 文件与备份」点「导出备份」生成。导入时在大厅新建项目，选择「从备份导入」。如果项目 ID 已存在，选择「自动重命名导入」即可保留原项目和导入的副本。导出时有两种范围。

- 「仅当前版本」保留当前使用的素材文件和全部剪辑修订，备份体积更小。生成的分镜图只保留当前图片文件，导入后没有版本记录。如果当前选用的是手动上传的分镜图，还会保留这次上传的版本记录。
- 要保留生成素材的版本记录，请选「全部数据」。备份包含全部素材版本和剪辑修订。

两种范围都不含成片、剪映草稿等交付文件。导入后有素材和剪辑即可在剪辑阶段重新导出；要保留原来的交付文件，请在剪辑阶段单独下载另存。

项目 ZIP 不包含全局供应商设置、登录配置、任务与费用记录、Agent 会话或 Agent 记忆。图片的可用供应商素材关联随项目 ZIP 带走，导入后的使用规则见[项目 ZIP 与供应商素材关联](./asset-storage.md#asset-library-in-project-zip)。

选择「仅当前版本」时，如果当前分镜图来自手动上传，ZIP 会保留选中的上传记录和快照。导入后，修改分镜提示词或项目画风不会使这张图过期。如果当前分镜图由 AI 生成，ZIP 只带当前图片文件。

项目回收站不包含在项目 ZIP 中，完整数据根备份会保留其中的删除记录。项目回收站的用法见[文件视图与项目回收站](./files-and-trash.md)。

删除的项目会进入「设置 → 存储与回收站 → 回收站」的「已删除项目」，连同它的项目回收站保留 30 天，可以整体恢复或彻底删除，详见[已删除项目](./files-and-trash.md#deleted-projects)。

导入的项目与现有项目同名时，选择「覆盖现有项目」等同于删除现有项目后再导入：现有项目排队中的任务取消，任务、使用记录与 Agent 会话按已删除项目保留，不带入导入的项目；现有项目连同 Agent 记忆进入「已删除项目」。需要同时保留两个项目时，选择「自动重命名导入」。

需要灾难恢复时，请使用前文的全站备份方式，同时保存项目目录、数据库与所需凭据。

### Windows 本地渲染成片时提示路径过长怎么办？ {#final-cut-path-too-long}

使用桌面版时，先等待运行中的任务结束并取消仍在排队的任务，再退出应用，将整个数据目录复制到较短的路径（例如 `C:\ArcData`）。重新打开后，在「设置 → 存储与回收站 → 本地数据目录」点击「更改目录」，选择新位置，再重新渲染成片。

从源码运行时，停止后端，将整个数据目录移到较短的路径（例如 `C:\ArcData`），再把 `ARCREEL_DATA_DIR` 设为新目录的绝对路径。如果显式配置了指向旧数据目录内 SQLite 文件的 `DATABASE_URL`，同步更新 `DATABASE_URL` 指向迁移后的数据库文件；位于数据目录之外的数据库保持不变。启动后端后重新渲染成片。

### 剪映草稿为什么看不到，或者缺少片段？ {#jianying-draft-issues}

先确认选择了正确的剪辑时间线和剪映版本。解压后，草稿目录下应直接出现与该时间线对应的文件夹。仍然看不到草稿或无法出片时，按[剪映导出故障排查](./jianying-export.md#troubleshooting)处理。

### 有手机 App 吗？支持哪些平台？ {#mobile-app-support}

ArcReel 提供桌面版和自托管 Web 应用，目前没有 iOS 或 Android 原生 App。手机可以尝试通过浏览器访问，但不承诺完整的移动端编辑体验。

| 平台 | 使用方式 |
|---|---|
| macOS（Apple Silicon） | 桌面版或 Docker |
| macOS（Intel） | Docker |
| Windows（x64） | 桌面版，或使用 WSL2 / Docker Desktop 部署 |
| Linux | Docker |

桌面版自带运行时，不需要在 Windows 上另行安装 Python 环境。直接在 Windows 上运行 Python 源码适合开发和调试，正式的服务器部署请使用 Docker。

### 可以商用或二次开发吗？ {#commercial-use}

ArcReel 按 [AGPL-3.0](https://github.com/ArcReel/ArcReel/blob/main/LICENSE) 发布，并附带 [NOTICE](https://github.com/ArcReel/ArcReel/blob/main/NOTICE) 中的署名和修改声明要求。ArcReel 名称与 Logo 不在 AGPL-3.0 授权范围内。

如果希望在不承担 AGPL 开源义务的前提下进行商业使用，请联系 [support@arc-reel.com](mailto:support@arc-reel.com) 了解商业授权。具体项目是否合规应由使用者根据实际分发和部署方式自行评估；本说明不构成法律意见。

## 故障诊断与求助 {#diagnostics-and-support}

### 只显示“服务器内部错误”，怎样找到真正原因？ {#internal-server-error}

前端的通用错误提示无法反映根本原因。请先展开失败任务的错误详情，再查看服务端日志与供应商返回的状态码。Docker 部署可在 Compose 目录执行：

```bash
docker compose logs arcreel
```

也可以在「设置 → 关于 → 诊断包」下载诊断包。诊断包会尝试遮蔽系统摘要中的已知凭据，但不会在下载时对已有日志再次全文脱敏；分享前必须人工检查整个诊断包，并删除 API Key、Token、密码、完整 `.env`、私人接口地址和项目内容。

### 怎样提交一个可以有效排查的问题？ {#how-to-report-issue}

提交 [GitHub Issue](https://github.com/ArcReel/ArcReel/issues) 或寻求社区帮助时，请提供：

- ArcReel 版本
- 操作系统，以及桌面版、Docker、WSL 或源码等运行方式
- 失败的具体步骤和可重复操作
- 实际选择的供应商、模型与任务类型
- 错误发生时间、短错误关键词、上游状态码和任务 ID
- 已人工脱敏的相关日志

不要公开 API Key、Token、密码、完整 `.env` 或未经检查的诊断包。只有截图和“这个怎么处理”通常不足以定位问题。

## 效果与成本最佳实践 {#quality-and-cost-best-practices}

先用少量分镜验证资产、模型和费用，再扩大制作范围。参见[一致性实践](./workflows.md#consistency-practices)与[成本控制](./workflows.md#cost-control-practices)。
