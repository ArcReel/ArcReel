---
trigger: glob
globs: "tests/**, packages/*/tests/**, frontend/src/**/*.test.*, frontend/src/test/**, frontend/src/__mocks__/**, frontend/e2e/**, frontend/playwright.config.ts, frontend/vitest.config.ts, scripts/e2e_record_backend.py, scripts/local_instance.py"
paths: "tests/**, packages/*/tests/**, frontend/src/**/*.test.*, frontend/src/test/**, frontend/src/__mocks__/**, frontend/e2e/**, frontend/playwright.config.ts, frontend/vitest.config.ts, scripts/e2e_record_backend.py, scripts/local_instance.py"
---

# 测试

编写或审查测试时，先[判断是否需要补测](../../docs/agents/testing.md#判断是否需要补测)。涉及启动器隔离、录制替身或高危域不变量时，遵循[测试规范](../../docs/standards/testing.md)。
