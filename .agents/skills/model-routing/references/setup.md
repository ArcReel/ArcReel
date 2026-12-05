# 初始化模型路由配置

项目 `docs/agents/model-routing.json` 与用户级 `~/.config/model-routing.json` 都不存在（或用户要求重新配置）时执行。

## 1. 访谈用户

一次问清三件事：

1. **已有的 AI 订阅或按量 API**：厂商与套餐档位（如 ChatGPT Plus/Pro、Claude Pro/Max、Google AI Pro/Ultra、GLM/DeepSeek/MiniMax 编程套餐、按量 API 等）。
2. **本地可用的 Harness**：实际安装并用于委派的工具（如 Claude Code、Codex、Antigravity CLI、OpenCode 等）。当前环境支持查询可用模型列表时（如 `orchestrator_capabilities`），顺手核对各 Harness 实际接受的模型 ID。
3. **偏好（可选）**：日常偏重省额度还是质量优先；配置存为个人跨项目共享（默认 `~/.config/model-routing.json`）还是当前项目共享（`docs/agents/model-routing.json`）。

## 2. 结合 `Fei-Craft/real-api-pricing` 选型

拉取 [Fei-Craft/real-api-pricing](https://github.com/Fei-Craft/real-api-pricing) 的最新数据快照：

```bash
curl -fsSL https://raw.githubusercontent.com/Fei-Craft/real-api-pricing/main/derived/points.json
```

按用户的订阅套餐（`plan` / `vendor` / `billing`）筛选可用点，结合**真实单价**（`real_usd_per_mtok`）、**月额度**（`monthly_yi`、`unmetered`）与**分榜能力**匹配各档位，同时让不同订阅承担各自最擅长的角色，避免把高单价或小额度套餐消耗在 `quick` / `standard` 上：

| 档位 | 选型侧重 | 参考字段 |
|---|---|---|
| `quick` | 单价最低、额度充裕、响应快（`low`/`medium`） | `real_usd_per_mtok`、`monthly_yi`、`unmetered` |
| `standard` | 编程能力与额度性价比最均衡的主力（`medium`） | `aa_coding_agent_index__score`、`arena_agent_mode__score`、`real_usd_per_mtok`、`monthly_yi` |
| `complex` | 复杂工程与跨模块推理能力强（`high`） | `aa_coding_agent_index__score`、`deepswe_1_1__score`、`aa_intelligence_index__score` |
| `debug-fix` | 终端排障、根因定位与测试修复最强（`high`；可选 `escalate` 升至最高 effort） | `terminal_bench_4__score`、`aa_terminal_bench_4__score`、`deepswe_1_1__score` |
| `visual` | 前端组件、布局与审美表现最强（`high`） | `open_design_arena__score`、`arena_code__score` |
| `writing` | 综合理解与写作自然、额度友好（`medium`） | `aa_intelligence_index__score`、`real_usd_per_mtok` |
| `architect` | 可用池中推理上限最高的模型与最高 effort | `aa_intelligence_index__score`、`deepswe_1_1__score` |
| `review` | 每个实现者 Harness 映射到**不同 Harness** 中 `debug-fix` / `complex` 最强的模型（仅 1 个 Harness 时用该 Harness 的高推理配置） | 同 `debug-fix` / `complex` |

无法联网拉取快照时明确告知用户，基于用户订阅与当前环境可用模型给方案，并说明未参考价格快照。

## 3. 确认并持久化

向用户展示拟定方案：每个 Category 与 Review 行的首选、effort、fallback，以及对应的套餐真实单价、月额度与关键榜单依据。用户确认或调整后，按以下结构写入目标 JSON 文件（订阅属于个人环境时默认写入 `~/.config/model-routing.json`，不提交到公开仓库；团队统一约定时写入项目的 `docs/agents/model-routing.json`）：

```json
{
  "updated_at": "YYYY-MM-DD",
  "pricing_source": "Fei-Craft/real-api-pricing",
  "subscriptions": ["<套餐名>"],
  "categories": {
    "quick": {
      "primary": { "harness": "<harness>", "model": "<model-id>", "effort": "low" },
      "fallback": [
        { "harness": "<harness>", "model": "<model-id>", "effort": "medium" }
      ]
    },
    "standard": {
      "primary": { "harness": "<harness>", "model": "<model-id>", "effort": "medium" },
      "fallback": []
    },
    "complex": {
      "primary": { "harness": "<harness>", "model": "<model-id>", "effort": "high" },
      "fallback": []
    },
    "debug-fix": {
      "primary": { "harness": "<harness>", "model": "<model-id>", "effort": "high" },
      "fallback": [],
      "escalate": { "harness": "<harness>", "model": "<model-id>", "effort": "xhigh" }
    },
    "visual": {
      "primary": { "harness": "<harness>", "model": "<model-id>", "effort": "high" },
      "fallback": []
    },
    "writing": {
      "primary": { "harness": "<harness>", "model": "<model-id>", "effort": "medium" },
      "fallback": []
    },
    "architect": {
      "primary": { "harness": "<harness>", "model": "<model-id>", "effort": "xhigh" },
      "fallback": []
    }
  },
  "review": {
    "<implementer-harness>": {
      "primary": { "harness": "<reviewer-harness>", "model": "<model-id>", "effort": "high" },
      "fallback": []
    }
  }
}
```

写完后回到 SKILL.md 继续本次委派。
