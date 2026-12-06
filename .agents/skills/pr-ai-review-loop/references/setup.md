# 初始化审查机器人配置

项目缺少 `docs/agents/review-bots.json` 时执行，产出该文件后回到 SKILL.md 继续。

## 1. 识别已启用的机器人

取最近 10 个已合并的 PR，汇总其中出现过的作者与检查：

```bash
gh pr list --state merged --limit 10 --json number --jq '.[].number'
gh api 'repos/{owner}/{repo}/issues/<PR>/comments?per_page=100' --jq '.[].user.login'
gh api 'repos/{owner}/{repo}/pulls/<PR>/reviews?per_page=100' --jq '.[].user.login'
gh api 'repos/{owner}/{repo}/issues/<PR>/reactions?per_page=100' --jq '.[].user.login'
gh pr checks <PR> --json name,workflow
```

| 机器人 | 配置键 | 识别依据 |
|---|---|---|
| CodeRabbit | `coderabbit` | 评论或 review 作者 `coderabbitai[bot]` |
| Codex | `codex` | review、评论或 reaction 作者 `chatgpt-codex-connector[bot]` |
| CodeQL | `codeql` | 名为 `CodeQL` 或 `Analyze (<语言>)` 的检查 |

只在少数旧 PR 出现、近期 PR 已消失的视为已停用。一个也识别不到时，向委派方报告，本 PR 只按 CI 与人工审查收敛。

## 2. 定角色

- **`primary`（主审）**：每个 HEAD 都要覆盖。CodeRabbit 启用时由它担任；未启用 CodeRabbit 而启用 Codex 时由 Codex 担任。
- **`targeted`（定向）**：只在特定条件下请求审查。CodeRabbit 与 Codex 都启用时 Codex 为定向。
- **`security-gate`（安全门槛）**：CodeQL。

## 3. 写项目策略

- **`codex_high_risk_behaviors`**（Codex 为 `targeted` 时）：从产品定位、架构文档和项目的教训库中归纳 3–6 类做错代价高、单看 diff 难以发现的跨边界行为，每类配一个端到端的问题示例。归纳不出时留空数组 `[]`，Codex 只在主审出现覆盖缺口时触发。
- **`codeql_false_positives`**（启用 CodeQL 时）：初始化时留空数组 `[]`。只由维护者添加：写明规则 id、污点链终点与使保护成立的不变量。

## 4. 写入

按下面的结构写 `docs/agents/review-bots.json`（只保留已启用的机器人键），作为独立 commit 随当前 PR 提交；当前分支不归你写时，交委派方落盘后再继续。

```json
{
  "bots": {
    "coderabbit": "primary",
    "codex": "targeted",
    "codeql": "security-gate"
  },
  "codex_high_risk_behaviors": [
    {
      "behavior": "<行为>",
      "example": "<从实际入口出发、跨边界的端到端问题>"
    }
  ],
  "codeql_false_positives": [
    {
      "rule": "<规则 id>",
      "sink": "<污点链止于何处>",
      "invariant": "<使其安全的不变量>"
    }
  ]
}
```
