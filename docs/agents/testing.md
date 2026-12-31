# 运行测试

开发期间运行 `uv run python scripts/gate.py --changed [BASE]`（也可用 `--base <REF>` 显式指定对比基线，默认 `origin/main`）按相对共同祖先的改动选域快检；push 前运行 `uv run python scripts/gate.py --changed --full`。各域的触发路径与执行步骤通过 `uv run python scripts/gate.py --list` 查看。门禁先完成所有命中域的静态检查，再为全量后端测试、全量前端测试和 `e2e-live` 的 Playwright 步骤申请跨 worktree 的机器锁；多 worktree 并行时可传 `--no-wait`（锁被占用时立即退出）或 `--lock-timeout <秒>` 限制等锁时长，避免长时间阻塞。

运行 `scripts/gate.py` 前，先对改动文件执行本地格式化与静态检查，避免因格式或类型告警反复重跑完整门禁：Python 改动执行 `uv run ruff format <改动文件>` 与 `uv run basedpyright --warnings <改动文件>`；前端改动执行 `pnpm --dir frontend exec eslint --fix <改动文件>` 与 `pnpm --dir frontend typecheck`（完整前端静态检查为 `pnpm --dir frontend check:static`）。

本地门禁按域缓存通过结果。域内文件（含未暂存和未跟踪的非忽略文件）、依赖锁文件、门禁脚本及相关环境变量未变时，命中缓存的域跳过检查和排队。完整检查结果可供快检复用，快检结果仅适用于改动路径相同的快检。设置了非空 `CI` 或传入 `--no-cache` 时不读写通过结果。默认目录为 `~/.cache/arcreel/gate-pass-cache/`，可用 `ARCREEL_GATE_CACHE_DIR` 覆盖，最多保留 128 份。

快检仅在改动 `frontend/e2e/`、`frontend/playwright.config.ts` 或未知路径时运行实机用例。若实机触发文件都是现有的 `frontend/e2e/live/*.spec.ts`，只跑这些文件。若触发前端域的也只有这些文件，快检保留前端静态检查，跳过 Vitest。`--full` 命中前后端任一域或显式点名 `e2e-live` 时运行全部实机用例。

## 判断是否需要补测

用 [test-audit](../../.agents/skills/test-audit/SKILL.md) 核对现有用例能否保护本次新增或修改的行为。覆盖充分时，运行相关用例即可。审查时要求补测，应指出现有用例会漏掉的具体回归。

在负责业务规则的层完整验证，其他层只验证各自的独立契约。仅输入和预期不同的场景优先扩展已有用例。若合并后难以看清操作步骤或定位失败，就分开写。

## 按任务选择验证入口

| 任务或改动面 | 验证入口与盲区说明 |
| --- | --- |
| 后端源码或单测 | 改测试传给 `uv run python -m pytest <文件>`；改源码跑 `uv run python -m pytest --testmon`。`.testmondata` 不跟踪子进程执行的代码，改动子进程入口需显式跑对应测试；传入 `::`、`-k`、`-m` 会关闭 testmon 筛选。 |
| 市场或目录子包 | 在 `packages/<子包>/` 下跑 `uv run python -m pytest`，再补跑主仓调用方；消息键变化另跑 `tests/unit/lib/i18n/`。 |
| 前端源码或组件测试 | 在 `frontend/` 下跑变更的测试文件或 `pnpm exec vitest related --run <源文件>`；改 TypeScript 源码补跑 `pnpm typecheck`。 |
| 文档站 | 触发 `website` 的改动仅涉及仍存在的站点 Markdown、MDX 或翻译锁时，快检运行 `pnpm --dir website check:docs`，检查译文、锚点和英文界面消息中的中文。其他情况、`--full` 或点名 `website` 时运行 `pnpm --dir website check`，包括界面翻译键检查。 |
| 跨层读写与任务流全栈实机（E2E） | 修改跨前后端的写入持久化、任务入队与收尾、脚本编辑与冲突处理、SSE 推送或项目迁移时，运行 `uv run python scripts/gate.py e2e-live`（单点调试可在 `frontend/` 下跑 `pnpm e2e:live <spec>`）。每个 worker 使用独立后端和自动分配的端口。失败时在 `frontend/test-results/` 查 `trace.zip`，CI 另归档 `e2e-live-diagnostics`。 |
| 真机交互与视觉验证 | 需要拉起隔离本地实例、用真实浏览器核验交互与视觉效果时，调用 [`verify-arcreel`](../../.agents/skills/verify-arcreel/SKILL.md)（通过 `uv run python scripts/local_instance.py start` 启动实例）。 |

本地运行 `pnpm e2e:live` 时，Playwright 在启动 worker 前构建一次前端。本地、PR 和 Nightly 均使用 3 个 worker，可通过 `E2E_WORKERS` 调整。单独设置 `E2E_PORT` 时改用单 worker 并固定普通后端端口，多个 worker 或认证后端始终自动分配端口。

`gate.py e2e-live` 先构建一次 `frontend/dist` 再以 `E2E_PREBUILT=1` 复用。PR 和 Nightly 在 `e2e-live` 作业内构建并复用同一份产物。

桌面端实机测试在构建前端后执行 `pnpm --dir desktop build` 和 `pnpm --dir desktop e2e`。默认保留截图，需要录制视频时设置 `ARCREEL_DESKTOP_RECORD=1`。桌面冒烟检查用较低的压缩等级构建安装包，发布工作流仍使用默认等级。

## 属性测试与反例重放

后端不变量套件标记 `pytest.mark.invariant`，前端属性测试在仓库根目录运行 `pnpm --dir frontend exec vitest run .property.test`；随机深度探索分别设置 `HYPOTHESIS_PROFILE=nightly` 与 `FC_PROFILE=nightly`。

前端失败报告会输出收缩后的输入与完整重放命令。重放必须在同一提交和锁文件下从仓库根目录原样执行：保留 `FC_PROFILE`、`FC_SEED` 和 `FC_PATH`，命令模型还需保留 `FC_REPLAY_PATH`。确认回归后，将最小事件或动作序列连同业务断言固化为确定性用例，命令模型一并记录重放参数。每次生成或收缩都必须重建投影器，或重置任务 store 与刷新队列，防止跨样例残留状态。

## Nightly 不变量与旧包升级

在仓库根目录运行 `uv run python scripts/nightly_invariants.py backend`（或将末尾参数换为 `frontend`、`archives`）。`backend` 按 `invariant and not released_archive` 收集根仓不变量用例，并自动发现已在自身 `pyproject.toml` 的 `tool.pytest.ini_options.markers` 中登记 `invariant` 标记的 uv workspace 子包（子包加载 `tests.invariant_profiles` 即可共用相同的 Nightly 预算）；`frontend` 收集并逐个运行 `frontend/src/**/*.property.test.*`；`archives` 按 `released_archive` 标记运行旧发行版导出包升级用例。真实发行版导出包存放在 `tests/fixtures/released_archives/`，每个 ZIP 都会经过归档导入、升级及二次迁移稳定性检查，针对特定版本的回归断言同样标记 `released_archive`。

任一已登记套件收集到零条用例或存在跳过用例时，命令均会失败。Nightly 运行告警会链接到失败作业，对应的诊断产物保留完整测试日志。复现时需在同一提交下，从仓库根目录执行日志中的 `Replay:` 重放命令：Hypothesis 使用该次探索生成的 `--hypothesis-seed` 固定随机种子，fast-check 则按失败报告中收缩后的种子与路径重放。

## Worktree 与测试数据

- 新 worktree 在根目录执行 `uv sync`，在 `frontend/` 和 `website/` 各自执行 `pnpm install --frozen-lockfile`。新建 worktree 不会整拷 `projects/` 数据目录；自动化测试与 `scripts/local_instance.py` 均使用独立临时数据目录。若需在独立 worktree 中手工调试真实项目，先停止正在写入原目录的后端实例，复制一份独占的数据目录副本并通过 `ARCREEL_DATA_DIR` 指定，不可让多个实例直接共用主检出的默认数据根，以免共用 SQLite 文件并引发启动迁移冲突。
- `scripts/gate.py --changed` 在本地缺少 `.testmondata` 时优先复用当前 `merge-base` 的种子。未命中时，沿第一父提交链从近到远查找最近的种子（含 `merge-base` 在内最多 64 个提交）。找不到种子或无法读取 Git 历史时，回退到冷启动全量采集。
- 共享目录默认为 `~/.cache/arcreel/testmon-seeds/`，可用 `ARCREEL_TESTMON_SEED_DIR` 覆盖。普通 Python 源码触发的冷启动全量采集通过后，门禁通过 SQLite 在线备份和原子替换按 `merge-base` 发布种子，保留最近 8 份。随同修改文档或普通前端源码不影响发布。`--full`、共享边界或配置与数据文件改动不发布种子。
- 根 [conftest](../../tests/conftest.py) 设置 `PYTHON_DOTENV_DISABLED=1`，测试环境无需空 `.env`。涉及 `local_port` 的用例需在允许绑定本地回环端口的环境运行。
- 进入真实应用 lifespan 的测试（包括以 `with TestClient(app)` 启动应用的 fixture）可显式依赖 `app_lifespan_stubs`，将官方目录同步、素材入库、远端素材维护和会话 MCP 回环替换为空任务。
- 模型目录测试使用 [catalog fixture](../../tests/fixtures/catalog.json)，按 fixture 日期判定关停等生命周期。用 [catalog_support](../../tests/catalog_support.py) 构造用例数据或切换日期；验证出厂快照本身用 [test_factory_snapshot](../../tests/integration/lib/catalog/test_factory_snapshot.py)。

## 事件循环阻塞

[阻塞守卫](../../tests/blocking_guard/__init__.py)记录 `lib/` 与 `server/` 异步调用链上的同步阻塞，报错列出最近业务函数和调用栈。即使阻塞发生在测试替身里，也按生产线程契约处理：优先用内存替身，确需落盘的替身把 I/O 放进 `asyncio.to_thread`。

[豁免清单](../../tests/blocking_guard/exemptions.toml)只收应用启动或关停时的一次性阻塞，每项附理由并由一条 `tests/unit` 用例触发。完整测试或 CI unit 作业会检查未触发的豁免；对应路径删改时同步移除失效条目。

## CI 分层与 Nightly 告警

普通 PR 和 `main` 推送按改动选择测试域。后端集成测试按文件轮流分到三个作业。前端或后端域变更（包括共享协议、Alembic 和项目迁移）必须通过 `e2e-live`。聚合检查 `ci-required` 逐项核对各域应跑作业，任何必跑作业被跳过都会失败。Nightly 每次运行全部实机用例，并将构建和实机作业结果纳入告警汇总。PR 的 `changes` 作业记录受测合并提交，摘要列出改动涉及的静态门禁文件。PR 压缩合并到 `main` 后，若未改动工作流或 CI 门禁，`main` 会核对该 PR 最近一次未取消的 `Tests` 运行。受测合并提交的两个父提交必须依次为推送前的 `main` 和 PR 头提交，且受测 Git 树必须与合并结果完全一致。只有该次运行和各受影响域的必跑作业、步骤都成功时才复用结果。证据缺失或任一条件不满足时，重新运行受影响域。

每周日 02:00 UTC、推送 `v*` 标签或手动运行 `weekly-full.yml` 时，Tests 工作流通过 `full: true` 运行全部域。`release-please--*` 发布 PR 自动使用同一范围。巡检包括容器健康检查、PostgreSQL 16、17、18、19 兼容测试和发布完整性检查。

新增每夜深度检查时，在 `nightly-full.yml` 定义作业并将其 ID 加入 `report.needs`。汇总作业读取每个直接依赖的 `result`，仅在全部成功时执行恢复流程。矩阵作业使用 `fail-fast: false`，失败时保留诊断。

Nightly 失败按运行编号创建或追加告警，并按失败作业给出产品断言、测试竞态、容量或基础设施的初步分类；确认问题后可另开 issue 或为告警添加 `bug` 等标签保留。Nightly 恢复通过后，自动关闭同一 Git 引用下仅带 `ci` 标签且保留原始标记的本次及更早告警。

## CI 挂起诊断

后端 CI 挂起或崩溃时查看「Hang and crash diagnostics」：从 controller 的 `.progress` 定位退出码或信号，再用 worker 的最后一条进展定位用例、收尾或关停阶段。`.stacks` 保存挂起和 `os._exit` 的转储，段错误需查测试 stderr，worker 无栈退出时核对内核 OOM 记录。本地复现设置 `ARCREEL_TEST_HANG_DUMP_DIR`，输出格式见 [hang_watchdog](../../tests/hang_watchdog.py)。
