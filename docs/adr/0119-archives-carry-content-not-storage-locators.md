---
status: accepted
---

# 项目归档携带内容，不携带存储访问权

备份要能在另一台实例独立恢复。即使图片平时只在远端保存，归档也要带上所选范围内的实际内容，由目标实例重新决定如何保存。接受额外的下载与打包成本，避免泄露凭证，或让外来归档指挥目标实例读取任意存储对象。

## Consequences

只有与包内版本及内容相符、已经可用的供应商素材关联可以随包保留，使用时仍须核对[账号范围](0110-asset-library-binding-confirmed-by-credential-digest.md)。依赖原实例后台处理的入库任务不能随包接续。旧内容的处理见 [ADR 0098](0098-backfill-keeps-existing-content-gaps-only-gate-generation.md)。
