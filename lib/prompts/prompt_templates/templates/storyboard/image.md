---
id: storyboard/image
category: storyboard
title: 分镜图
description: 分镜图的完整提示词，由风格、参考图声明与分镜画面组成。
stage: storyboard_image
invoked_by:
  kind: generation_task
  name: storyboard
applies_to: {}
slots:
  style: 项目画风
  style_description: 项目风格描述
  reference_images: 已序列化的参考图类型声明，无参考图为空
  text_body: 图片提示词正文
protected: false
idempotent: true
---
{{ partial("shared/media_style") }}
{% if reference_images %}
{{ partial("storyboard/image/references") }}
{% endif %}

{{ text_body }}

{{ partial("storyboard/image/avoid") }}