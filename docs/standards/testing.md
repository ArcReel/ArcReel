---
paths:
  - "tests/**"
  - "packages/*/tests/**"
  - "frontend/src/**/*.test.*"
  - "frontend/src/test/**"
  - "frontend/src/__mocks__/**"
  - "frontend/e2e/**"
  - "frontend/playwright.config.ts"
  - "frontend/vitest.config.ts"
  - "scripts/e2e_record_backend.py"
  - "scripts/local_instance.py"
---

# 测试

结构类机械规则由 `scripts/audit_tests.py --check` 强制校验；新增或审计测试同时遵循 `tdd` 与 `test-audit` 写入门禁。本文件只收录静态检查无法判定的规范。

### 按真实风险选最低成本的公开边界与档位，隔离外部依赖

- **边界与档位**：纯计算与状态转换放 `unit`（仅内存与 `tmp_path`，可只读仓库已提交文件，禁止真实 DB、子进程与非回环网络）；真实 DB、文件系统与进程内路由协作放 `integration`（alembic 迁移每脚本一文件放 `tests/integration/lib/db/migrations/`）；布局、无障碍与录制契约用页面级浏览器套件（`frontend/e2e/regions/`、`probe/`）；跨层持久化、队列与 SSE 用全栈实机 E2E（`frontend/e2e/live/`）；真实外部服务放 `tests/e2e/`。用例必须支持独立单跑，不依赖前置用例的初始化副作用。
- **启动器隔离**：拉起本地真实后端（`e2e/live/backend.py`、`scripts/local_instance.py`、`scripts/e2e_record_backend.py`）必须在导入 `lib` 或拉起子进程前构造干净环境：独立临时 `ARCREEL_DATA_DIR`、`PYTHON_DOTENV_DISABLED=1`、`ARCREEL_SKIP_LEGACY_LOG_MIGRATION=1`、剥离父进程数据库与供应商密钥、启动后校验实际数据根一致，并带专属哨兵与进程身份核对防误杀。

### 替身只替换外部边界，每条用例保护独立可观察契约

- **替身纪律**：优先真实对象（SQLite、`tmp_path`）＞手写替身＞带 `spec` 的 Mock＞裸 Mock。Mock 只替换仓库外部边界（第三方 SDK、网络传输、子进程、时钟）或用于定向故障注入；出站 HTTP 用 `capture_http()` 在 transport 层拦截，FastAPI 依赖用 `app.dependency_overrides`，前端内部子组件默认真实渲染。需控制内部时钟/退避/外部客户端时使用带生产默认值的显式 seam 参数，不引入可变模块全局。
- **契约断言**：断言落在可观察产出与读取方状态上（可恢复删除与写入回滚用例须比对操作前后读取方看到的派生状态，如产物清单/资产图状态）。拒绝重复弱化、过度表征内部实现细节、setup 与断言失衡以及把替身调用断言藏进 helper 的负价值用例；删除负价值测试导致覆盖率下降可以放行。

### 录制替身与一致性检查必须源自真实生产代码，不手写白名单

- `frontend/e2e/fixtures/recorded/` 下的接口替身只由 `pnpm e2e:record` 对真实后端录制生成，不手写协议桩或手改录制文件；改动接口形状的后端 PR 同步重录。
- 校验「同类成员全部已登记/满足约束」的一致性测试必须从生产源码或运行时注册表自动发现成员，不手写 `PRODUCERS` 清单，也不从测试夹具反推成员列表。

### 异步等待锚定终态并经事件握手或时钟 seam 驱动，同步维护高危域不变量

- 等待、重试与超时一律经事件握手或时钟 seam 驱动，不靠真实时间 `sleep` 留余量，不引入自动重试（`pytest-rerunfailures` / CI retry）；异步过程等待必须锚定最后一步就绪信号（终态广播、出队事件、订阅生效、刷新结算），修正一处时排查同一过程的其他用例。
- 新增或修改高危域（迁移、计费落账、能力准入、回收站与并发恢复）核心规则时，在同一变更同步维护 `pytest.mark.invariant`（Hypothesis）或前端 `*.property.test.*`（fast-check）不变量测试，并在每条样例间独立初始化可变状态；有效反例固化为 `@example` 或最短动作序列回归。
