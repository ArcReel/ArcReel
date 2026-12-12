---
status: accepted
---

# 创作者只能取消尚未认领的生成任务

供应商可能在本地停止等待后继续生成并计费。只允许取消仍在排队的任务，以免把放弃接收已付费成果误报为取消成功。

## Considered Options

曾允许取消执行中的任务。为每条写入路径增加撤销协议依然不能保证上游停止或退款。服务中断时能否取回原结果由 [ADR 0007](0007-orphan-tasks-not-requeued-on-restart.md) 决定。
