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
- 上游初判标记：带 `needs-triage` 且正文含 `<!-- community-bot -->` 的 issue。上游在建单时完成初判，首次巡检以 issue 的 `createdAt` 为基准，之后优先用最后一条巡检评论的创建时间。
- 比较评论创建时间与正文最后编辑时间（`lastEditedAt`，明确为 `null` 表示未编辑）。标签变化也会更新 `updatedAt`，不能据此推断正文修改。基准后无新评论或正文修改时，跳过重复初判，直接列入待维护者处理清单。有变化或无法核实时重新初判。
