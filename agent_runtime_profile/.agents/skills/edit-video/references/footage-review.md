# 按需查看片段

用 `mcp__arcreel__list_resource_versions` 查候选版本。向 `mcp__arcreel__inspect_media` 传 `targets=[{"kind":"target","resource_type":"videos","resource_id":"E1S01"}]`，参考生视频用 `reference_videos`。省略 `version` 查看当前版本。需要精看时传 `timestamps_seconds` 指定该视频内的秒数。

`detect_signals=true` 可标注黑帧、冻结和切镜。结合画面判断是否为刻意设计。出现 `signal_warning` 表示信号检测不可用，仍可参考联系表。汇报镜头、版本、可用区间和时间点，区分已观察到的问题与推测。
