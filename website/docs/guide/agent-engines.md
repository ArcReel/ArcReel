---
id: agent-engines
title: Harness、MCP 与记忆
sidebar_position: 9
---

# Harness、MCP 与记忆 {#agent-engines}

ArcReel 1.0.0 将内嵌 ArcReel Agent 的运行时与创作能力层解耦，支持在多个 Harness 之间自由选型，并为全部 Harness 提供一致的回环 MCP 工具集、统一第三方 MCP 服务注册表、跨 Harness 共享技能与全局和项目记忆。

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

同一项目可以并发运行多个会话。会话空闲时，可以在对话栏切换同一 Harness 下的供应商模型或直连、推理强度和权限档位。切换 Harness 需要新建会话。模型收藏对所有会话生效。

### 会话权限档位 {#session-permissions}

委托决定 Agent 做到哪一步，权限档位决定执行时何时需要审批。例如「只估价，不出图」在完全访问下也应停在估价。要求完成整集时，Agent 可以连续执行已获准的步骤。

| 档位 | 项目工具的审批方式 |
| --- | --- |
| 每次审批 `approval-required` | 只读直接执行。编辑、生成、删除或覆盖需要审批。 |
| 自动接受编辑 `auto-accept-edits` | 只读和编辑直接执行。生成、删除或覆盖需要审批。 |
| 智能放行 `auto`（默认） | 优先由 Harness 判断。缺少原生自动判断时，仅删除或覆盖需要审批。 |
| 完全访问 `full-access` | 各类操作都直接执行，包括付费生成和删除覆盖。 |

对话栏显示生效档位。所选档位不可用时，会话改用支持的更严档位并显示原因。Harness 无法执行每次审批时，会话拒绝启动。子会话不能超过父会话的权限。外部 `/mcp` 由宿主自行授权。

审批卡仅对**项目编辑（`edit`）和 Harness 文件写入（`file_write`）**提供「本会话都允许」，两类分别授权，授权后当前会话内同类操作不再弹窗；收紧权限档位后需要重新授权。付费生成（`generate`，含批量生成）、删除覆盖、命令执行以及第三方 MCP 工具的交互式授权（`mcp_elicitation`）均不提供「本会话都允许」，当前档位未自动放行时每次仍需单独确认。

**Docker 与 `root` 环境下的权限限制及处理**：

官方 Docker 镜像在启动入口修正挂载目录属主后会切换到非 root 用户（`arcreel`，默认 UID 1000，会按 `PUID`/`PGID` 或 `/app/projects` 的非 root 宿主机属主自动调整）运行，Claude Code 可完整使用含「完全访问」在内的全部四档权限。若在自定义环境或旧版镜像中以 `root` 身份运行服务（`euid == 0`），Claude Code 会禁用「完全访问」并保留「每次审批」「自动接受编辑」「智能放行」，选择「完全访问」时自动降级为「智能放行」并在界面提示原因；此外，若所用的 Claude Code CLI 或账号不支持原生「智能放行」，会话初始化时会回退到「自动接受编辑」，此时付费生成每次仍会弹窗审批。详见[容器权限与运行边界](../ops/deployment.md#container-permissions-and-sandbox)。如需恢复完整四档或减少弹窗，可选用以下方式：

- **使用新版官方 Docker 镜像或非 root 用户运行**：避免以 `root` 身份启动服务，即可在 Claude Code 中启用「完全访问」。
- **改用不受 `root` 限制的 Harness**：Codex 与 Pi 在 `root` 环境下仍支持全部四档权限。官方 Docker 镜像已预置独立 Pi（`/opt/pi`）与 Node.js；使用统一供应商的 Anthropic Messages 或 OpenAI Responses 文本模型时，可在「我的 Agent」编辑对应 Agent 将 Harness 切换为 **Pi**，或直接选用由 Pi 承载的 OpenAI Chat Completions / Gemini 文本模型。

点击对话栏的模型名称，左侧会定位到当前 Agent。点击右侧模型即可切换。同名模型下方显示模型 ID。模型和权限之间的菜单用于选择推理强度。未指定档位时优先使用「中」，没有「中」时使用第一个可用档位。模型明确不支持推理时隐藏菜单。本地 ACP 会话优先显示程序报告的档位。

在输入框键入 `@` 或点击 **+ → 引用项目内容**，可搜索分集、已加载的镜头、角色、场景、道具和商品。当前视图排在首位。用上下方向键选择，按回车添加，按 Esc 关闭。可以添加多条引用，点击每条旁的 × 单独移除。切换画布不会添加或替换引用。自动生成会话标题时，Agent 只看消息正文。

从「辅助切分」、生成脚本、重做脚本或拆分镜头开始新会话时，工作台直接用操作名称作为标题。继续已有会话会保留原来的标题。要改名，点击 Agent 面板顶部的会话标题，按回车或点击别处保存，按 Esc 取消。

Agent 申请生成宫格联合图时，审批卡列出可生成的镜头和跳过原因。`submit_generation` 仅提交符合条件的组，费用只按这些组估算。

### 排队、插话与改写消息 {#queued-messages}

审批卡出现时，点击**允许**或**拒绝**处理当前请求。要让 Agent 按你的意见修改，在下方输入框写明要求并发送。这样会拒绝当前请求，并把意见交给 Agent。原来的消息草稿会在审批结束后恢复。需要中止整轮时，点击**停止回复**。权限菜单只列出当前 Harness 支持的选项。

Agent 工作时，你可以继续发消息。服务器保存待发消息，重启后仍可查看、编辑、删除和调序。当前轮结束且没有待回答的提问或待处理的审批时，服务器才会投递队首。投递开始后就不能再修改这条消息。

- 要补充当前轮的要求，在待发消息上点「插话」。Harness 不支持插话时，点「下一条执行」可把消息移到队首。
- 如果服务中断，恢复后先查看队列。会话空闲时可以点「立即发送」。服务器会核对事件和任务回执，仍无法确认的消息显示「结果未知」，不会自动重发。请先检查对话和任务记录，以免重复生成。
- 要改写已发送的消息，先处理剩余待发消息，再选「停止并从此处继续」。ArcReel 优先在这条消息之前创建原生分支。Harness 不支持或无法精确定位时，新会话只接收此前对话的文字摘要和改写内容。原会话保留为只读，已经提交的生成任务仍可查看，不会因此取消或重新提交。

### CLI 探测与路径配置 {#cli-lifecycle}

在「设置 → Agent → Harness」查看 Claude Code、Codex、Pi 和 Antigravity / ACP 的安装状态、版本与路径来源，也可以为任意 Harness 指定显式可执行文件路径。会话进入空闲且无人查看后，支持恢复的引擎会保留进程 2 分钟，其他引擎保留 30 分钟。有人查看时，空闲进程最多保留 12 小时。运行中或等待确认的会话不受空闲回收影响。

1. 打开「我的 Agent」，点击「添加 Agent」，选择「供应商模型」和供应商。每个 Harness 旁会显示兼容的模型数量和接口。若首个模型的默认 Harness 无法使用全部模型，ArcReel 会优先选择兼容模型最多的 Harness，数量相同时优先选择 Pi。选好后可填写显示名。创建后可在编辑页的「限制可用模型」中筛选模型。未设置默认模型时，新会话使用第一个可用模型。
2. 使用「订阅账号」时，在 Claude Code、Codex 或 Antigravity 卡片上点击「连接账号」并完成授权；内置常见模型会自动带出，如需额外 Model ID 可在编辑页的「自定义模型」中追加。使用「本地程序」时，选择预置程序或点击「自定义命令」填写命令和参数，创建后同样可在编辑页的「自定义模型」中追加模型 ID。未指定默认模型时沿用 CLI 默认值。
3. 在「新会话」下打开「默认模型」，选择 Agent，搜索或收藏模型。将指针移到模型上或用键盘聚焦模型，再在右侧选择推理强度，即可一起保存两项设置。不支持推理强度的模型会隐藏这一栏。也可从卡片菜单选择「设为默认」，这会清除原先的模型和推理强度偏好。「权限」适用于所有 Agent 的新会话。已有会话和制作模型不受影响。

在「我的 Agent」中，点击已就绪卡片上的「发送测试消息」会立即发出一条真实请求，可能计费或消耗订阅额度。Agent 通过自己的 Harness 发送测试消息。供应商 Agent 使用第一个可用模型，直连 Agent 沿用 CLI 默认模型。测试按模型能力选择推理强度，保留新会话的默认设置。订阅账号会先检查登录状态，本地 ACP 程序会先完成握手。卡片会逐步显示回复和最终耗时。点击「停止」可中止测试，已发送的请求仍可能计费。

测试会话从空的临时目录启动，ArcReel 会拒绝所有审批请求。自定义本地 ACP 命令仍可能凭运行账号的权限访问其他目录中的文件。临时目录和审批限制不提供操作系统级的文件系统沙箱，请只运行可信的命令。

订阅账号和本地 ACP 程序的 Agent 创建后会固定使用原 Harness，以便恢复已有会话。要改用其他 Harness，请添加新的 Agent。供应商模型的 Agent 可以更换 Harness，已有会话仍使用原配置。

同一供应商可以供多个 Agent 使用。点击「添加 Agent」，选择同一供应商，再分别设置名称和模型范围。对话栏按 Agent 列出可用模型，每个 Agent 的收藏独立保存。新会话中选择的 Agent、模型和推理强度会同步到设置。删除默认 Agent 时，系统按创建顺序选择下一个可用的 Agent。删除 Agent 不会删除聊天记录。

Docker 镜像预装了独立 [Pi 发行包](https://github.com/earendil-works/pi/releases)（`/opt/pi`）和 Node.js。源码部署可用 `npm install -g @earendil-works/pi-coding-agent` 安装 Pi。其他本地 ACP 程序可通过官方 ACP Registry 发现和配置。

在 Linux 或 macOS 上，打开「设置 → Agent → Harness」，可对 Claude Code、Codex、Antigravity 和 Pi 执行检查更新与一键安装；检测到新版本后点击「更新」即可升级。ArcReel 在服务器上运行官方安装程序或校验官方压缩包，验证版本后才切换，安装过程中可以取消。当已有 Agent 使用的 Harness 存在新版本时，设置导航、我的 Agent 页及会话报错卡片会给出轻量提示。Docker 重建时请保留数据卷，其中的 `runtime/cli-bin` 和 `runtime/managed-cli` 分别存放命令入口和安装文件。

ArcReel 依次查找自定义路径、对应环境变量、ArcReel 托管目录、桌面版内置的 Pi 和系统（含登录 Shell）的 `PATH`。更新系统版或内置版时，ArcReel 会另行安装并优先使用托管版本，原文件保持不变。指定自定义路径或设置 `ARCREEL_PI_CLI_PATH` 等环境变量后，请自行更新该文件，或清除路径覆盖后再使用托管版本。

在 Windows x64 或 ARM64 上，打开「设置 → Agent → Harness」，可安装或更新 Pi。ArcReel 使用系统自带的 `curl.exe` 下载官方 ZIP 包，核对 SHA-256 校验和并运行 `pi.exe --version`。安装失败或取消时，原版本仍可用。更新不会中断正在使用旧版 Pi 的会话。服务正常退出时，ArcReel 保留当前版和上一版，清理不再使用的旧版。自定义路径指向的版本会保留。

如需安装 Claude Code、Codex 或 Antigravity，在 PowerShell 中运行卡片给出的官方命令，再刷新状态。ArcReel 会查找这些工具的默认安装目录。自定义 ACP 命令不会额外搜索 Codex、Antigravity 的专用安装目录或托管 Pi 的版本目录。通过 npm 安装的 Codex 请继续用 npm 更新。Antigravity 会在后台自动更新。

Windows 支持原生 `.exe` 和 npm 生成的 Node.js 启动脚本（`.cmd` 或 `.bat`）。使用后者时，请确保 `node.exe` 位于脚本同一目录或服务进程的 `PATH` 中。安装失败时可在 Harness 卡片上查看脱敏后的错误摘要。

#### 一键安装受阻或无法直连官方地址 {#cli-install-network}

如果部署环境无法直连 `claude.ai`、`chatgpt.com`、`antigravity.google` 或 GitHub Releases，按实际需要选择以下方案：

- **仅使用统一供应商模型，无需安装 Claude Code / Codex**：桌面版和官方 Docker 镜像已预装 Pi。在「设置 → Agent → 我的 Agent」添加或编辑供应商模型 Agent 时，将 Harness 设为 **Pi**，即可直接接入 OpenAI Chat Completions、Gemini，以及覆写承载 Anthropic Messages 和 OpenAI Responses 协议的文本模型，无需另行安装 Claude Code CLI。
- **通过代理执行一键安装**：一键安装和更新会自动继承 ArcReel 服务进程的 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY` 与 `NO_PROXY` 环境变量（Docker 部署请在 Compose 服务的 `environment` 中配置并重建容器）。「技能市场」中的「GitHub 访问代理」仅用于经 GitHub API 的版本检查（如 Pi 与 Codex 的 GitHub 检查源），不会转发官方安装脚本或发行包的下载。
- **手动安装并指定路径**：在可访问网络的环境中手动安装对应 CLI（如官方文档命令或 npm），再回到「设置 → Agent → Harness」刷新状态，或填写显式可执行文件路径；也可通过环境变量 `ARCREEL_CLAUDE_CLI_PATH`、`ARCREEL_CODEX_CLI_PATH`、`ARCREEL_ACP_CLI_PATH` 或 `ARCREEL_PI_CLI_PATH` 指定路径。

使用供应商密钥调用 Pi 时，ArcReel 会探测版本以选择密钥引用格式；若包装脚本未输出版本号，则默认采用现代显式环境变量引用格式。

## 2. OAuth 登录与团队合规指引 {#oauth-and-compliance}

ArcReel 的订阅登录严格委托各 Harness 官方未修改 CLI 流程，不逆向也不代持上游私有 OAuth Client Secret。

### 2.1 本机浏览器登录 {#oauth-local}

在「设置 → Agent → 我的 Agent」添加订阅账号。若服务器上的 CLI 已登录，ArcReel 会自动检测。否则，点击「获取授权链接」，再点击「打开官方授权页」或复制链接到浏览器。授权后，浏览器能访问 CLI 的本地回调地址时会自动完成登录。

### 2.2 远端自托管与 Docker 无浏览器登录 {#oauth-remote}

远端或 Docker 环境下，Codex 默认优先使用一次性设备码：打开授权页并输入弹窗展示的设备码即可自动完成登录；若上游账号或组织未启用设备码，会自动回退为粘贴完整回调网址。Claude Code 与 Antigravity 会按授权页方式提示粘贴授权码或完整回调网址。若 Antigravity 首次探测耗时较长，弹窗会先跳过阻塞检测并允许直接发起登录。

为确保容器重建后登录态不丢失，请在 Compose 配置中挂载各 Harness 对应的状态卷（`claude_data`、`codex_data`、`gemini_data`、`pi_data`）；若某条接入配置了默认卷之外的自定义 `state_dir`，也须将该路径一并挂载持久化（Antigravity 多配置隔离会同时隔离 `--gemini-dir`、`--app-data-dir` 与文件令牌存储），详见[持久化目录](../ops/deployment.md#sqlite-volumes)与[备份与恢复](../ops/deployment.md#backup-and-restore)。冷恢复会话时，若检测到当前登录的订阅账号与创建该会话时不同，对话栏会显示非阻断提示，继续发送将使用当前登录账号并更新会话绑定。

### 2.3 团队共享实例合规引导 {#team-compliance}

> **团队共享自托管实例建议使用允许团队使用的商业/按量统一供应商 API 密钥**，不要在多人共享的实例中共用单一个人订阅 OAuth 账号或限个人单席位的 API 订阅套餐（例如火山方舟 Agent Plan 等个人套餐条款同样限制密钥仅限本人单席位使用）。具体席位与共享权限以各模型厂商的服务条款为准；按量统一供应商密钥也便于在「设置 → 用量与费用」中查看按量调用的估算费用。

## 3. 统一 MCP 服务与外部 Agent 接入 {#mcp-registry}

内嵌会话启动时自动挂载内置 `arcreel` 回环 Streamable HTTP MCP 服务（仅监听 `127.0.0.1`，使用可吊销 `Authorization: Bearer` 请求头鉴权），与外部 `/mcp` 共享同一套单源 Agent 工具集及统一的异步批次句柄契约。

两个宿主对同一工具显示相同的风险信息。MCP 注解标明只读和删除覆盖，工具描述还会区分编辑和付费生成。批次按其中最高风险的操作归类。外部宿主自行决定是否放行。

升级后请检查已保存的授权规则。查询视频报价用 `estimate_generation`，提交付费批次用 `submit_generation`。用 `create_timeline` 按脚本新建或复制已有时间线，用 `export_timeline` 导出成片或剪映草稿。改名、恢复修订和删除时间线分别用 `rename_timeline`、`restore_timeline_revision` 和 `delete_timeline`。用 `manage_episode` 新建或调序，删集单独用 `delete_episode`。针对旧名称 `generate_videos` 和 `manage_timeline` 的授权不会匹配这些新工具。

### 3.1 外部 Agent 接入 ArcReel（远程 MCP） {#external-agent-mcp}

日常创作可以直接使用工作台内置的 ArcReel Agent，无需额外安装外部客户端；如果你习惯在 Claude Code、Codex、Cursor 或其他支持 Streamable HTTP 的 MCP 客户端中操作项目，可通过外部接入连接本实例的 `/mcp` 端点。

打开「设置 → Agent → 外部接入」。访问 `/mcp` 需要以 `arc-` 开头的访问令牌。创建后请立即保存完整令牌。令牌列表只显示前缀。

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

## 4. 全局和项目记忆 {#llm-wiki-memory}

在对话里直接说「记住，这部片的转场尽量用硬切」。Agent 会维护长期偏好和稳定的创作约定，默认只记在当前项目。要跨项目沿用，请明确告诉 Agent。到「项目设置 → 项目记忆」查看本片约定，到「设置 → Agent → 记忆」查看全局偏好。

两个开关默认开启。关闭任一开关后，已保存的记忆保留，该项目的会话不再加载启动摘要，也不提供记忆工具。全局开关影响所有项目。已发送的内容仍在原对话里，需要清空上下文时请新建对话。

两处都可以搜索正文或原因、按类型筛选、查看来源和更新时间。需要时可手动补充或编辑，点「撤销修改」可退回上一版。归档后可以立即撤销，也可以在「已归档」中恢复。旧 Markdown 文件只读，首次导入后请在记忆列表中维护条目。

开启后，Agent 会先用 `memory_search` 核对已有记忆，用 `memory_save` 新增或按 ID 修改，用 `memory_forget` 按 ID 归档重复或过时的条目。子会话只能搜索。启动摘要正文最多 1800 个字符，只收录完整条目，其余仍可搜索。外部 `/mcp` 即使访问全局记忆也要指定项目。工具发现时检查全局开关，调用时还会检查目标项目。

## 5. 创作技能 {#creative-skills}

项目 Agent 可以直接查询进度和修改项目设置。工作台内置 `generate-script`（脚本创作）、`generate-assets`（资产设定图）、`generate-storyboard`（分镜与视频）、`edit-video`（剪辑与出片）和 `adapt-custom-endpoint`（适配自定义调用端点）。外部宿主安装的 `setup-arcreel-skills` 只负责接入。

### 选择使用范围 {#skill-scope}

在「设置 → Agent → 技能」管理全局技能。在「项目设置 → 技能」新建只供本项目使用的技能，或单独停用某个版本。同名技能优先使用已启用的项目版本，其次是全局和内置版本。全局关闭的版本不能在项目中开启。

点「新建技能」，在 `SKILL.md` 顶部填写 `name` 和 `description`，在下方写操作说明。用描述说明何时应调用该技能。可以在编辑器上方选择技能图标，也可以在文件头填写 `icon: camera`。清除图标后，工作台会按技能名自动分配。保存后，在对话中输入 `/` 查看可手动调用的技能。

在已有对话的消息开头输入 `/`，且未附加图片或 `@` 引用时，菜单顶部会列出当前引擎的「会话指令」。选择「压缩上下文」并按回车发送 `/compact`，让引擎总结对话历史，腾出上下文空间。Claude Code 和 Pi 可在指令后补充要保留的内容。Codex 只接受单独的 `/compact`。ACP 仅在引擎提供该指令时显示。当前轮次还在运行时，指令会排队，不能插话。

压缩完成后，对话中会显示「上下文已压缩」。如果引擎返回了摘要，点击这行文字可展开查看。

如果技能也叫 `compact`，选择该技能会插入 `/skill:compact`。对话记录会保留这条原始指令。手动发送不带图片的压缩指令时，草稿中的 `@` 引用会保留到下一条消息。在 Codex 中，`/compact 保留分镜表` 会作为普通消息发送，带上草稿引用，也可以插话。

在 Pi 中停止压缩后，可以继续当前对话。如果 Pi 没有响应停止请求，ArcReel 会结束该进程，并在下一条消息到来时恢复原会话。

### 安装和更新 {#skill-installation}

在「导入技能」中搜索 skills.sh 或输入 GitHub 仓库名（如 `owner/repo@v1`）、子目录地址。也可以选择或拖入 `.zip`、`.skill` 文件。点击文件路径查看说明、参考资料和脚本。二进制或过大的文件只显示大小和 SHA-256。含 `scripts/` 的包可能运行代码，只安装信任的内容。GitHub 技能还可检查更新。

打开任意技能，选择「复制为新技能」，填写新的英文标识和可选展示名称。副本会保留辅助文件和来源信息，保存到当前项目或全局技能列表。打开项目技能并点击「复制到全局」，即可跨项目使用。遇到同名技能时，确认后才会备份并覆盖。

非内置技能可「导出 ZIP」。如果检测到疑似明文凭证，先移除提示文件中的凭证再导出。自动检查可能漏检，分享前请自行核对所有文件。也可以[从市场安装](./market.md#browse-entries)或[分享自建技能](./market.md#share-to-official-market)。

如果只想让一部剧采用特定的改编方法，可将它安装为独立命名的项目技能。在对话中输入 `/` 查看技能名称和来源，指明要配合使用的技能与目标，例如「用悬疑改编技能重写开场，只改脚本」。同名项目版本会取代原版本，停用后再核对当前生效的版本。

也可以在项目根目录用 `npx skills` 安装、更新或移除项目技能。打开技能列表或导出备份时，ArcReel 会同步根目录 `skills-lock.json` 和 `.agents/skills/` 中的变更。根目录的锁文件只列出已启用的项目技能，导入备份时会自动重建。

项目备份包含项目技能、来源锁和项目开关。全局技能、运行副本和手放在 `.agents/skills/` 的未托管技能不随备份迁移。同步会保留本地改写的运行副本。确认重置时，旧文件进入项目回收站。
