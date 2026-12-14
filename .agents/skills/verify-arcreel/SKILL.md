---
name: verify-arcreel
description: 在真实运行的 ArcReel 实例上核验交互、视觉与跨层改动并留证：用于 UI 或跨层验收项的实现自证、本地 QA 全量与复验（浅色/深色双主题多视口矩阵），以及部署实例冒烟。
---

# 真机验证 ArcReel

本技能从用户入口驱动真实的 ArcReel 实例，并留下可复核的证据。本地验证分五个阶段：Launch → Doctor → Drive → Evidence → Cleanup；随产品改动维护本技能的规则见「Maintain」一节。部署实例冒烟不走本地启动，按 [references/deployed-smoke.md](references/deployed-smoke.md) 执行，取证方式仍按本文第 4 节。

以下命令均在目标 worktree 的根目录运行。`$S` 指 `.agents/skills/verify-arcreel/scripts`。

| 脚本 | 用途 |
| --- | --- |
| `uv run python $S/instance.py launch｜doctor｜stop` | 启动隔离实例、体检、回收实例 |
| `node $S/drive.mjs --data-dir <D> [--evidence-dir <E>]` | 开跑前 Doctor 门禁、种子主路径、双主题视口矩阵、窄窗探针、取证、分级报告与退出码 |
| `node $S/selftest.mjs` | 用合成页面与对抗用例校验探针（对比度、控件常态与焦点、可操作性、泄漏）和发现项分级 |

`probes.mjs` 是探针实现，`verdict.mjs` 是基线谓词、覆盖度与退出码；两者被 `drive.mjs` 与 `selftest.mjs` 共用。

## 1. Launch

```bash
S=.agents/skills/verify-arcreel/scripts
uv run python $S/instance.py launch            # 需要登录态时加 --auth；复用已构建的 frontend/dist 时加 --skip-build
```

`launch` 构建 `frontend/dist`，并写入构建戳 `frontend/dist/.verify-arcreel-build.json`（`repo_root`、HEAD、前端输入指纹、`index.html` 哈希；指纹覆盖 `frontend/src/**`、`frontend/public/**`、`index.html`、`package.json`、`pnpm-lock.yaml`、`vite.config.*`、`tsconfig*.json`）。`--skip-build` 只接受构建戳与当前仓库、当前前端输入一致的 dist，否则在启动进程之前报错，此时去掉 `--skip-build` 重新构建。

随后在新建的临时数据根上启动后端，同一回环端口同时提供前端与 API。启动时注入当前 HEAD 作为 `/health` 的 commit，剥离父进程中的数据库与供应商凭据，等待 `/health` 就绪，并确认 SQLite 的 `alembic_version` 等于 Alembic head。进程拉起之后的任一步骤失败（含迁移未到 head），`launch` 都会终止整棵进程树、回收数据根后再报错。

完成判据：`launch` 退出码为 0。保存输出中的 `data_dir`、`base_url` 与 `log_file`。启动失败时按 [references/local-run.md](references/local-run.md) 排障。

## 2. Doctor

```bash
uv run python $S/instance.py doctor --data-dir <D>            # 认证实例加 --password <P>
```

`doctor` 分两段执行，全部通过时退出码为 0。第一段只做本地核对，任一项失败即中止（输出 `aborted_before_http: true`），不向实例发送任何请求，也不会把密码发给 `/auth/token`：

| 检查 | 通过条件 |
| --- | --- |
| `state` | `<D>` 即 `instance.json` 记录的规范数据根，哨兵 `.arcreel-local-instance` 与 `verify-arcreel.json` 都在 `<D>` 中，且 sidecar 记录的 pid、进程创建时间、数据根与状态文件一致（拷贝来的状态文件会被拒绝） |
| `repo_root` | 实例由当前仓库（当前 worktree）launch |
| `endpoint_local` | `base_url` 是 IPv4 回环地址，且端口与状态文件记录的端口相同 |
| `process_alive` | 状态文件记录的 pid 存活，且进程创建时间一致 |
| `port_owner` | 监听端口的只有该进程或其子进程 |
| `data_isolation` | 进程的 `ARCREEL_DATA_DIR` 等于 `<D>/data`，哨兵存在，没有 `DATABASE_URL`，且不在任何 worktree 的 `projects/` 或用户配置的数据根下 |

第二段访问实例：

| 检查 | 通过条件 |
| --- | --- |
| `health_commit` | `/health` 的 commit、launch 时的 HEAD 与当前 HEAD 三者相同 |
| `source_unchanged` | 自 launch 以来，`frontend/src`、`frontend/index.html`、`server`、`lib`、`alembic` 的内容没有改动（含未跟踪文件，路径可含非 ASCII 字符） |
| `db_migrations` | 数据库的 revision 等于 Alembic head |
| `auth_state` | `/api/v1/auth/status` 与 launch 参数一致。认证实例上，匿名请求返回 401，登录后返回 200 |
| `frontend_served` | 返回的 HTML 引用当前 `frontend/dist` 的入口包，构建戳与 launch 时记录的相同，且与当前仓库和前端输入一致 |

Doctor 不修改项目数据。在无认证实例上它只发只读请求；在 `--auth` 实例上，`auth_state` 会调用一次 `/api/v1/auth/token`，签发一个 JWT 并在登录日志中留下一条记录，此外不写入任何数据。

以下时机必须运行 Doctor：第一次驱动前、任何驱动失败后、实例出现意外表现时。`drive.mjs` 在开跑前和每个失败的格或阶段之后都会自动运行 Doctor。Doctor 失败时不驱动该实例。如果失败的是 `health_commit`、`source_unchanged` 或 `frontend_served`，先执行 stop，再重新 launch。

## 3. Drive

```bash
node $S/drive.mjs --data-dir <D> --evidence-dir <E>            # 认证实例加 --password <P>
```

`drive.mjs` 先运行一次 Doctor 作为门禁，未通过则不打开浏览器。之后用 Playwright（Chromium，`zh-CN`，`reducedMotion: reduce`，`deviceScaleFactor: 1`）按 [features/](features/README.md) 地图驱动真实入口，依次执行：

1. **种子主路径**（1440×900，浅色）：打开大厅，度量首次引导浮层后点「跳过」，经两步向导新建项目（断言标题框获得初始焦点），新建一集并填写原文。然后刷新页面，回读标题和原文，并核对 `project.json` 与 `source/episode_1.txt` 的落盘内容。
2. **主题持久化**：在「设置 → 外观」通过「主题」单选组切换到浅色或深色，刷新后确认 `.dark` 类与 `localStorage` 均保持不变。
3. **视觉矩阵**：浅色和深色两种主题，分别跑 `1280×800`、`1440×900`、`1920×1080`、`2560×1440` 四个桌面档和 `3840×2160` 4K 抽检。每格使用全新的浏览器上下文，依次走查大厅、新建项目向导（取消后项目数不变）、项目概览、「添加一集」菜单、新建一集弹窗、分集页，共 6 屏。每屏先截图并度量常态，最后做键盘焦点探针。
4. **窄窗探针**（`1024×768`，两种主题）：只检查 `<1280` 侧栏折叠断点是否仍可操作，包括自动折叠、展开、导航与主操作可点、无横向溢出。美学判定以桌面档为准。

常用参数：`--themes light`、`--viewports 1440x900`、`--no-narrow`，以及 `--project <项目名>`（复用已有种子项目，跳过种子主路径；只能用于已跑过种子的同一数据根，新数据根上首次引导未跳过，浮层会让后续阶段失败）。主题须为 `light`/`dark` 的非空子集，视口须为非空的 `<宽>x<高>` 列表，否则以退出码 2 结束。全量 QA 使用默认矩阵；报告的 `matrix.full` 标明本次是否为全量矩阵。

某个格或阶段驱动失败时，`drive.mjs` 立即复检 Doctor：实例仍健康则继续后续格，该格记为未覆盖；复检失败则中止剩余矩阵。

**改动专属验收项**不在矩阵内。用 Playwright、agent-browser 或 ego-browser 驱动同一个实例：入口与选择器按 `features/` 对应文件编写；写入类操作必须在刷新或新上下文中回读。只有纯接口的验收项，才用 `curl -i` 加登录会话验证。

完成判据：每条待验项都在真实入口完成操作并回读；`drive.mjs` 已生成 `report.json` 和 `summary.md`。

## 4. Evidence

`--evidence-dir` 是证据根目录，须位于数据根之外，且不能是仓库内会被 git 跟踪的路径（被忽略的 `.afk/` 可以使用）；`drive.mjs` 会在创建目录前拒绝不符合要求的路径。每次运行都在证据根下新建独占子目录 `run-<时间戳>-<目标 commit 前 12 位>`，复验不会和旧截图混在一起。默认证据根为 `$TMPDIR/verify-arcreel-evidence`。QA 流程传入 qa-verifier 指定的证据根，并以 `drive.mjs` 输出的 `evidence_dir` 为本次证据。目录结构如下：

- `summary.md`：结论、退出码、阻断与基线计数、覆盖度，每个「主题 × 视口 × 页面」一行指标表，附窄窗探针、阻断与基线分类、Doctor 记录。
- `report.json`：`status`、`exit_code`、`blocking_count`、`baseline_count`、`coverage_complete`、`coverage`（请求与缺失的单元）、`target_commit`、`matrix`、`doctor`、种子步骤与回读、主题持久化、矩阵指标、`disabled_ctas`，以及分开列出的 `blocking` 与 `baseline` 发现项。
- `seed/`（含引导浮层的 `onboarding.png|.json`）、`theme/`、`<theme>/<WxH>/<screen>.png|.json`：每屏的视口截图与原始度量（含焦点探针结果）。

每屏判定的指标、阈值、基线观察与退出码见 [references/evidence.md](references/evidence.md)。证据须满足：

- 证据从真实用户入口产生，同时记录操作和操作后的状态；写入操作附刷新回读与落盘核对。
- 退出码 0 表示请求的矩阵全部覆盖且没有阻断发现项。已知基线观察按 `verdict.mjs` 中的精确谓词（kind、位置、明细逐项匹配）单列，不计入阻断。基线以外的发现项一律判定为缺陷，或在补入基线时写明理由并同步 [基线观察](references/evidence.md#当前基线观察)。不要通过加白名单、放宽谓词或调整阈值让报告变绿。
- 视觉、排版、黑话泄漏属于体验缺陷，必须给出结论。只有前置条件不可达时（例如视频上的玻璃浮层需要真实生成的视频），才记为「无法验证」，并写明缺失的前置条件与尝试过的路线。
- 部署实例的地址、账号、凭据落盘前先脱敏，不写入仓库跟踪文件或公开评论。

完成判据：每条待验项都有预期、实得与证据路径；每个发现项都有判定。

## 5. Cleanup

```bash
uv run python $S/instance.py stop --data-dir <D>      # 排障需要保留日志时加 --keep-data-dir
```

`stop` 先核对身份：`<D>` 必须是 `instance.json` 记录的规范数据根，哨兵与 `verify-arcreel.json` 都在其中且指向同一进程，否则拒绝，不终止任何进程、不删除任何目录。核对通过后，先快照并终止整棵后端进程树（超时强杀），再确认端口已释放，最后回收带哨兵的数据根。之后关闭自启的浏览器会话，并重新确认证据目录仍然存在。

完成判据：`stop` 输出中 `port_free: true`、`orphans: []`；再次运行 `doctor` 返回非零；证据目录完整。

## Maintain

本技能和 `features/` 是创作者主路径的核验来源。以下文件变化时，在同一变更中同步更新本技能，并重新运行 `selftest.mjs` 与完整矩阵：

| 改动面 | 同步内容 |
| --- | --- |
| 启动与环境：`scripts/local_instance.py`、`server/app.py` 的 lifespan 与 `/health`、`lib/infra/app_data_dir.py`、Alembic 配置 | `instance.py` 的 launch 与 doctor 检查 |
| 前端构建输入：`frontend/vite.config.*`、`package.json`、新增的构建输入目录 | `instance.py` 的 `FRONTEND_INPUTS` |
| 认证：`server/auth.py`、`server/routers/auth.py`、`frontend/src/utils/auth.ts` 的 token 键 | doctor 的 `auth_state`、`drive.mjs` 的登录注入 |
| 路由：`frontend/src/app-routes.ts`、`frontend/src/router.tsx` | `drive.mjs` 的 `screens()` 路径与 `features/` 中的入口 |
| 外壳与断点：`GlobalHeader`、`StudioLayout`、`workspace-layout.ts`（`80rem`）、首次引导与其锚点 | 首屏主画面与 CTA 的选择器、窄窗探针、[主题与外壳](features/theme-and-shell.md) |
| 主题：`frontend/src/theme.ts`（`arcreel_theme`、`.dark`） | 主题注入与主题持久化检查 |
| 主路径文案：`frontend/src/i18n/zh/` 中向导、分集、侧栏、主题的按钮与标签 | 全部 `getByRole` 名称 |
| 布局探针：`frontend/e2e/support/layout-probe.ts` 的 `inspectLayout` | `drive.mjs` 直接 import 该函数，签名变化时同步调整 |
| 以上任一项，或主路径页面的视觉改动 | 重跑完整矩阵，更新 [基线观察](references/evidence.md#当前基线观察) 表与 `verdict.mjs` 的谓词 |

定期审计按 `maintain-verification-skill` 执行：逐个特性对照源码检查文档漂移，再用一次真实运行覆盖全部特性。发现产品缺陷时报告给用户，不要通过改文档掩盖。新增面向用户的主路径时，在 `features/` 中补充对应特性文件，并在 `drive.mjs` 中补充屏幕定义。
