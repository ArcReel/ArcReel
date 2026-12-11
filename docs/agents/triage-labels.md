# 分流标签

各 skill 使用下列 GitHub 标签。每个待分流对象的下一步由状态标签决定，巡检由 `triage-sweep` skill 按下文「巡检」一节运行。

| 标签 | 下一步 |
| --- | --- |
| `needs-triage` | 维护者判断价值、方向或优先级。 |
| `needs-info` | 等待提问者补充信息，或等待 PR 作者提交修改。 |
| `ready-for-agent` | Agent 可按已明确的范围实施。 |
| `ready-for-human` | 维护者负责处理或合并。 |
| `wontfix` | 记录原因后关闭。 |
| `parked` | 已评估并搁置，退出待分流队列。 |

`bug`、`enhancement` 是类别标签。

## 巡检

`triage-sweep` 按本节运行。

- 范围来源：`PRODUCT.md`、有效 ADR（`docs/adr/`）、`CONTRIBUTING.md`、`.out-of-scope/`
- 必需检查：`license/cla`（最新提交缺少该状态时，可访问 `https://cla-assistant.io/check/ArcReel/ArcReel?pullRequest=<PR 号>` 触发重检；仍缺失时不按未签署处理，并将链接列入巡检摘要）
- 等待天数：14
- 跳过的标签：`Spec`、`parked`
- 上游已初判标记：正文中含 `<!-- community-bot -->` 且已带 `needs-triage` 的 issue，在无新增评论或正文修改时跳过重复初判，直接纳入巡检摘要的待维护者处理清单。
