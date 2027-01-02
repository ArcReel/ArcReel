# 运行测试

开发期间运行 `uv run python scripts/gate.py --changed [BASE]`（也可用 `--base <REF>` 显式指定对比基线，默认 `origin/main`）按相对共同祖先的改动选域快检；push 前运行 `uv run python scripts/gate.py --changed --full`。各域的触发路径与执行步骤通过 `uv run python scripts/gate.py --list` 查看。门禁先完成所有命中域的静态检查，再为全量后端测试、全量前端测试和 `e2e-live` 的 Playwright 步骤申请跨 worktree 的机器锁；多 worktree 并行时可传 `--no-wait`（锁被占用时立即退出）或 `--lock-timeout <秒>` 限制等锁时长，避免长时间阻塞。

运行 `scripts/gate.py` 前，先对改动文件执行本地格式化与静态检查，避免因格式或类型告警反复重跑完整门禁：Python 改动执行 `uv run ruff format <改动文件>` 与 `uv run ty check --error-on-warning`；前端改动执行 `pnpm --dir frontend lint:fix` 与 `pnpm --dir frontend typecheck`（完整前端静态检查为 `pnpm --dir frontend check:static`）。

本地门禁按域缓存通过结果。默认快检发现当前提交的所有命中域均已完整通过，且有新的工作区改动时，只检查相对该提交的增量，包含暂存、未暂存与未跟踪文件。只有快检记录、证据不全或存在未知路径时，仍从 `origin/main` 的共同祖先选测。显式指定基线、点名域、`--full`、`--no-cache` 和 CI 不自动调整基线。

排队的完整后端、前端和实机检查拿到机器锁后，会再次查找相同输入的通过记录。如果另一份门禁刚刚通过，并且当前输入仍与排队前一致，就复用它的结果。排队期间输入发生变化、上一份检查失败或使用 `--no-cache` 时仍运行检查。实机构建和浏览器测试共用一次锁，避免其他门禁在测试期间重写 `frontend/dist`。

实机服务独立于 pytest 启动。仅修改 `tests/*/test_*.py` 时仍检查后端，若其余输入未变，可复用上次完整实机结果。单纯暂存已检查的改动不会导致同一套测试重跑。工作流检查依赖 Git 跟踪的文件列表，存在未跟踪的工作流输入时不复用该域。域内文件（含未暂存和未跟踪的非忽略文件）、依赖锁文件、门禁脚本及相关环境变量未变时，命中缓存的域跳过检查和排队。完整检查结果可供快检复用，仅运行定向检查的结果只能用于相同路径的快检。如果快检因共享改动而执行了某个域的全部静态检查和同一套完整测试，该域记录完整结果。推送前仍要运行 `--full`，补齐快检未运行的实机等检查。设置了非空 `CI` 或传入 `--no-cache` 时不读写通过结果。默认目录为 `~/.cache/arcreel/gate-pass-cache/`，可用 `ARCREEL_GATE_CACHE_DIR` 覆盖，最多保留 128 份。

命中域的非重型步骤（独立静态检查以及 `market-core`、`catalog-core`、`desktop` 的测试）并行运行（仅 `workflows` 内的 pre-commit 钩子同域串行）；任一项失败都不会进入后续后端、前端与 `e2e-live` 的重型测试阶段。本地完整后端套件在至少 8 个可用逻辑核上使用 6 个 worker，其余环境使用 4 个。按文件收集顺序运行，避免耗时长但用例数少的迁移测试集中在最后。

后端与前端的快检均运行各自域的完整静态检查（Python 含 `ruff`、`ty`、`lint-imports`、`deptry`；前端含 `tsc`、`oxlint --type-aware`、`knip`、`depcruise`），避免单文件裁剪漏掉调用方类型错误或未使用导出。测试阶段按改动收敛：普通 Python 源码走 `testmon`，显式改动测试文件单独跑；前端 Vitest 关联测试最多用 3 个 worker，显式改动测试文件单独跑。共享入口、删除文件、配置改动和未知路径回退完整测试套件。推送前的完整闸门另补齐实机等未运行域。

快检仅在改动 `frontend/e2e/`、`frontend/playwright.config.ts` 或未知路径时运行实机用例。若实机触发文件都是现有的 `frontend/e2e/live/*.spec.ts`，只跑这些文件。若触发前端域的也只有这些文件，快检保留前端静态检查，跳过 Vitest。`--full` 命中前后端任一域或显式点名 `e2e-live` 时运行全部实机用例。

## 判断是否需要补测

用 [test-audit](../../.agents/skills/test-audit/SKILL.md) 核对现有用例能否保护本次新增或修改的行为。覆盖充分时，运行相关用例即可。审查时要求补测，应指出现有用例会漏掉的具体回归。

在负责业务规则的层完整验证，其他层只验证各自的独立契约。仅输入和预期不同的场景优先扩展已有用例。若合并后难以看清操作步骤或定位失败，就分开写。

从[创作者旅程测试](test-journeys.md)查找现有保护和缺口。审查增删测试时，回答四个问题。

1. 用户会看到什么错误，或哪条数据、计费、权限约束会被破坏？
2. 现有哪条测试能检出这个错误？对历史故障，优先用修复前后版本重放。
3. 哪一层能用最少依赖稳定复现？纯规则用单元测试，迁移与持久化比较独立入口的结果，跨界面操作用实机。
4. 能否扩展现有场景？合并或删除时，指出留下的断言。已拦住回归的用例要先证明替代用例能检出原错误。

测试只断言框架默认值、类型已经排除的输入、内部调用次数或废弃界面仍未出现时，先查清它曾保护的行为。权限拒绝、重复扣费、敏感数据外泄等负向契约必须保留。差分测试要有独立预期或真实的另一条实现路径，两个入口共用的错误需要金样本或业务断言来发现。

## 反馈时间与每月审查

用同一台机器、同一组改动路径和相同的缓存状态比较。分别记录开发快检、推送前完整闸门和 PR 全部工作流的等待时间。把冷启动、排队与缓存命中分列，完整闸门计入构建和申请锁的时间。普通改动的热启动目标为定向测试 P90 不超过 15 秒、快检 P90 不超过 30 秒。PR 首次运行的等待目标为 P50 不超过 5 分钟、P90 不超过 8 分钟。超过目标时优先查最后结束的工作流、最慢作业和排队时间。

[每月测试报告](../../.github/workflows/test-health.yml)在每月 1 日汇总上一个 UTC 自然月，可手动指定月份。要评估合入后的第一个完整 30 天，留空 `month`，把 `through` 设为合入日之后第 30 个 UTC 日期，等该日结束后运行。比如 1 月 1 日合入，选择 1 月 31 日，统计 1 月 2 日至 31 日。

报告把首次检查分成有、无桌面冒烟两组，分别列出总量、可计时样本与等待分位数。桌面额外等待从最后一项其他工作流完成算起，桌面先结束记为零。只有桌面工作流的样本没有对照，单独排除在额外等待统计之外。报告另列出样本数、缺失数据、PR 等待分位数、慢作业、慢用例和重跑恢复记录。PR 的计时归档只保留用例标识、状态与耗时，保存 45 天。线上按时间顺序等距抽取最多 120 组已结束且未取消的 PR 检查，从最早的工作流创建时间量到最后一项作业完成。只计入每个工作流都有完成记录的样本，另列总量。先按同一运行的不同尝试核对失败步骤，结合日志和隔离重放区分产品回归、测试竞态和基础设施问题。测试步骤失败后重跑转绿的比例以有结论的 Tests 运行为分母，目标低于 1%。有重跑记录但缺少完整作业证据时，按报告给出的上下界判断。该比例会遗漏未重跑的失败，也可能包含环境故障。

每月先处理频繁误报、拖慢整条流水线或重复承担同一业务规则的测试。把已证实的回归写回对应旅程或领域用例，附能重放的最小输入。单次超时或一段时间内没有失败记录都不足以决定删除。

## 按任务选择验证入口

| 任务或改动面 | 验证入口与盲区说明 |
| --- | --- |
| 后端源码或单测 | 改测试传给 `uv run python -m pytest <文件>`；改源码跑 `uv run python -m pytest --testmon`。`.testmondata` 不跟踪子进程执行的代码，改动子进程入口需显式跑对应测试；传入 `::`、`-k`、`-m` 会关闭 testmon 筛选。 |
| 市场或目录子包 | 在 `packages/<子包>/` 下跑 `uv run python -m pytest`，再补跑主仓调用方；消息键变化另跑 `tests/unit/lib/i18n/`。 |
| 前端源码或组件测试 | 在 `frontend/` 下跑变更的测试文件或 `pnpm exec vitest related --run <源文件>`；改 TypeScript 源码补跑 `pnpm typecheck`。 |
| 文档站 | 触发 `website` 的改动仅涉及仍存在的站点 Markdown、MDX 或翻译锁时，快检运行 `pnpm --dir website check:docs`，检查译文、锚点和英文界面消息中的中文。其他情况、`--full` 或点名 `website` 时运行 `pnpm --dir website check`，包括界面翻译键检查。 |
| 跨层读写与任务流全栈实机（E2E） | 修改跨前后端的写入持久化、任务入队与收尾、脚本编辑与冲突处理、SSE 推送或项目迁移时，运行 `uv run python scripts/gate.py e2e-live`（单点调试可在 `frontend/` 下跑 `pnpm e2e:live <spec>`）。每个 worker 使用独立后端和自动分配的端口。失败时在 `frontend/test-results/` 查 `trace.zip`，CI 另归档 `e2e-live-diagnostics`。 |
| 真机交互与视觉验证 | 需要拉起隔离本地实例、用真实浏览器核验交互与视觉效果时，调用 [`verify-arcreel`](../../.agents/skills/verify-arcreel/SKILL.md)（通过 `uv run python scripts/local_instance.py start` 启动实例）。 |

本地运行 `pnpm e2e:live` 时，Playwright 在启动 worker 前构建一次前端。本地有至少 8 个可用逻辑核时使用 5 个 worker，其他本地环境、PR 和 Nightly 使用 3 个 worker，可通过 `E2E_WORKERS` 调整。单独设置 `E2E_PORT` 时改用单 worker 并固定普通后端端口，多个 worker 或认证后端始终自动分配端口。本地失败时保留 DOM 快照、网络记录和失败截图，省去逐帧截图和源码归档。排查交互时可传入 `--trace=on` 录制完整过程。CI 保留完整失败追踪。

`gate.py e2e-live` 先构建一次 `frontend/dist` 再以 `E2E_PREBUILT=1` 复用。PR 的 `e2e-live` 按用例分为两组并行，每个作业独立构建一次并复用产物。Nightly 和本地仍在一个作业内运行全部实机测试。

桌面端实机测试在构建前端后执行 `pnpm --dir desktop build` 和 `pnpm --dir desktop e2e`。8 核及以上的 macOS 默认按文件并行运行三个进程。其他环境、录像（`ARCREEL_DESKTOP_RECORD=1`）和原生窗口截图（`ARCREEL_DESKTOP_NATIVE_SCREENSHOTS=1`）保持串行。需要单进程调试时可加 `--workers=1`。桌面冒烟为 7-Zip 设置 1 级压缩，保留安装包、增量更新索引和安装后的检查。发布工作流仍使用默认压缩等级。

## 后端单元层边界

在仓库根目录运行 `uv run python -m pytest tests/unit -n 4 --dist loadfile --max-worker-restart=0 --blocking-guard-expect-all-exemptions`，可单独检查单元层及启动、关停路径上的阻塞豁免。推送前仍按改动域运行完整闸门。

`tests/unit/` 适合规则、计算和隔离后的协议测试。可以读仓库样本、在 `tmp_path` 写文件。单元层夹具会拦截 `subprocess.Popen` 和 SQLite 连接。Linux 和 macOS 同时拦截端口绑定。Windows 的 asyncio 内部依赖本地端口，端口边界由 Linux 单元作业检查。内存 SQLite、临时 Git 仓库、调用 FFmpeg 和占用本地端口的测试放进 `tests/integration/` 对应目录。只需核对 SDK 请求内容时，隔离与断言无关的宿主探测。检查实际编解码、数据库提交或进程退出时，保留真实协作。

## 属性测试与反例重放

后端不变量套件标记 `pytest.mark.invariant`，前端属性测试在仓库根目录运行 `pnpm --dir frontend exec vitest run .property.test`；随机深度探索分别设置 `HYPOTHESIS_PROFILE=nightly` 与 `FC_PROFILE=nightly`。

前端失败报告会输出收缩后的输入与完整重放命令。重放必须在同一提交和锁文件下从仓库根目录原样执行：保留 `FC_PROFILE`、`FC_SEED` 和 `FC_PATH`，命令模型还需保留 `FC_REPLAY_PATH`。确认回归后，将最小事件或动作序列连同业务断言固化为确定性用例，命令模型一并记录重放参数。每次生成或收缩都必须重建投影器，或重置任务 store 与刷新队列，防止跨样例残留状态。

## Nightly 不变量与旧包升级

在仓库根目录运行 `uv run python scripts/nightly_invariants.py backend`（或将末尾参数换为 `frontend`、`archives`）。`backend` 按 `invariant and not released_archive` 收集根仓不变量用例，并自动发现已在自身 `pyproject.toml` 的 `tool.pytest.ini_options.markers` 中登记 `invariant` 标记的 uv workspace 子包（子包加载 `tests.invariant_profiles` 即可共用相同的 Nightly 预算）；`frontend` 收集并逐个运行 `frontend/src/**/*.property.test.*`；`archives` 按 `released_archive` 标记运行旧发行版导出包升级用例。真实发行版导出包存放在 `tests/fixtures/released_archives/`，每个 ZIP 都会经过归档导入、升级及二次迁移稳定性检查，针对特定版本的回归断言同样标记 `released_archive`。

任一已登记套件收集到零条用例或存在跳过用例时，命令均会失败。Nightly 运行告警会链接到失败作业，对应的诊断产物保留完整测试日志。复现时需在同一提交下，从仓库根目录执行日志中的 `Replay:` 重放命令：Hypothesis 使用该次探索生成的 `--hypothesis-seed` 固定随机种子，fast-check 则按失败报告中收缩后的种子与路径重放。

## Worktree 与测试数据

已知受影响的测试时，先用 `uv run python -m pytest <测试文件>` 获得反馈。需要检查其他调用方时运行 `uv run python scripts/gate.py --changed`。普通后端源码由 testmon 根据执行记录选测，改过的测试文件另跑。已有索引时，本地至少 8 个可用逻辑核可用 4 个进程运行 testmon。环境变化时由 testmon 自行重新采集。定向测试没有实际执行用例时，门禁回退到完整套件。共享输入和推送前的检查范围不变。

- 新 worktree 在根目录执行 `uv sync`，在 `frontend/` 和 `website/` 各自执行 `pnpm install --frozen-lockfile`。新建 worktree 不会整拷 `projects/` 数据目录；自动化测试与 `scripts/local_instance.py` 均使用独立临时数据目录。若需在独立 worktree 中手工调试真实项目，先停止正在写入原目录的后端实例，复制一份独占的数据目录副本并通过 `ARCREEL_DATA_DIR` 指定，不可让多个实例直接共用主检出的默认数据根，以免共用 SQLite 文件并引发启动迁移冲突。
- `scripts/gate.py --changed` 在本地缺少 `.testmondata` 时优先复用当前 `merge-base` 的种子。未命中时，沿第一父提交链从近到远查找最近的种子（含 `merge-base` 在内最多 64 个提交）。找不到种子或无法读取 Git 历史时，回退到冷启动全量采集。
- 共享目录默认为 `~/.cache/arcreel/testmon-seeds/`，可用 `ARCREEL_TESTMON_SEED_DIR` 覆盖。种子文件名同时绑定 `merge-base` 提交与当前 Python 版本、`uv.lock` 指纹，避免跨依赖环境误用旧种子触发全量重采。普通 Python 源码触发的冷启动全量采集通过后，门禁通过 SQLite 在线备份和原子替换发布种子，保留最近 8 份。随同修改文档或普通前端源码不影响发布。`--full`、共享边界或配置与数据文件改动不发布种子。
- 根 [conftest](../../tests/conftest.py) 设置 `PYTHON_DOTENV_DISABLED=1`，测试环境无需空 `.env`。涉及 `local_port` 的用例需在允许绑定本地回环端口的环境运行。
- 进入真实应用 lifespan 的测试（包括以 `with TestClient(app)` 启动应用的 fixture）可显式依赖 `app_lifespan_stubs`，将官方目录同步、素材入库、远端素材维护和会话 MCP 回环替换为空任务。
- 模型目录测试使用 [catalog fixture](../../tests/fixtures/catalog.json)，按 fixture 日期判定关停等生命周期。用 [catalog_support](../../tests/catalog_support.py) 构造用例数据或切换日期；验证出厂快照本身用 [test_factory_snapshot](../../tests/integration/lib/catalog/test_factory_snapshot.py)。

## 事件循环阻塞

[阻塞守卫](../../tests/blocking_guard/__init__.py)记录 `lib/` 与 `server/` 异步调用链上的同步阻塞，报错列出最近业务函数和调用栈。即使阻塞发生在测试替身里，也按生产线程契约处理：优先用内存替身，确需落盘的替身把 I/O 放进 `asyncio.to_thread`。

[豁免清单](../../tests/blocking_guard/exemptions.toml)只收应用启动或关停时的一次性阻塞，每项附理由并由一条 `tests/unit` 用例触发。完整测试或 CI unit 作业会检查未触发的豁免；对应路径删改时同步移除失效条目。

## CI 分层与 Nightly 告警

普通 PR 和 `main` 推送按改动选择测试域。单独改动前端翻译或工作流类型时，运行前端检查与实机测试。Python 直接读取的示例模板和共享契约仍同时触发后端检查。

后端集成测试按文件轮流分到三个作业。普通后端检查将 PostgreSQL 16 的 `tests/integration/lib`（含迁移）和其余方言测试放在两个独立数据库上并行执行。两组都从空库升级到当前版本，领域层组还要检查重复升级、降级和再次升级。完整版本矩阵仍对每个版本运行全部方言测试。

前端或后端域变更（包括共享协议、Alembic 和项目迁移）必须通过 `e2e-live`。聚合检查 `ci-required` 逐项核对各域应跑作业，任何必跑作业被跳过都会失败。Nightly 每次运行全部实机用例，并将构建和实机作业结果纳入告警汇总。PR 的 `changes` 作业记录受测合并提交，摘要列出改动涉及的静态门禁文件。PR 压缩合并到 `main` 后，若未改动工作流或 CI 门禁，`main` 会核对该 PR 最近一次未取消的 `Tests` 运行。受测合并提交的两个父提交必须依次为推送前的 `main` 和 PR 头提交，且受测 Git 树必须与合并结果完全一致。只有该次运行和各受影响域的必跑作业、步骤都成功时才复用结果。证据缺失或任一条件不满足时，重新运行受影响域。

每周日 02:00 UTC、推送 `v*` 标签或手动运行 `weekly-full.yml` 时，Tests 工作流通过 `full: true` 运行全部域。`release-please--*` 发布 PR 自动使用同一范围。巡检包括容器健康检查、PostgreSQL 16、17、18、19 兼容测试和发布完整性检查。

新增每夜深度检查时，在 `nightly-full.yml` 定义作业并将其 ID 加入 `report.needs`。汇总作业读取每个直接依赖的 `result`，仅在全部成功时执行恢复流程。矩阵作业使用 `fail-fast: false`，失败时保留诊断。

Nightly 失败按运行编号创建或追加告警，并按失败作业给出产品断言、测试竞态、容量或基础设施的初步分类；确认问题后可另开 issue 或为告警添加 `bug` 等标签保留。Nightly 恢复通过后，自动关闭同一 Git 引用下仅带 `ci` 标签且保留原始标记的本次及更早告警。

## CI 挂起诊断

后端 CI 挂起或崩溃时查看「Hang and crash diagnostics」：从 controller 的 `.progress` 定位退出码或信号，再用 worker 的最后一条进展定位用例、收尾或关停阶段。`.stacks` 保存挂起和 `os._exit` 的转储，段错误需查测试 stderr，worker 无栈退出时核对内核 OOM 记录。本地复现设置 `ARCREEL_TEST_HANG_DUMP_DIR`，输出格式见 [hang_watchdog](../../tests/hang_watchdog.py)。
