---
id: agent-engines
title: Harness、MCP 与记忆
description: 配置内嵌 Agent 的 Harness、权限档位、会话操作、创作技能、MCP 接入与项目记忆。
sidebar_position: 7
---

# Harness、MCP 与记忆 {#agent-engines}

内嵌 ArcReel Agent 通过不同 Harness 执行对话与工具调用，并共用同一套项目工具集、第三方 MCP 服务、创作技能与项目记忆。本页说明如何配置 Agent、控制权限、操作会话以及连接外部 MCP 客户端。

## Harness 与接入方式 {#harness-and-connections}

ArcReel 支持三种接入方式，包括「供应商模型」（复用「设置 → 供应商与模型」的 API 密钥与文本模型）、「订阅账号」（委托各 Harness 官方 CLI 登录）与「本地程序」（预置或自定义 ACP 命令）。

| Harness | 支持的接入方式 | 供应商模型线协议 | 原生分支 |
| --- | --- | --- | --- |
| Claude Code | 「订阅账号」、「供应商模型」 | Anthropic Messages（可改选 Pi） | 支持 |
| Codex | 「订阅账号」、「供应商模型」 | OpenAI Responses（可改选 Pi） | 摘要分支 |
| Pi | 「供应商模型」 | OpenAI Chat Completions、Gemini（亦可承载 Anthropic / Responses） | 摘要分支 |
| Antigravity | 「订阅账号」 | 不适用 | 摘要分支 |
| 本地程序（ACP） | 「本地程序」 | 不适用 | 摘要分支 |

供应商密钥仅在会话子进程环境中临时注入，不写入全局进程环境，也不会修改宿主机既有的 CLI 配置。

### 添加与测试 Agent {#add-and-test-agent}

打开「设置 → Agent → 我的 Agent」配置并管理 Agent。

1. 点击「添加 Agent」，按需选择「供应商模型」「订阅账号」或「本地程序」。
   - 选择「供应商模型」时，先选供应商和兼容的 Harness，创建后可在编辑页限制可用模型。同一供应商可创建多个 Agent，各自维护模型范围与收藏。
   - 选择「订阅账号」时，点击「连接账号」完成官方授权，可在编辑页的「自定义模型」追加额外模型 ID。
   - 选择「本地程序」时，选择预置程序或点「自定义命令」填写命令与参数，同样可在「自定义模型」追加模型 ID。
2. 在「新会话」中选定默认 Agent、模型、推理强度和默认权限档位。新会话中切换这些选项会同步更新默认值。删除默认 Agent 时系统按创建顺序切换下一个可用 Agent，聊天记录保留。
3. 在已就绪卡片点「发送测试消息」发出真实探活请求（可能计费或消耗订阅额度）。测试在空临时目录运行并自动拒绝所有审批，但不构成操作系统级沙箱，本地程序请只运行可信命令。

订阅账号与本地程序创建的 Agent 会固定原 Harness 以便恢复会话，更换 Harness 需添加新 Agent。使用供应商模型的 Agent 可直接切换 Harness，既有会话继续沿用原配置。

### CLI 安装与更新 {#cli-setup}

打开「设置 → Agent → Harness」查看各 Harness 的安装状态、版本、路径来源，或手动指定可执行文件路径。ArcReel 按自定义路径、环境变量、托管目录、桌面版内置 Pi 与系统 `PATH` 的顺序探测程序。

- **Linux 与 macOS**。在「Harness」页可直接检查更新并一键安装或升级 Claude Code、Codex、Antigravity 与 Pi，升级期间可取消，验证版本后才切换。
- **Windows**。在「Harness」页支持自动安装与更新托管版 Pi（核对校验和且不中断旧版运行中会话）。安装 Claude Code、Codex 或 Antigravity 时，按卡片提示在 PowerShell 运行官方命令后刷新状态。
- **Docker 与桌面版**。桌面版与官方 Docker 镜像均预装独立 Pi（官方 Docker 镜像同时预装 Node.js）；宿主机部署、环境变量与数据卷持久化见[部署与运维](../ops/deployment.md)。

#### 受限网络与代理安装 {#cli-install-network}

如果部署环境无法直连 `claude.ai`、`chatgpt.com`、`antigravity.google` 或 GitHub Releases，按实际场景选择以下方案：

- **仅使用统一供应商模型，无需安装 Claude Code / Codex**。桌面版与官方 Docker 镜像均已预装 Pi。在「设置 → Agent → 我的 Agent」添加或编辑供应商模型 Agent 时，将 Harness 设为 **Pi**，即可直接承载 OpenAI Chat Completions、Gemini，以及覆写承载 Anthropic Messages 和 OpenAI Responses 协议的文本模型，无需另行安装 Claude Code CLI。
- **一键安装与版本检查的代理与镜像规则**。CLI 安装和版本检查按以下优先级解析代理地址：
  1. 显式环境变量 `ARCREEL_CLI_PROXY`（支持 `http://`、`https://`、`socks5://` / `socks5h://` 等地址）。桌面版不会转发 `HTTP_PROXY`、`HTTPS_PROXY` 和 `ALL_PROXY`，如需在桌面版固定指定代理，请设置 `ARCREEL_CLI_PROXY`，或在桌面版数据目录的 `desktop.env` 中写入 `ARCREEL_CLI_PROXY=...` 后重启应用。
  2. 服务进程的 `HTTPS_PROXY`、`ALL_PROXY` 或 `HTTP_PROXY`（适用于 Docker 与源码部署；Docker 请在 Compose 的 `environment` 中配置并重建容器；访问 HTTPS 官方地址须配置 `HTTPS_PROXY` 或 `ALL_PROXY`，仅设置 `HTTP_PROXY` 不会代理 HTTPS 请求）。
  3. 操作系统代理。未设置上述代理地址变量时，macOS 与 Windows 会自动探测系统代理；通过系统代理下载或安装失败时自动回退直连。
  - `NO_PROXY` 作为绕过规则与上述代理协同生效（默认始终排除 `127.0.0.1`、`localhost`、`::1`），单独设置 `NO_PROXY` 不会阻止系统代理探测。
  - [市场中的 GitHub 访问代理](./market.md#github-proxy-prefix)会用于经 GitHub API 的版本检查（Pi 主源与 Codex 的 GitHub 备用源）以及托管 **Pi** 发行包下载（代理下载失败会回退直连 GitHub；`SHA256SUMS` 校验文件始终直连 `github.com` 获取并遵循上述代理设置），不会转发 `claude.ai`、`chatgpt.com` 或 `antigravity.google` 的官方安装脚本。
- **手动安装并指定路径**。在可访问网络的环境中手动安装对应 CLI 后，回到「设置 → Agent → Harness」刷新状态，或直接填写显式可执行文件路径。Docker 与源码部署也支持通过 `ARCREEL_CLAUDE_CLI_PATH`、`ARCREEL_CODEX_CLI_PATH`、`ARCREEL_ACP_CLI_PATH`、`ARCREEL_PI_CLI_PATH` 指定路径；桌面版仅转发 `ARCREEL_PI_CLI_PATH`，其余 CLI 请在「Harness」页手动填写路径。

### 订阅登录与团队合规 {#oauth-and-compliance}

订阅登录全程委托各 Harness 官方未修改 CLI，ArcReel 不代持上游 OAuth 密钥。

- **本机登录**。若本机 CLI 已登录，ArcReel 自动识别；否则点击「获取授权链接」在浏览器完成官方授权并自动回调。
- **远端与 Docker 无浏览器登录**。Codex 优先展示一次性设备码，不支持时回退为粘贴完整回调网址；Claude Code 与 Antigravity 按提示粘贴授权码或回调网址。容器重建后如需保留登录态，按[部署与运维](../ops/deployment.md)挂载各 Harness 状态卷。冷恢复时若当前登录账号与原会话不同，对话栏会提示，继续发送将切换为当前账号。
- **团队共享合规**。多人共享的自托管实例应使用允许团队使用的商业按量供应商密钥，不要共用个人订阅账号或限个人单席位的套餐计划。

## 权限档位 {#permissions}

委托范围决定 Agent 做到哪一步，权限档位决定执行工具时何时弹窗审批。在「设置 → Agent → 我的 Agent」设置新会话默认档位，也可在对话栏按会话调整。

| 权限档位 | 项目工具的审批行为 |
| --- | --- |
| 「每次审批」 | 只读直接执行，编辑、生成、删除或覆盖均需审批 |
| 「自动接受编辑」 | 只读和编辑直接执行，生成、删除或覆盖需审批 |
| 「智能放行」（默认） | 优先由 Harness 自动判断，无原生自动判断时仅删除或覆盖需审批 |
| 「完全访问」 | 所有操作直接执行，包括付费生成与删除覆盖 |

- **生效档位与子会话**。所选档位不受当前 Harness 支持时自动降级到更严档位并提示原因；若没有可用的更严档位，会话会直接拒绝启动并报错，不会放宽权限。子会话继承父会话权限上限，且不能再次委派。
- **「本会话都允许」范围**。审批卡仅对项目编辑和文件写入提供「本会话都允许」，收紧权限档位后需重新授权。付费生成、删除覆盖、命令执行和第三方 MCP 交互式授权均不提供该选项，在当前档位未自动放行时每次仍需单独确认。
- **容器与权限限制**。官方 Docker 镜像默认以非 root 用户运行，Claude Code 可使用全部四档权限。若自定义环境限制了 Claude Code 的「完全访问」，可按[部署与运维](../ops/deployment.md)切换非 root 运行，或在「我的 Agent」中改用 Codex 或 Pi。

## 会话操作 {#session-operations}

同一项目可并行运行多个会话，对话栏集中管理当前会话的运行状态与上下文。

- **切换模型与推理强度**。会话空闲时点击对话栏模型名可切换同一 Harness 下的可用模型、推理强度和权限档位，更换 Harness 需新建会话。模型不支持推理强度时自动隐藏该菜单。
- **引用项目内容**。在输入框键入 `@` 或点击添加引用，可搜索并附带分集、镜头、资产或商品作为上下文，切换画布不会改写已选引用。
- **重命名会话**。从辅助切分、生成脚本或拆分镜头启动的会话自动以操作名命名。点击 Agent 面板顶部的会话标题即可行内编辑，按回车或点击别处保存，按 Esc 取消。
- **审批反馈与排队插话**。出现审批卡时点「允许」或「拒绝」，在输入框直接发文字会拒绝当前请求并将修改意见交给 Agent。Agent 运行期间发送的消息进入队列（重启后保留），可点「插话」并入当前轮，或点「下一条执行」移至队首。服务中断恢复后，无法确认是否已投递的消息标为「结果未知」，核对记录后再决定是否点「立即发送」。
- **分支与改写**。处理完待发队列后，对已发送消息选「停止并从此处继续」可从该处开分支会话（Claude Code 为原生分支，其余 Harness 携带摘要），原会话保留只读，已提交生成任务不受影响。
- **压缩上下文**。在已有会话消息开头输入 `/`（不附带图片或 `@` 引用）选择「压缩上下文」发送 `/compact`，让 Harness 总结历史以腾出上下文。Claude Code 和 Pi 可在指令后附带保留要求，Codex 只接受单独的 `/compact`，ACP 仅在程序声明支持时显示。完成后对话中会显示「上下文已压缩」。

## 创作技能 {#skills}

工作台内置 6 个创作技能，覆盖从写稿到自定义端点适配的完整流程。

| 技能名称 | 用途 |
| --- | --- |
| `generate-script` | 从灵感起步、切分原文或编写与修订正式脚本 |
| `generate-assets` | 登记角色、角色造型、场景、道具与商品并审阅设定图 |
| `generate-storyboard` | 规划宫格、生成分镜图或视频并续跑中断任务 |
| `edit-video` | 审片、编排剪辑时间线并导出成片或剪映草稿 |
| `skill-creator` | 将可复用流程整理为新技能包或改进已有技能 |
| `adapt-custom-endpoint` | 编写、校验并测试自定义图片或视频调用端点 |

公开镜像仓库 [`ArcReel/skills`](https://github.com/ArcReel/skills) 包含上述全部 6 个内置技能以及用于外部宿主接入的 `setup-arcreel-skills`，共 7 个技能。

### 范围、创建与同步 {#skill-management}

- **优先级**。同名技能按已启用的项目技能、全局技能、内置技能依次生效。全局停用的技能无法在项目中开启。在「设置 → Agent → 技能」管理全局技能，在「项目设置 → 技能」管理项目技能。
- **新建与调用**。点「新建技能」，在 `SKILL.md` 顶部填写 `name`、`description` 和可选 `icon`，下方编写操作说明。保存后在对话中输入 `/` 即可查看和调用。
- **导入、复制与导出**。在「导入技能」支持搜索 skills.sh、填写 GitHub 仓库（如 `owner/repo@v1`）或拖入 `.zip` / `.skill` 文件。含 `scripts/` 的包可能执行代码，请只安装可信来源。支持「复制为新技能」「复制到全局」和「导出 ZIP」（导出前自动扫描疑似明文凭证），也可从[市场](./market.md#browse-entries)安装或分享。
- **命令行同步与备份**。在项目根目录运行 `npx skills` 安装或移除技能后，打开技能列表或导出备份会自动同步 `skills-lock.json` 与 `.agents/skills/`。项目备份包含项目技能与开关，不包含全局技能和手动放入 `.agents/skills/` 的未托管目录。

## MCP 接入 {#mcp}

内嵌会话自动挂载本地回环 MCP 服务，与外部 `/mcp` 共用同一套项目创作工具集与风险标注。

### 外部 Agent 连接 `/mcp` {#external-mcp}

打开「设置 → Agent → 外部接入」，创建以 `arc-` 开头的访问令牌（仅创建时完整展示，请妥善保存）。

- **「自动配置」**。复制提示词给外部 Agent，自动安装 `ArcReel/skills`、配置 `/mcp` 并调用 `list_projects` 验证连接。
- **「手动配置」**。按客户端复制对应命令或配置，支持 Claude Code、Codex（`~/.codex/config.toml`）、Cursor（`.cursor/mcp.json`）以及通用 Streamable HTTP 客户端。看到 `<YOUR_ARC_TOKEN>` 时手动替换完整令牌，不要提交到代码仓库。

如果你自行实现客户端，请通过 `POST /mcp` 发送请求，并从同一响应流读取进度通知和结果。该端点采用无状态模式，已认证的 `GET /mcp` 请求会返回 `405 Method Not Allowed`。

远程经反向代理开放 `/mcp` 时的 HTTPS、SSE、CORS 与令牌要求见[环境变量](../ops/deployment.md#env-vars)。

### 为内嵌 Agent 登记第三方 MCP 服务 {#third-party-mcp}

打开「设置 → Agent → MCP 服务」登记 `stdio` 或 `http` 类型的第三方 MCP 服务。

- **三级覆盖**。默认在「整个实例（所有项目）」生效，可切换到指定项目单独覆盖，并支持在单个会话中临时开关。
- **凭据保护与本机导入**。敏感环境变量、请求头和客户端密钥存入服务端加密存储或经 `${ENV_VAR}` 展开，配置文件不落明文。支持只读扫描并导入本机 Claude Code、Codex、Antigravity 的 MCP 配置（不回写原文件），导入后请检查自定义鉴权头是否已移入加密字段。
- **隔离边界**。第三方 MCP 子进程不会收到 `ARCREEL_API_TOKEN` 或媒体供应商密钥，但 `stdio` 子进程与 ArcReel 服务同用户运行，只接入可信服务。

## 记忆与运行限制 {#memory-and-limits}

在对话中直接要求 Agent 记住偏好或约定，默认写入当前项目记忆，明确说明跨项目沿用时写入全局记忆。在「项目设置 → 项目记忆」与「设置 → Agent → 记忆」可查看、搜索、手动编辑、撤销修改、归档和恢复条目。关闭开关会保留已有记忆，但不再向新会话注入摘要或暴露记忆工具。外部 `/mcp` 访问记忆时须指定项目，子会话仅支持搜索记忆。

| 运行项 | 限制或默认值 |
| --- | --- |
| 空闲会话进程保留（支持冷恢复的 Harness） | 无人查看 `2` 分钟后回收 |
| 空闲会话进程保留（其他 Harness） | 无人查看 `30` 分钟后回收 |
| 空闲会话进程保留（有人查看中） | 最多保留 `12` 小时 |
| 会话启动注入的记忆摘要 | 最多 `1800` 个字符（仅收录完整条目，其余仍可检索） |
