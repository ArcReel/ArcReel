# 新增与升级依赖

1. 由包管理器写入版本与锁文件。后端用 `uv add <包>`，开发依赖加 `--group dev`。前端和文档站在各自目录用 `pnpm add <包>`。
2. 主仓运行 `uv run deptry lib server alembic scripts tests`，涉及市场或目录子包时在子包目录另跑 `uv run deptry src tests`。直接 import 的第三方包需要声明，间接加载的运行时插件按 deptry 约定登记。

[Dependabot](../../.github/dependabot.yml) 按目录聚合应用依赖的安全更新，继续维护 GitHub Actions 的常规版本。常规应用依赖升级按锁文件合并，兼容性适配随升级一起提交。

MCP 2.x 的流式 HTTP 客户端使用 `httpx2`。deptry 为 `socksio` 保留 DEP002 豁免，供 `httpx2` 按需加载 SOCKS 代理传输。取消回归测试直接使用 `anyio` 构造传输层取消域，因此为它保留 DEP004 豁免。

## 已知版本约束

- **`pydantic-core` 随 `pydantic` 一起升级。** `pydantic` 精确锁定核心库版本，单独升级核心库可能引入预发布版 `pydantic`。
- **`packaging` 锁定在 25.x。** 直接依赖 `xai-sdk`（截至 `1.21.0`）声明 `packaging<26,>=25.0`，阻断解析 `packaging 26.x`（解锁条件：`xai-sdk` 放宽 `packaging` 上限至 `>=26`）。
- **TypeScript 锁定在 6.x。** `frontend/` 受 `typescript-eslint` 尚不支持 TypeScript 7 约束（升级报错 `Error: typescript-eslint does not support TS 7.0.`，解锁条件：`typescript-eslint` 支持 TS 7）；`website/` 另受 `@docusaurus/tsconfig` 含已移除的 `baseUrl` 选项约束（解锁条件：`@docusaurus/tsconfig` 去掉 `baseUrl`）。
- **`@types/node` 跟随 `frontend/package.json` `engines.node` 的 Node 主版本（当前 26）。**
- **`pyproject.toml` 与 `frontend/package.json` 的 `version` 字段由 release-please 维护**，视为只读。
- **shadcn 原语需随依赖同步升级。** 单纯升级依赖包不会重新生成 `frontend/src/components/ui/*.tsx`。大版本（major）升级应单独开 PR，并在同一 PR 中对已安装组件运行 `pnpm exec shadcn add <组件> --diff`，手动合并上游改动，同时保留有意的本地修改。遇到原语缺陷时，也先用 `add --diff` 排查上游是否已修复。
- **供应商图标只使用 `@lobehub/icons/es/*/components/{Color,Mono}` 的独立 SVG 入口。** `frontend/pnpm-workspace.yaml` 的定向 override 排除该包的 `@lobehub/ui` peer；这些入口只依赖 React，不使用其 UI 组件，避免自动引入另一套 UI 与动效依赖。若改用 Avatar、组合入口或其他依赖 `@lobehub/ui` 的组件，先复核此约束。

## 提交钩子

提交钩子使用独立的 uv 项目 `.github/hooks`，以便在应用仍使用 `packaging 25.x` 时安装安全版本的 `virtualenv`。从根项目虚拟环境安装过钩子的开发者需按贡献指南重新安装。

1. 运行 `uv tree --project .github/hooks --locked --outdated` 检查可升级版本。
2. 新增依赖或调整版本约束时运行 `uv add --project .github/hooks '<包>==<版本>'`，不要将钩子依赖加入根项目的 dev 组。仅更新锁定版本时运行 `uv lock --project .github/hooks --upgrade-package <包>`。
3. 运行 `uv lock --project .github/hooks --check` 和 `uv run python scripts/gate.py workflows`，提交钩子项目的清单和锁文件变更。
