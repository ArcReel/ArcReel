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

结构类机械规则由 `scripts/audit_tests.py --check` 守护，通用测试设计遵循 `tdd` 与 `test-audit`。本文件只收录静态检查无法判定的 ArcReel 专属契约。

### 本地真实后端启动器必须完全隔离数据根与父进程密钥

拉起本地真实后端（`frontend/e2e/live/backend.py`、`scripts/local_instance.py`、`scripts/e2e_record_backend.py`）须在导入 `lib` 或拉起子进程前构造干净环境：独立临时 `ARCREEL_DATA_DIR`、`PYTHON_DOTENV_DISABLED=1`、`ARCREEL_SKIP_LEGACY_LOG_MIGRATION=1`、剥离父进程数据库与供应商密钥，启动后校验实际数据根一致，并凭专属哨兵与进程身份核对防止误杀。

### 录制替身只由 pnpm e2e:record 对真实后端生成

`frontend/e2e/fixtures/recorded/` 下的接口替身只由 `pnpm e2e:record` 对真实后端录制生成，改动接口形状的后端 PR 同步重录并通过新鲜度检查，不手写协议桩或手改录制 JSON。

### 高危域核心规则同步维护属性不变量测试

新增或修改迁移、计费落账、能力准入、回收站与并发恢复的核心规则时，同变更同步维护 `pytest.mark.invariant`（Hypothesis）或前端 `*.property.test.*`（fast-check）不变量测试，每条样例独立初始化可变状态，有效反例固化为 `@example` 或最短动作序列回归。
