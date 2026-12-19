---
id: agent-engines
title: Harness、MCP 与记忆
sidebar_position: 9
---

# Harness、MCP 与记忆 {#agent-engines}

ArcReel 1.0.0 将内嵌 ArcReel Agent 的运行时与创作能力层解耦，支持在多个 Harness 之间自由选型，并为全部 Harness 提供一致的回环 MCP 工具集、统一第三方 MCP 服务注册表、跨 Harness 共享技能与双作用域 LLM Wiki 记忆。

## 1. Harness 与四协议路由 {#engines-and-routing}

ArcReel 内置四类驱动，覆盖五类主流智能体生态：

| Harness | 驱动类型 | 支持来源 | 原生分叉 |
| --- | --- | --- | --- |
| Claude Code | `claude_code` | 官方订阅 OAuth 直连、统一供应商（Anthropic Messages 协议文本模型） | 支持 |
| Codex | `codex` | 官方订阅 OAuth 直连、统一供应商（OpenAI Responses 协议文本模型） | 摘要分支 |
| Pi | `pi` | 统一供应商（默认承载 OpenAI Chat Completions / Gemini；亦可覆写承载 Anthropic Messages / OpenAI Responses 文本模型） | 摘要分支 |
| Antigravity | 共享 `acp` | 官方订阅 OAuth 直连（复用共享 ACP 驱动） | 摘要分支 |
| 自定义本地 ACP | 共享 `acp` | 本地字面量命令或受支持的 ACP 注册条目 | 摘要分支 |

ArcReel Agent 支持两类来源：

- **统一供应商的 API 模型**。在「设置 → 供应商与模型」配置密钥并启用文本模型，再到「我的 Agent」选择供应商和 Harness。模型支持的接口协议决定了可选的 Harness。
  - **Anthropic Messages** → 默认 Claude Code（可覆写为 Pi）
  - **OpenAI Responses** → 默认 Codex（可覆写为 Pi）
  - **OpenAI Chat Completions / Gemini** → Pi
- **智能体直连**：在「设置 → Agent」添加官方订阅 OAuth 登录或自定义本地 ACP 命令；对话栏会主动显示直连对应的 Harness 类型。

> 统一供应商 API 密钥仅通过受控会话子进程环境或会话级临时配置注入，不会写入全局进程环境，也不会修改宿主机既有的 CLI 配置文件。

同一项目下可并发运行绑定不同供应商凭证或智能体直连的多个会话。会话内空闲时可在对话栏切换同 Harness 下的供应商模型、直连、推理强度与四级权限模式（`approval-required` < `auto-accept-edits` < `auto` < `full-access`，默认 `auto`）；若需改用另一底层 Harness，请新建会话。模型选择器中的收藏对所有会话生效。所选权限模式不受当前 Harness 支持时，会话降级到 Harness 支持的最接近且更安全的档位，对话栏显示实际档位与原因；不存在可用的更安全档位，或 Harness 无法强制执行 `approval-required` 时，会话拒绝启动，不会自动升级或降级。各档位放行规则与 `root` 环境限制见[权限档位与降级说明](#permission-modes)。

Agent 申请生成宫格联合图时，审批卡列出可生成的镜头和跳过原因。`submit_generation` 仅提交符合条件的组，费用只按这些组估算。

### 权限档位与降级说明 {#permission-modes}

内嵌会话按工具声明的风险类别（只读、编辑、付费生成、删除覆盖）执行审批。包含多项操作的批次按其中最高风险审批一次；拒绝批次不会写入数据，也不会发送上游请求。

| 权限模式 | 界面名称 | 自动放行（ArcReel 工具） | 仍需弹窗审批 |
| --- | --- | --- | --- |
| `approval-required` | 每次审批 | 仅只读操作 | 编辑、付费生成、删除覆盖 |
| `auto-accept-edits` | 自动接受编辑 | 只读与编辑 | 付费生成（含批量生成）、删除覆盖 |
| `auto`（默认） | 智能放行 | 优先委托 Harness 原生判断；无原生判断时放行只读、编辑与付费生成 | 原生判断标记需确认的调用；无原生判断时仅删除覆盖 |
| `full-access` | 完全访问 | 全部操作 | 无 |

审批卡仅对**项目编辑（`edit`）和 Harness 文件写入（`file_write`）**提供「本会话都允许」，两类分别授权，授权后当前会话内同类操作不再弹窗；收紧权限档位后需要重新授权。付费生成（`generate`，含批量生成）、删除覆盖、命令执行以及第三方 MCP 工具的交互式授权（`mcp_elicitation`）均不提供「本会话都允许」，当前档位未自动放行时每次仍需单独确认。

**Docker 与 `root` 环境下的权限限制及处理**：

官方 Docker 镜像在启动入口修正挂载目录属主后会切换到非 root 用户（`arcreel`，UID 1000）运行，Claude Code 可完整使用含「完全访问」在内的全部四档权限。若在自定义环境或旧版镜像中以 `root` 身份运行服务（`euid == 0`），Claude Code 会禁用「完全访问」并保留「每次审批」「自动接受编辑」「智能放行」，选择「完全访问」时自动降级为「智能放行」并在界面提示原因；此外，若所用的 Claude Code CLI 或账号不支持原生「智能放行」，会话初始化时会回退到「自动接受编辑」，此时付费生成每次仍会弹窗审批。详见[容器权限与运行边界](../ops/deployment.md#container-permissions-and-sandbox)。如需恢复完整四档或减少弹窗，可选用以下方式：

- **使用新版官方 Docker 镜像或非 root 用户运行**：避免以 `root` 身份启动服务，即可在 Claude Code 中启用「完全访问」。
- **改用不受 `root` 限制的 Harness**：Codex 与 Pi 在 `root` 环境下仍支持全部四档权限。官方 Docker 镜像已预置独立 Pi（`/opt/pi`）与 Node.js；使用统一供应商的 Anthropic Messages 或 OpenAI Responses 文本模型时，可在「我的 Agent」编辑对应 Agent 将 Harness 切换为 **Pi**，或直接选用由 Pi 承载的 OpenAI Chat Completions / Gemini 文本模型。

### 排队、插话与改写消息 {#queued-messages}

审批卡出现时，点击**允许**或**拒绝**处理当前请求。要让 Agent 按你的意见修改，在下方输入框写明要求并发送。这样会拒绝当前请求，并把意见交给 Agent。原来的消息草稿会在审批结束后恢复。需要中止整轮时，点击**停止回复**。权限菜单只列出当前 Harness 支持的选项。

Agent 工作时，你可以继续发消息。服务器保存待发消息，重启后仍可查看、编辑、删除和调序。当前轮结束且没有待回答的提问或待处理的审批时，服务器才会投递队首。投递开始后就不能再修改这条消息。

- 要补充当前轮的要求，在待发消息上点「插话」。Harness 不支持插话时，点「下一条执行」可把消息移到队首。
- 如果服务中断，恢复后先查看队列。会话空闲时可以点「立即发送」。服务器会核对事件和任务回执，仍无法确认的消息显示「结果未知」，不会自动重发。请先检查对话和任务记录，以免重复生成。
- 要改写已发送的消息，先处理剩余待发消息，再选「停止并从此处继续」。ArcReel 优先在这条消息之前创建原生分支。Harness 不支持或无法精确定位时，新会话只接收此前对话的文字摘要和改写内容。原会话保留为只读，已经提交的生成任务仍可查看，不会因此取消或重新提交。

### CLI 探测与路径配置 {#cli-lifecycle}

在「设置 → Agent → Harness」查看 Claude Code、Codex、Pi 和 Antigravity / ACP 的安装状态、版本与路径来源，也可以为任意 Harness 指定显式可执行文件路径。在下方的「运行设置」调整并发会话数和空闲会话清理延迟。

1. 打开「我的 Agent」，选择「添加 Agent」。选择「供应商模型」后，填写名称并选择供应商和 Harness。可以使用全部兼容模型，也可以点选一组模型。未指定默认模型时，新会话使用第一个可用模型。
2. 使用「订阅账号（OAuth）」时，在 Claude Code、Codex 或 Antigravity 卡片上点击「连接账号」并登录。使用「本地 ACP 程序」时，选择预置程序，或点击「自定义命令」填写命令和参数。两种方式都可添加多个模型 ID，订阅账号还可选择探测到的模型。未指定默认模型时沿用 CLI 默认值。
3. 在卡片中点击「设为默认」。要调整该 Agent 的推理强度，点击「编辑」。顶部的「新会话默认权限」适用于所有 Agent 的新会话。已有会话和制作模型不受影响。

在「我的 Agent」中，点击已就绪卡片上的「发送测试消息」会立即发出一条真实请求，可能计费或消耗订阅额度。Agent 通过自己的 Harness 发送测试消息。如果实际使用的模型不支持 Agent 保存的推理强度，本次测试会改用 Harness 默认值，不改动已保存的设置。订阅账号会先检查登录状态，本地 ACP 程序会先完成握手。卡片会逐步显示回复和最终耗时。点击「停止」可中止测试，已发送的请求仍可能计费。

测试会话从空的临时目录启动，ArcReel 会拒绝所有审批请求。自定义本地 ACP 命令仍可能凭运行账号的权限访问其他目录中的文件。临时目录和审批限制不提供操作系统级的文件系统沙箱，请只运行可信的命令。

订阅账号和本地 ACP 程序的 Agent 创建后会固定使用原 Harness，以便恢复已有会话。要改用其他 Harness，请添加新的 Agent。供应商模型的 Agent 可以更换 Harness，已有会话仍使用原配置。

同一供应商可以供多个 Agent 使用。点击卡片上的「复制 Agent」，再编辑副本的名称、模型范围或推理强度。对话栏按 Agent 列出可用模型，每个 Agent 的收藏独立保存。新会话中选择的 Agent、模型和推理强度会同步到设置。删除默认 Agent 时，系统按创建顺序选择下一个可用的 Agent。删除 Agent 不会删除聊天记录。

Docker 运行镜像预置独立 [Pi 发行包](https://github.com/earendil-works/pi/releases)（`/opt/pi`）和 Node.js，仅配置统一供应商 API 密钥即可开箱即用；Claude Code、Codex、Antigravity 与其他本地 ACP 程序直接复用当前运行环境（源码部署为宿主机，Docker 部署为容器内安装或挂载的可执行文件）的 `PATH` 或显式配置路径（本地 ACP 预设支持从官方 ACP Registry 动态发现并本地缓存）。若源码部署需要自行安装 Pi，可使用 `npm install -g @earendil-works/pi-coding-agent`。

ArcReel 依次查找显式配置的路径、对应环境变量和登录 Shell 的 `PATH`。使用供应商密钥调用 Pi 时，ArcReel 会探测版本以选择密钥引用格式；若包装脚本未输出版本号，则默认采用现代显式环境变量引用格式。

## 2. OAuth 登录与团队合规指引 {#oauth-and-compliance}

ArcReel 的订阅登录严格委托各 Harness 官方未修改 CLI 流程，不逆向也不代持上游私有 OAuth Client Secret。

### 2.1 本机浏览器登录 {#oauth-local}

在有桌面浏览器的本机环境中，进入「设置 → Agent」添加订阅登录连接，点击登录即可唤起官方浏览器授权流程；若宿主机已在终端完成登录，ArcReel 可直接探测并复用已有登录态。

### 2.2 远端自托管与 Docker 无浏览器登录 {#oauth-remote}

在无桌面环境的 Linux 服务器或 Docker 容器中，点击登录后 ArcReel 会直接在网页端提供设备码或「打开授权页 → 粘贴回调 URL」流程，无需 SSH 到宿主机执行命令。

为确保容器重建后登录态不丢失，请在 Compose 配置中挂载各 Harness 对应的状态卷（`claude_data`、`codex_data`、`gemini_data`、`pi_data`）；若某条接入配置了默认卷之外的自定义 `state_dir`，也须将该路径一并挂载持久化（Antigravity 多配置隔离会同时隔离 `--gemini-dir`、`--app-data-dir` 与文件令牌存储），详见[持久化目录](../ops/deployment.md#sqlite-volumes)与[备份与恢复](../ops/deployment.md#backup-and-restore)。冷恢复会话时，若检测到当前登录的订阅账号与创建该会话时不同，对话栏会显示非阻断提示，继续发送将使用当前登录账号并更新会话绑定。

### 2.3 团队共享实例合规引导 {#team-compliance}

> **团队共享自托管实例建议使用允许团队使用的商业/按量统一供应商 API 密钥**，不要在多人共享的实例中共用单一个人订阅 OAuth 账号或限个人单席位的 API 订阅套餐（例如火山方舟 Agent Plan 等个人套餐条款同样限制密钥仅限本人单席位使用）。具体席位与共享权限以各模型厂商的服务条款为准；按量统一供应商密钥也便于在「设置 → 用量与费用」中查看按量调用的估算费用。

## 3. 统一 MCP 服务与外部 Agent 接入 {#mcp-registry}

内嵌会话启动时自动挂载内置 `arcreel` 回环 Streamable HTTP MCP 服务（仅监听 `127.0.0.1`，使用可吊销 `Authorization: Bearer` 请求头鉴权），与外部 `/mcp` 共享同一套单源 Agent 工具集及统一的异步批次句柄契约。

两个宿主对同一工具显示相同的风险信息。MCP 注解标明只读和删除覆盖，工具描述还会区分编辑和付费生成。批次按其中最高风险的操作归类。外部宿主自行决定是否放行。

升级后请检查已保存的授权规则。查询视频报价用 `estimate_generation`，提交付费批次用 `submit_generation`。按脚本新建、复制、改名、恢复修订和删除时间线分别用 `create_timeline`、`copy_timeline`、`rename_timeline`、`restore_timeline_revision` 和 `delete_timeline`。针对旧名称 `generate_videos` 和 `manage_timeline` 的授权不会匹配这些新工具。

### 3.1 外部 Agent 接入 ArcReel（远程 MCP） {#external-agent-mcp}

要连接外部 Agent，请打开「设置 → Agent → 外部接入」。访问 `/mcp` 需要以 `arc-` 开头的访问令牌。创建后请立即保存完整令牌。令牌列表只显示前缀。

- 选择「自动配置」后，准备好令牌，将提示词复制给外部 Agent。它会安装 `ArcReel/skills`、配置 `/mcp`、提示你提供令牌，并调用 `list_projects` 验证连接。
- 选择「手动配置」后，先确认令牌有效，或点击「创建访问令牌」。页面会显示当前实例的 `/mcp` 端点。选择客户端，复制命令或配置。在本页刚创建的令牌会自动填入，请勿分享含令牌的内容或将它提交到代码仓库。点击「隐藏令牌」、吊销该令牌、离开或刷新页面都会清除临时填入的令牌。看到 `<YOUR_ARC_TOKEN>` 时，请手动替换为完整令牌。
  - **Claude Code** 在终端运行复制的命令。
  - **Codex** 将配置写入 `~/.codex/config.toml`。如果配置中使用了 `bearer_token_env_var`，启动前在同一终端运行 `export ARCREEL_API_KEY=<YOUR_ARC_TOKEN>`。
  - **Cursor** 将配置写入 `.cursor/mcp.json`。
  - **通用 JSON** 适用于支持 Streamable HTTP 的其他 MCP 客户端。

远程访问与反向代理要求（HTTPS、SSE 长连接、`CORS_ORIGINS` 白名单以及即使 `AUTH_ENABLED=false` 也必须携带 `arc-` 令牌）见[环境变量](../ops/deployment.md#environment-variables)。

### 3.2 为内嵌 Agent 登记第三方 MCP 服务 {#third-party-mcp}

打开「设置 → Agent → MCP 服务」时，默认选中「整个实例（所有项目）」，在此范围内的修改会影响所有项目。只想修改某个项目时，先在「服务生效范围」中选中该项目，核对项目名后再添加服务或覆盖继承的开关。会话级覆盖仍只作用于对应会话。

- **三级覆盖**：支持「实例级 → 项目级 → 会话级」覆盖，支持 `stdio` 与 `http` 传输类型。
- **密钥安全存储**：敏感环境变量、请求头与客户端密钥统一存入服务端加密密钥库（`SecretStore`）或通过 `${ENV_VAR}` 展开，配置文件不存明文。
- **本机 CLI 只读发现与导入**：支持只读扫描本机 Claude Code、Codex、Antigravity 已有 MCP 配置并一键导入，绝不回写外部 CLI 配置文件；导入时会按常见敏感键名/请求头名与凭据前缀规则自动剥离硬编码密钥，但未命中内置规则的自定义密钥头（如非标准鉴权头）仍可能保留在普通字段中，导入后请核对环境变量与请求头，将敏感值移入加密密钥字段。
- **隔离边界**：进程环境变量过滤确保第三方 MCP 子进程不会通过环境变量收到 `ARCREEL_API_TOKEN` 或媒体供应商密钥；但已启用的第三方 MCP 自身凭据对所属会话的 CLI/MCP 运行环境可见，且 `stdio` 子进程与 ArcReel 服务以同一操作系统用户运行，可读取该用户有权限访问的文件（含磁盘凭据文件），详细边界见[容器权限与运行边界](../ops/deployment.md#container-permissions-and-sandbox)与[威胁模型](https://github.com/ArcReel/ArcReel/blob/main/docs/security/threat-model.md)。子会话继承父会话的权限上限，无法再次委派。

## 4. 双作用域 LLM Wiki 记忆 {#llm-wiki-memory}

ArcReel 内置项目记忆（`<项目目录>/.arcreel/memory/`）与用户记忆（`<数据根>/users/<user_id>/memory/`）两套作用域，采用纯 Markdown 真相源的 LLM Wiki 模型，对全部 Harness 与外部 `/mcp` 开放，无需额外配置 LLM 或 Embedding API 密钥，也无需部署外部向量数据库进程：

- **目录结构**：每套作用域包含目录索引 `index.md`（兼容既有 `MEMORY.md` 的 L0 一句话摘要目录）、追加式更新与健康检查日志 `log.md`，以及带轻量 frontmatter 与 `[[wiki-links]]` 互链的主题页面。
- **10 个双作用域 MCP 工具**：内置 `list/search/read/write/delete` 两组共 10 个工具，分别覆盖项目记忆与用户记忆；由当前已认证智能体按共享 `AGENTS.md` 中的 Ingest / Query / Lint 规程自主维护。
- **跨数据库即时检索**：检索索引落在可移植表 `agent_memory_search_docs`，在 SQLite 与 PostgreSQL 上表现一致。在 Web 界面记忆面板编辑、通过工具写入、手动修改磁盘文件或从回收站恢复后自动增量刷新，随时可从 Markdown 完整重建。
- **项目回收站语义**：删除项目记忆条目会移入项目回收站并可在 30 天内恢复；项目记忆不随项目 ZIP 归档导出。
