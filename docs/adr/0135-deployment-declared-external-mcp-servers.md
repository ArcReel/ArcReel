---
status: accepted
---

# 部署方声明外部 MCP 服务器接入 Agent 会话并自动放行其工具

Agent 会话目前只挂内嵌的 `arcreel` MCP 服务器，工具面完全由 ArcReel 单源声明（[ADR 0087](0087-agent-toolset-single-declaration.md)）决定。需要重依赖、长算力或部署方私有的能力，例如音频解码体检、语音转写、提示词规范校验，若做进内核，会同时扩大依赖清单与镜像体积，并让用不到这些能力的部署一起付代价；这也与 [ADR 0134](0134-agent-capability-boundary-and-four-layer-harness.md) 的能力二元边界与四层 Harness 分层冲突。这些能力共同的特征是「部署方本来就有自己的运行时」，把它们放在 ArcReel 之外的 MCP 服务器里，比搬进内核更符合各自的生命周期。

因此新增 `ARCREEL_EXTERNAL_MCP_SERVERS`（JSON 数组）供部署方声明外部 MCP 服务器。ArcReel 按 Streamable HTTP 把每个条目并入新会话的 `mcp_servers`，并把 `mcp__<name>__*` 追加进 `allowed_tools`。机制与具体服务器无关：任何语言、任何进程，只要实现 MCP 的 Streamable HTTP 传输即可接入。未配置时完全关闭，装配结果与改动前一致。

ArcReel 只做「接入与放行」：不引入外部服务器的依赖、不托管其进程、不代理其网络、不校验其返回内容。

## 规则

- **声明形态与校验**：每项 `{name, url, headers}`。`name` 匹配 `^[a-z][a-z0-9_-]{0,31}$`，且 `arcreel` 为内嵌服务器保留；`type` 目前只接受 `http`（SDK 的 Streamable HTTP 传输）；`url` 必须是 `http://` 或 `https://` 地址；`headers` 可选，只接受字符串键值。
- **工具名由 name 派生，白名单同步追加**：工具以 `mcp__<name>__<tool>` 暴露，会话同时获得 `mcp__<name>__*` 的放行。权限链是 Hooks → Deny → Permission mode → Allow → `canUseTool`，工具的可见性来自 `mcpServers`，可用性最终落在 `canUseTool` 的默认拒绝；只接 server 不补白名单，调用侧只会看到「工具不存在」或未授权。
- **默认关闭**：未设置或空值等于关闭；此时 `mcp_servers` 只有 `arcreel`，`allowed_tools` 只多出既有的 `mcp__arcreel__*`。
- **整份生效**：任一条目不合法时整份配置被忽略并记 error，按「没有外部 server」处理。工具名与白名单必须成对出现：静默收下部分条目会让这些 server 的工具因缺少放行而落到默认拒绝，调用侧无法区分「没配置」与「配置写错了一半」。
- **与内嵌服务器共存**：外部 server 并入同一张 `mcp_servers`，撞名时内嵌 `arcreel` 优先，外部条目跳过并记 error。外部配置不能顶掉内嵌工具。
- **配置属于部署实例级**：装配每个会话时现读进程环境，不落库、不随会话持久化、不进入项目文件；部署侧改动后，下一个新会话即生效。放行粒度是单个 server 的全部工具，不细分到工具级；更细的边界由外部 server 自己实现，ArcReel 不增加第二套工具权限模型。
- **只读子智能体不接入**：`AgentAccessPolicy.READ_ONLY_SUBAGENT_TOOLS` 仍是固定名单（`Read`/`Glob`/`Grep` 加单个 `mcp__arcreel__*` 工具），不含外部工具。主会话与通用子智能体按 `allowed_tools` 继承。
- **不代理网络、不校验内容**：ArcReel 只把端点交给 SDK，不中转请求、不缓存响应、不解析返回值。外部 server 的可达性、鉴权与内容由部署方负责；不可达时表现为工具调用错误，不影响会话建立与内嵌工具。

## 与既有决策的关系

- **ADR 0134 能力二元边界与四层 Harness**：0134 划的是 ArcReel 自有工具集的能力边界与承诺口径，外部 server 不属于该工具集，也不改变其中「不纳入」的五类能力承诺。分层上它只挂在 Layer 1 的能力面：增加能力端点，不参与 Layer 2 制作计划、Layer 3 共享技能与 Layer 4 宿主壳，ArcReel 也不为外部工具维护技能与编排配方，这部分由外部 server 自己的工具描述与部署方文档承担。
- **ADR 0133 会话级凭证、模型与计费隔离**：0133 管的是模型供应商凭证与会话绑定、计价倍率。外部 MCP 的 `headers` 不是 ArcReel 凭证体系的一部分：不写数据库、不参与计价、不随会话切换。配置是实例级的，同一实例的所有新会话共享同一组外部 server，不存在「每个会话用自己的外部 MCP 令牌」。会话级声明若成为需求，另行设计。
- **[ADR 0065](0065-remote-mcp-trusts-existing-api-keys.md) 与外部 Agent 接入**：0065 处理的是反方向，外部 Agent 通过 `/mcp` 调用 ArcReel。本决定不改变那条链路的鉴权模型。

## Considered Options

- **保持只做供应商与端点集成，把能力做进内核**：否决。音频解码、语音转写这类能力要重依赖和长算力，进内核会改依赖清单与镜像体积，还要求所有部署为少数部署才用的能力付代价；也与 0134 的分层冲突。外部进程本来就有自己的运行时，让它留在原地最省。
- **由 ArcReel 以 stdio 子进程方式托管外部 server**：否决。那样 ArcReel 要接安装、启动、崩溃重启、日志与版本，等于把部署方运行时的生命周期收进内核；Streamable HTTP 让 server 留在部署方已有的进程与网络里。
- **把外部 server 做成 WebUI 或数据库里的可配项**：本次否决。会引入配置界面、校验与审计、权限模型与多租户问题；首个用例是「运维替这台实例挂一个端点」，进程环境已够用。需要实例内自助配置时再设计。
- **自动发现或信任 Agent 运行时遇到的 MCP 端点**：否决。能力面必须由部署方显式声明，不能让模型或运行期发现自行扩大工具边界。

## Consequences

- **令牌进进程环境是已知代价**：`headers` 原文留在 `ARCREEL_EXTERNAL_MCP_SERVERS` 里，并随会话装配进入 SDK 的 `mcp_servers.headers`；能读进程环境、容器配置或该会话运行环境的人可见。它不受 [ADR 0027](0027-provider-secrets-banned-from-process-env.md) 的供应商密钥清洗保护，因为那份清单按已知供应商密钥名枚举，也不出现在 Agent 工具结果里。缓解方式是把外部 server 的令牌做成低权限、短时效的独立凭据并在部署侧按密钥管理，不把供应商主密钥写进这条配置。
- 能力面随部署分化：同一版本在不同部署上的 Agent 工具清单可以不同。排障与文档必须以部署配置为准，不能按产品版本推断 Agent 能做什么。
- 外部 server 不可达时，会话仍能建立，内嵌工具与创作主链路不受影响，失败只落在对应工具调用上。
- 存量部署行为不变：默认关闭，未配置时不产生任何额外 server 或白名单条目。

范围与验收见 [#4293](https://github.com/ArcReel/ArcReel/issues/4293)。
