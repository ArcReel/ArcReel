# CodeQL

REST login `github-advanced-security[bot]`。每次 push 后自动分析，没有手动命令。

CodeQL 不读 inline 回复：修复后由分析更新告警，未修复的告警也不一定再次评论。所以每次核对 `security_alerts.open_introduced`，而不只看本轮新评论。

## 安全门槛

退出须同时满足：

- `codeql_checks.all_ok == true`：当前 HEAD 的分析完成且成功。`total == 0`、pending 或失败都不是通过。
- `security_alerts.available == true`，且 `open_introduced` 为空，或只剩经核实并在案的误报。该列表已排除 base 的存量告警，检查标题中的 `N new alerts` 不能代替它。

## 处置告警

新告警按 `review-adjudication`「举证与修复」核实。核实为误报的，在 PR 顶层评论按 alert number 写明污点链终点与结论，即纳入在案清单；证据不足以定论的交委派方裁决。dismiss 只由用户执行，退出汇报列出待 dismiss 的告警。

`review-bots.json` 中 `codeql_false_positives` 列出的家族，核实前提仍成立即可直接在案；记录 alert number 与实际污点终点，已有记录且前提未变时沿用结论。超出所列范围的（例如在受保护的返回值之后又拼接了未校验的输入）按普通告警处理。

在案清单从 PR 顶层评论按 alert number 核对；`query.sh ... history` 不含这些人工说明。

## 专属故障

- 分析失败或 alerts API 不可用：交接。分析失败时告警数据可能仍属于旧 HEAD，不能据此终核。
- 权限不足也会返回 404，不能据此判定未接入。分析全程为 0、alerts 不可用且从无该机器人评论时，只说明疑似未接入：经委派方确认后才能跳过门槛，并在汇报中标明未核对。
