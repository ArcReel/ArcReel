---
status: accepted
---

# 已清理的远端工作文件仍视为在场，读字节前按需取回

远端图片的工作文件可清理。规划、产物时效与生成输入的在场检查直接使用版本记录及其摘要，避免一次状态查询把项目图片全部下载回来。只要本地文件在场，就按实际字节校验，仍能发现外部改写。这套判定逻辑集中在产物项目目录 adapter 与图片摘要入口，防止同一版本在不同消费方得出矛盾结论。

需要读字节时，经 [work_files.py](../../lib/material/work_files.py) 取回并登记使用。并发请求共享下载，安装前按锁内记录复核内容，读取中的文件不会被清理。生成任务的执行冻结与本地字节物化解耦（见 [frozen_images.py](../../lib/material/frozen_images.py)）：冻结阶段对远端正式对象直接固定不可变内容身份、SHA-256 摘要与存储定位并登记短期保护引用（不提前回源落盘），仅本地文件（及本地字节偏离记录摘要的文件）复制到任务私有副本；走外部图片 URL 或供应商素材引用的槽位全程免回源（`GET=0, PUT=0`），仅实际需要内联字节或本地压缩的槽位在调用层按需物化并按摘要校验。对象缺失或连接不可用按阶段在冻结登记或实际回源时报告。

清理只移除已确认保存、且与记录摘要一致的闲置工作文件，正式对象由引用保护。正式提交及保存范围见 [ADR 0116](0116-remote-content-versions-saved-by-formal-commit-with-object-references.md)，无版本项目图片沿用同一工作文件与摘要在场契约（见 [ADR 0132](0132-project-media-storage-locators-decoupled-from-version-history.md)），归档取回范围见 [ADR 0119](0119-archives-carry-content-not-storage-locators.md)。
