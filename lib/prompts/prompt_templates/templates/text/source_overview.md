---
id: text/source_overview
category: text
title: 源文总览
description: 从项目源文提炼项目概述（故事梗概、题材、主题、世界观与源语言），供之后所有生成环节的提示词使用。
stage: source_overview
invoked_by:
  kind: user_action
  name: source_overview
applies_to:
  source_kind:
  - novel
  - screenplay
output_schema: lib.project.project_manager:ProjectOverview
slots:
  source_kind: 源文类型
  target_language: 项目指定的输出语言，未设置时传 null，概述使用源文语言
  source_content: 项目 source 目录下全部源文拼接的正文
protected: false
---
{{ variant("text/source_overview/task", source_kind) }}

**输出语言**：概述使用的语言：{{ target_language or "源文语言" }}。language 填写源文的语言代码，JSON 键名保持英文。

{{ source_content }}
