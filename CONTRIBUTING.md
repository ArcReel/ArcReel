# 贡献指南

欢迎贡献代码、报告 Bug 或提出功能建议。

- 以推广某项商业服务为主要目的的 PR（如单独接入某家商业服务或在文档中加入推广链接）会被关闭；商务合作请联系 `support@arc-reel.com`。
- 带 `ready-for-agent` 标签的 issue 已写好实现规格，由维护方 coding Agent 直接实现，外部 PR 会被关闭。
- 开发新功能或较大改动前，先提 issue 讨论方案。
- PR 合并前须签署 CLA，CLA Assistant 会在 PR 评论中自动发布签署链接。

仓库根目录的 [`AGENTS.md`](https://github.com/ArcReel/ArcReel/blob/main/AGENTS.md)（`CLAUDE.md` 指向同一文件）是 coding Agent 的入口，包含闸门命令、测试选域与文档规范。本文汇总贡献者需要了解的开发环境、测试与发版约定。

## 本地开发环境

前置要求：Python 3.14+、Node.js 26.14.0+、`uv`、`pnpm`（`ffmpeg` 随 Python 依赖 `imageio-ffmpeg` 安装）。支持 Linux、macOS 与 Windows（生产部署推荐 Linux、WSL2 或 Docker）。

在 Windows 上使用 Claude Code 时，若符号链接被检出为普通文件，请先在 Windows 设置中启用开发人员模式，再用 Git for Windows 克隆到 NTFS 本地目录：

```powershell
git clone -c core.symlinks=true https://github.com/ArcReel/ArcReel.git ArcReel-links
cd ArcReel-links
(Get-Item CLAUDE.md).LinkType  # 应返回 SymbolicLink
```

安装依赖并启动本地服务：

```bash
# 安装后端与前端依赖
uv sync
cd frontend && pnpm install && cd ..

# 安装 pre-commit 钩子（ruff / eslint / actionlint / zizmor）
uv run --project .github/hooks --locked pre-commit install

# 初始化数据库
uv run alembic upgrade head

# 启动后端（终端 1）
# 必须用 --reload-dir 限定监视目录，避免扫描 node_modules / .venv / .git 导致高 CPU 占用
uv run uvicorn server.app:app --reload --reload-dir server --reload-dir lib --port 1241

# Windows 原生环境请去掉 --reload，改代码后手动重启后端：
# uvicorn 启用 --reload 时在 Windows 上会改用不支持子进程的事件循环，导致内置 Agent 无法拉起子进程
uv run uvicorn server.app:app --port 1241

# 启动前端（终端 2），访问 http://localhost:5173
cd frontend && pnpm dev
```

使用独立 git worktree 并行开发时，切勿让多个后端实例共用主检出的默认 `projects/` 数据根，以免共享 SQLite 文件引发锁冲突或迁移冲突。如需在 worktree 调试真实项目，请停止原实例，复制一份独占数据目录并通过 `ARCREEL_DATA_DIR` 指定。

### 文档站

文档站位于 `website/`，使用独立的 `pnpm` lockfile，Node.js 版本固定在 `website/.node-version`。

```bash
cd website
pnpm install --frozen-lockfile
pnpm start                 # 本地预览（自动同步根目录 CONTRIBUTING.md）
pnpm check                 # 类型、格式、翻译同步与站点一致性检查
pnpm build                 # 构建中英文站点并校验链接和锚点
```

站内搜索仅在构建产物中可用，构建后运行 `pnpm serve` 预览。

### 桌面端打包

仅需安装使用时，直接从 [GitHub Releases](https://github.com/ArcReel/ArcReel/releases/latest) 下载预构建安装包，无需自行打包。

桌面端位于 `desktop/`，支持 Windows（x64）与 macOS（Apple Silicon，`arm64`）。打包时必须在目标操作系统和架构上本机执行，不支持跨平台打包，因为内置运行环境会按当前系统拉取独立 Python、原生依赖 wheel 与独立版 Pi。

在仓库根目录执行以下命令（前置工具为 Node.js 26.14.0+、`pnpm` 与 `uv`）：

```bash
# 1. 安装前端与桌面端依赖
pnpm --dir frontend install --frozen-lockfile
pnpm --dir desktop install --frozen-lockfile

# 2. 构建前端并组装内置运行环境（输出到 desktop/staging/runtime）
pnpm --dir desktop package:runtime

# 3. 打包桌面安装包（输出到 desktop/dist/）
pnpm --dir desktop package
```

`package:runtime` 会从 GitHub 下载固定版本的 `python-build-standalone` 与独立版 Pi 归档并缓存到 `desktop/.cache/downloads`。受限网络环境下可提前下载这两个归档，先构建前端再直接组装运行环境（其余 Python、pnpm、uv 与 Electron 打包依赖仍需网络或本地缓存）：

```bash
pnpm --dir frontend build
uv run --no-project --python 3.14 python desktop/scripts/bundle_runtime.py \
  --out-dir desktop/staging/runtime --include-frontend \
  --pbs-archive <pbs 归档路径> --pi-archive <pi 归档路径>
```

打包产物与签名行为：

- **Windows（x64）**：输出 `desktop/dist/ArcReel-<版本>-x64-setup.exe`（NSIS 安装包，默认未签名）。
- **macOS（Apple Silicon，`arm64`）**：输出 `desktop/dist/ArcReel-<版本>-arm64.dmg` 与 `ArcReel-<版本>-arm64-mac.zip`。未设置 `MACOS_IDENTITY` 时默认配置为 ad-hoc 签名，未配置 Apple 公证环境变量时不执行公证。

打包完成后运行以下校验命令：

```bash
pnpm --dir desktop verify:packaged
pnpm --dir desktop smoke:packaged
# macOS 验证 DMG：pnpm --dir desktop smoke:packaged --dmg
```

Windows 上如需连同 NSIS 安装流程一起冒烟验证，请在未安装 ArcReel 的独立测试环境运行 `pnpm --dir desktop smoke:packaged --installer`。该模式会执行真实的当前用户静默安装与卸载，可能卸载本机已有的 ArcReel 安装。

## 测试

开发时运行 `uv run python scripts/gate.py --changed`，push 前追加 `--full` 完整校验受影响域。后端增量快检通过共享的 `testmon` 种子缓存（默认 `~/.cache/arcreel/testmon-seeds/`，可用 `ARCREEL_TESTMON_SEED_DIR` 覆盖）加速，新 worktree 会自动复用最近父提交基线。选域规则与测试命令见 [`docs/agents/testing.md`](https://github.com/ArcReel/ArcReel/blob/main/docs/agents/testing.md)。

PR 与 `main` 推送按改动域触发 CI 检查。改动前端或后端时，`e2e-live` 为必过作业。Nightly 与每周巡检会运行全量实机用例、容器健康检查与数据库兼容矩阵。

### 前端全栈实机测试

`frontend/e2e/live/` 是 Playwright 全栈实机测试套件，会拉起隔离后端与前端构建验证跨层主流程：

```bash
cd frontend
pnpm exec playwright install chromium
pnpm e2e:live
```

常用变量：`E2E_WORKERS` 调整并行数（本地默认 3，CI 默认 2）；`E2E_PORT` 以单 worker 固定端口运行；并行执行多份套件时用 `E2E_OUTPUT_DIR` 区分输出目录（默认 `frontend/test-results`）。手工核验界面与交互时，可用 `scripts/local_instance.py start` 拉起隔离实例，并在 PR 中附上截图或录屏。

## 依赖管理

新增或升级前后端依赖的步骤见 [`docs/agents/dependencies.md`](https://github.com/ArcReel/ArcReel/blob/main/docs/agents/dependencies.md)。

## 文档维护

[文档站](https://docs.arc-reel.com/)发布 `website/docs/`（中文）与 `website/i18n/en/`（英文）。根目录的 `CONTRIBUTING.md` 会在本地预览和构建时通过 `website/scripts/sync-contributing.mjs` 自动同步到 `website/docs/dev/contributing.md`。修改公开文档、README、贡献指南或站点界面文案时，请在同一个 PR 中同步更新中英文并跑通 `pnpm --dir website check`。

### 各页职责

- **README**：介绍 ArcReel 用途、公开示例与最短启动路径。
- **用户指南（`guide/`）**：面向创作者的入门教程与功能操作指南。
- **运维文档（`ops/`）**：面向管理员的部署、远程访问、备份升级、对象存储与数据库迁移。
- **开发文档（`dev/`）**：面向贡献者的本地环境、架构边界与扩展入口，配合 `GLOSSARY.md` 与 `docs/adr/` 查阅。

### 写作约定

改动用户可见行为时，在同一个 PR 中同步更新文档。文档站页面（`CONTRIBUTING.md` 除外）的 H1 至 H4 标题统一附加 `{#kebab-case-id}` 锚点，确保中英文锚点完全一致。改动 `CONTRIBUTING.md` 的标题时，须同步更新 `website/scripts/sync-contributing.mjs` 的 `ANCHORS` 映射。

发布截图、视频和示例前，务必清除凭据、内网地址、个人信息和私有项目内容，并确认所用素材均已获得公开授权。

## 工作流程

### 分支策略（trunk-based）

`main` 是唯一长期分支。所有改动从最新 `main` 切短分支开发，经 PR 合并回 `main`，禁止直接 push 到 `main`。

### 分支命名约定

使用 `<type>/<slug>` 格式，其中 `slug` 用小写字母和短横线：

- `feat/`：新功能（如 `feat/reference-video-backend`）
- `fix/`：Bug 修复（如 `fix/queue-lease-timeout`）
- `refactor/`：重构（如 `refactor/session-actor`）
- `docs/`：文档变更（如 `docs/ops-guides`）
- `chore/`：构建、工具或清理（如 `chore/freeze-versions`）
- `ci/`：CI 配置（如 `ci/testing-discipline`）
- `test/`：仅测试改动

### 短分支寿命

分支从创建到合并不超过 3 天。较大改动请拆分为可独立验证的小 PR，或及时 rebase 到最新 `main`。

### Squash merge

PR 统一通过 GitHub 的 **Squash and merge** 压缩为单个 commit 合入 `main`，PR 标题须符合下文的提交规范。

## 提交规范

提交信息与 PR 标题遵循 [Conventional Commits](https://www.conventionalcommits.org/)：`type(scope): 摘要`（`scope` 可省略）。PR 标题会直接进入 changelog，请用产品术语描述用户可感知的变化，不要堆砌内部类名或状态码。

```text
feat(grid): 支持 12 宫格分镜预览
fix(queue): 修复任务租约超时后未归还的问题
docs: 拆分远程访问与对象存储运维文档
chore: 升级前端构建依赖
```

**本仓库不使用破坏性变更标记**：前后端同仓一体发布，API 不做跨版本兼容承诺。接口调整按 `feat`、`fix` 或 `refactor` 正常分类，**不要**在 `type` 后添加 `!`，也**不要**在正文或 footer 中写入 `BREAKING CHANGE:`，否则会触发不必要的 major 版本号跃迁。

## 发版流程

`main` 为 1.x 开发主干。0.x 紧急修复提交到维护分支 `release/0.40`。`main` 上的发布工作流仅在当前标签为仓库最高稳定版本时更新 Docker 的 `latest` 标签并同步公开技能镜像 `ArcReel/skills`；在 `release/0.40` 发布 0.x 补丁前，须先将 `scripts/is-latest-stable.sh` 与 `docker-release.yml` 中的 `version_guard` 逻辑移植到维护分支，避免旧版本覆盖 `latest`。

版本号与 `CHANGELOG.md` 由 [release-please](https://github.com/googleapis/release-please) 自动维护（配置见 `.release-please-config.json` 与 `.github/workflows/release-please.yml`），**贡献者不要手动修改 `pyproject.toml` 或 `frontend/package.json` 中的版本号**。

### 发布自动化步骤

1. PR 以 squash merge 合入 `main`。
2. `release-please` 创建或更新 `chore(main): release X.Y.Z` Release PR，同步更新版本号与 `CHANGELOG.md`。
3. Release PR 上的工作流自动运行 `uv lock --upgrade-package arcreel-catalog-data`，锁定最新官方模型目录并校验其内置供应商集合与 `BUILTIN_PROVIDER_ENDPOINTS` 完全一致，校验通过后自动提交 `uv.lock`。
4. 合并 Release PR 后，工作流自动创建 `vX.Y.Z` 标签、发布 GitHub Release，并运行 `scripts/format_release_notes.py` 整理桌面版下载表与发布说明。

### commit type 与版本步进

| commit type | 版本步进 | changelog |
| --- | --- | --- |
| `feat` | minor | 新功能 |
| `fix` | patch | Bug 修复 |
| `perf` / `revert` | patch | 性能或回退 |
| `chore` / `ci` / `build` / `test` / `style` / `refactor` / `docs` | 不步进 | 隐藏 |

如需对特定已发布标签手动同步公开技能镜像（将 `<tag>` 替换为目标标签，注意会跳过最高版本检查）：

```bash
gh workflow run sync-public-skills.yml --ref <tag>
```
