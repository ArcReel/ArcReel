---
status: accepted
---

# 从回收站恢复只新增内容

删除后原名称可能已经被占用，覆盖或自动合并会让找回旧内容变成另一次删除。回收站保留可以随项目一起升级的结构快照，恢复时只加回内容。相比原地软删除，这也避免让已删对象继续占名，迫使所有读取入口过滤它们。

## Consequences

镜头总是分配[新镜号](0096-stable-episode-and-shot-identities.md)，避免旧剪辑片段悄悄接上另一份素材。要把正式稿退回某一版，应使用[修订恢复](0080-incremental-authoring-one-script.md)。可恢复内容仍须[持有远端对象](0118-formal-objects-retained-by-holder-references-and-collected-in-one-place.md)。
