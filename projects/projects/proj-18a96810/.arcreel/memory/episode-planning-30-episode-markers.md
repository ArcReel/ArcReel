---
name: episode-planning-30-episode-markers
description: 中国锦鲤的分集规划必须严格按源文 30 集标记切分，首集源文会带剧本头部说明
metadata:
  node_type: memory
  type: project
  originSessionId: 361eb5a1-b16f-4198-ba05-03d3f1cf5238
  modified: 2026-12-02T06:24:04.792Z
---

《中国锦鲤》源文是已分集的成品剧本（`source_kind: screenplay`），共 30 集，正文以「第 XX 集《标题》」标记。2026-12-02 定稿：分集必须按这 30 个标记一集对一集切分，集名与顺序保持原样，不合并、不拆分；规划时须把该约束原样写进 `plan_episodes` 的 `instructions`。

`plan_episodes` 的首集派生文件总是从文件偏移 0 开始，因此 `source/episode_1.txt` 含作品名、改编说明、基本规格、人物表与五幕结构等头部内容，无法通过 `instructions` 剔除；生成第 1 集脚本时只采用「第 01 集」之后的正文。其余集从分隔线开始，已要求切分点不拆分句末标点，避免出现孤立引号。
