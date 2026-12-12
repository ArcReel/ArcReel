---
trigger: glob
globs: "lib/**, server/**, scripts/**, alembic/**, packages/**"
paths: "lib/**, server/**, scripts/**, alembic/**, packages/**"
---

# 后端

改动超时、取消、线程落盘或供应商返回后的落账逻辑时，按[取消与中断的来源](../../website/docs/dev/architecture.md#cancellation-sources)区分任务取消和等待中断。
