---
status: accepted
---

# 会话历史以 ArcReel 的事件日志为准

引擎的私有记录能帮助它恢复上下文，却无法统一解释多个引擎的审批、工具回执与子会话。ArcReel 持有会话身份，用同一份有序事件日志支撑实时显示、断线续读与历史回看。

## Considered Options

镜像某个引擎的对话文件会把界面绑到它的私有格式。发送时就把[排队消息](0028-session-actor-single-task-serialization.md)写成已发生的对话，则会把后来修改或删除的草稿也算进历史。流式预览同样不能充当已完成的消息。
