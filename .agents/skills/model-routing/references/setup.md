# 初始化模型路由配置

项目 `docs/agents/model-routing.json` 与用户级 `~/.config/model-routing.json` 都不存在（或用户要求重新配置）时执行。

## 1. 访谈用户

一次问清三件事：

1. **已有的 AI 订阅或按量 API**：厂商与套餐档位（如 ChatGPT Plus/Pro、Claude Pro/Max、Google AI Pro/Ultra、GLM/DeepSeek/MiniMax 编程套餐、按量 API 等）。
2. **本地可用的 Harness**：实际安装并用于委派的工具（如 Claude Code、Codex、Antigravity CLI、OpenCode 等）。当前环境支持查询可用模型列表时（如 `orchestrator_capabilities`），顺手核对各 Harness 实际接受的模型 ID。
3. **偏好（可选）**：日常偏重省额度还是质量优先；配置存为个人跨项目共享（默认 `~/.config/model-routing.json`）还是当前项目共享（`docs/agents/model-routing.json`）。

## 2. 结合 `Fei-Craft/real-api-pricing` 与任务契合度选型

查阅 [Fei-Craft/real-api-pricing](https://github.com/Fei-Craft/real-api-pricing) 的最新数据（按其仓库当前目录与说明读取订阅真实单价、月额度及各榜单不同 effort 档位的单任务成本与分数）。无法联网时明确告知用户，仅基于用户订阅与当前环境可用模型给方案并说明未参考价格快照。

选型同时看三个维度：
- **真实订阅下的单任务成本（Cost per Task）与 effort 帕累托**：结合订阅相对标价的折扣与各 effort 档位的单任务成本，为每档选甜点 effort，而不是只看单 token 价格或一律拉满最高 effort；
- **月额度与角色分担**：按各套餐月额度合理分流，避免把高单价或小额度套餐消耗在高频日常任务上；
- **任务契合度**：榜单分数只作定量筛选，最终按各档的实际工程特性匹配：

| 档位 | 任务契合度与选型侧重 |
|---|---|
| `quick` | 响应快、延迟低、额度充裕（`low`/`medium`），避免长思考开销 |
| `standard` | 原生 Harness 工具调用稳定、指令遵循好、单任务性价比与月额度最均衡的主力（`medium`） |
| `complex` | 跨模块推理与大范围改动把控力强（`high`） |
| `debug-fix` | 终端排障、根因定位与测试修复最强（`high`；可按需配置 `escalate` 升至最高 effort） |
| `visual` | 前端布局、交互审美与多模态视觉理解表现最强（`high`） |
| `writing` | 目标语言（如中文）表达自然克制、综合理解强且额度友好（`medium`） |
| `architect` | 可用池中推理上限最高的模型与最高 effort |
| `review` | 每个实现者 Harness 优先映射到**不同模型家族 / 不同 Harness** 中排障与复杂审查最强的模型，获取互补视角（仅 1 个 Harness 时用其高推理配置） |

## 3. 确认并持久化

向用户展示拟定方案：每个 Category 与 Review 行的首选、effort、fallback，以及对应的订阅单任务成本、月额度与任务契合理由。用户确认或调整后，按以下结构写入目标 JSON 文件（订阅属于个人环境时默认写入 `~/.config/model-routing.json`，不提交到公开仓库；团队统一约定时写入项目的 `docs/agents/model-routing.json`）：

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
