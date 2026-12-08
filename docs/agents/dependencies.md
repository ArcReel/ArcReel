# 新增与升级依赖

1. 由包管理器写入版本与锁文件。后端用 `uv add <包>`，开发依赖加 `--group dev`。前端和文档站在各自目录用 `pnpm add <包>`。
2. 在 [Dependabot 配置](../../.github/dependabot.yml)中，将新增的直接依赖归入对应生态的主题分组。运行 `uv run python scripts/audit_conventions.py --check` 会检出仅落入 `all-other` 的直接依赖。
3. 主仓运行 `uv run deptry lib server alembic scripts tests`，涉及市场或目录子包时在子包目录另跑 `uv run deptry src tests`。直接 import 的第三方包需要声明，间接加载的运行时插件按 deptry 约定登记。

MCP 2.x 的流式 HTTP 客户端使用 `httpx2`。deptry 为 `socksio` 保留 DEP002 豁免，供 `httpx2` 按需加载 SOCKS 代理传输。取消回归测试直接使用 `anyio` 构造传输层取消域，因此为它保留 DEP004 豁免。

## 已知版本约束

- **`packaging` 锁定在 25.x。** 直接依赖 `xai-sdk`（截至 `1.21.0`）声明 `packaging<26,>=25.0`，阻断解析 `packaging 26.x`（解锁条件：`xai-sdk` 放宽 `packaging` 上限至 `>=26`）。已在 [Dependabot 配置](../../.github/dependabot.yml)忽略 `>=26`。
- **`tree-sitter-language-pack` 锁定在 `0.13.0`。** 自 `1.0.0` 起上游改为运行时从 GitHub Releases 按需下载语法共享库至用户缓存目录，违反 [ADR 0121](../adr/0121-source-comment-ratchet-and-decision-records.md)（不从网络临时下载解析器）及[测试规范](../standards/testing.md)（`unit` 档不触达网络且写文件只落在 `tmp_path`）；`0.13.0` 随 wheel 内置全部语法且兼容 `tree-sitter 0.27.x`（解锁条件：上游提供内置语法的离线 wheel，或修订 ADR 0121 并改用离线语法分发方案）。已在 [Dependabot 配置](../../.github/dependabot.yml)忽略 `>=1`。
- **TypeScript 锁定在 6.x。** `frontend/` 受 `typescript-eslint` 尚不支持 TypeScript 7 约束（升级报错 `Error: typescript-eslint does not support TS 7.0.`，解锁条件：`typescript-eslint` 支持 TS 7）；`website/` 另受 `@docusaurus/tsconfig` 含已移除的 `baseUrl` 选项约束（解锁条件：`@docusaurus/tsconfig` 去掉 `baseUrl`）。两端已在 [Dependabot 配置](../../.github/dependabot.yml)各自忽略 `>=7`。
- **`@types/node` 跟随 `frontend/package.json` `engines.node` 的 Node 主版本（当前 26）。** Dependabot 忽略其 semver-major 更新，随 Node 主版本升级手动调整。
- **`pyproject.toml` 与 `frontend/package.json` 的 `version` 字段由 release-please 维护**，视为只读。
- **shadcn 原语需随依赖同步升级。** 单纯升级依赖包不会重新生成 `frontend/src/components/ui/*.tsx`。大版本（major）升级应单独开 PR，并在同一 PR 中对已安装组件运行 `pnpm exec shadcn add <组件> --diff`，手动合并上游改动，同时保留有意的本地修改。遇到原语缺陷时，也先用 `add --diff` 排查上游是否已修复。
- **`playwright-core` 由 override 跟随 `@playwright/test` 的版本。** `frontend/pnpm-workspace.yaml` 的 `"playwright-core": "$@playwright/test"` 让 `@axe-core/playwright` 的 peer 与 `react-doctor` 等间接依赖都解析到同一份 `playwright-core`。去掉它后，间接依赖可能拉入更新的 `playwright-core`，e2e 中会出现两套 `Page` 类型，`pnpm typecheck` 报 `TS2739`。升级 `@playwright/test` 时 override 自动跟随，无需改动。
- **供应商图标只使用 `@lobehub/icons/es/*/components/{Color,Mono}` 的独立 SVG 入口。** `frontend/pnpm-workspace.yaml` 的定向 override 排除该包的 `@lobehub/ui` peer；这些入口只依赖 React，不使用其 UI 组件，避免自动引入另一套 UI 与动效依赖。若改用 Avatar、组合入口或其他依赖 `@lobehub/ui` 的组件，先复核此约束。
