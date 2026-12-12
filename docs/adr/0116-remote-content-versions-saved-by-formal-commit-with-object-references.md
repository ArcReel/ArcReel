---
status: accepted
---

# 远端正式对象可以共享，本地工作文件可以清理

图片版本可将对象存储作为长期保存位置。只有确认内容已保存才承认正式写入，接受网络故障可能延迟或阻止提交的代价，避免把唯一副本当缓存清掉。同一连接内相同字节可以共享对象，各自仍有独立的[版本身份](0109-content-version-identity-on-version-records.md)。

## Consequences

- 清理工作文件不等于丢失素材。判断是否已有内容时可使用保存记录，需要字节时再取回，避免查看一次制作进度就下载全项目。
- 只维护一个活跃的对象存储连接，避免长期保管多套旧凭证。切换存储目标必须处理旧对象的去向，不能把旧地址直接套在新连接上。对象回收见 [ADR 0118](0118-formal-objects-retained-by-holder-references-and-collected-in-one-place.md)。
