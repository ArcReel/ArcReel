---
status: accepted
---

# Agent 经领域工具写入项目数据与自托管信任边界

直接写剧本和 `project.json` 曾只检查 JSON 语法，绕过剧本结构校验和项目资产校验。Agent 现在通过服务端 MCP 领域工具写入项目正式数据，服务端工具使用与其他写入方相同的校验入口、项目写锁与修订号校验，剧本保存的兼容策略见 [ADR 0002](0002-save-validation-no-worse-semantics.md)。

批量结构编辑以读取时的剧本修订为条件，在锁内对整批候选内容做结构、引用与适用的发声预检。预检失败时整批零写入，未被本批改动的历史发声问题可继续保留。剧本、集索引及产物清单的更新在同一临界区编排，后一步失败时补偿已写内容。读到旧骨架时按数据形状解析，使历史剧本可编辑，生成仍受项目路线约束，见 [ADR 0045](0045-script-skeleton-registry-dual-resolvers.md)。

新增或拆分结构时会分配新的条目 ID，其中拆分后的首项沿用原 ID 及其已有产物。修改正文或提示词只改变内容，产物时效在读取时动态计算。结构移除连带的媒体与版本进入项目回收站，见 [ADR 0062](0062-artifact-lifecycle-and-currency.md) 和 [ADR 0107](0107-deletion-goes-to-trash-restore-only-adds.md)。

## 自托管信任边界（1.0.0-rc）

ArcReel 定位为单用户与小团队自托管应用。1.0.0-rc 移除了原绑定单一 SDK 的内核文件沙箱启动强门禁与 `PreToolUse` 文件路径黑名单（原 ADR 0026），改由以下明确边界承担防护：

- **默认 `full-access` 下的写入约束**：防误改项目正式数据依赖完整的 MCP 领域工具集、共享 `AGENTS.md` 指令约定以及服务端事务写锁与修订号校验，而非宿主级强文件隔离。需要逐步把关时，用户可在对话栏或设置页将权限降档至 `auto-accept-edits` 或 `approval-required`（引擎不支持 `approval-required` 时 fail-closed 拒启动，见 [ADR 0135](0135-multi-agent-engine-runtime-and-connection-abstraction.md)）。
- **显式 CLI 路径 `realpath` 守卫**：自定义或覆写智能体 CLI 路径时，[cli_lifecycle.py](../../lib/agent/cli_lifecycle.py) 统一做 `realpath` 解析，禁止指向任意项目目录或 `runtime/managed-cli` 之外的数据目录，阻断会话写入文件被配置为可执行入口。
- **第三方 MCP 凭据边界（一期）**：启用的第三方 MCP 凭据对其所属会话的 CLI 进程环境可见，且同操作系统用户下的 stdio 子进程无独立内核文件隔离；但 `ARCREEL_API_TOKEN` 与媒体供应商密钥严格禁止进入第三方 MCP 子进程（见 [ADR 0027](0027-provider-secrets-banned-from-process-env.md) 与 [ADR 0136](0136-session-loopback-mcp-and-evolvable-relay-boundary.md)）。
- **不透明自定义本地 ACP 的 `role="review"` 残余边界**：`delegate_task(role="review")` 在服务端 MCP 令牌层物理限定为只读工具子集且不挂载第三方 MCP；对于已知内置引擎驱动同时收紧其内置工具权限，而对外部不透明的自定义本地 ACP 智能体，服务端无法剥夺该进程自身的宿主文件或命令能力，此残余边界归属管理员显式信任的本地可执行程序。

## Considered Options

- **保留内核文件沙箱（`bwrap` / `sandbox-exec`）与 `PreToolUse` 文件黑名单（原 ADR 0026）**：否决。高度耦合单一 Claude SDK，在 Docker（需放宽 seccomp/AppArmor）与原生 Windows 上运维摩擦大，且无法复用到 Codex、Pi 与 ACP 引擎。
- **为无沙箱引擎构造项目权威数据只读视图与独立可写暂存区**：否决。在单用户自托管定位下引入过高复杂度，且与创作者在工作区内直接协作的预期冲突。
