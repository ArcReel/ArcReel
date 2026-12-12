---
status: accepted
---

# 项目结构显式升级，兼容以发行版为界

把兼容分散到每个读取入口，会让同一项目在启动、导入备份和从回收站恢复时得到不同解释。三者共用按项目版本执行的显式迁移，承担备份与升级成本，换取当前内容只有一种解释。升级失败只影响对应项目。

## Consequences

1.0 承诺从 v0.40.0 直接升级，不承诺兼容开发期间的中间格式。正式内容和历史版本的保留原则见 [ADR 0098](0098-backfill-keeps-existing-content-gaps-only-gate-generation.md)。
