# Changelog

## [1.4.0](https://github.com/ArcReel/ArcReel/compare/v1.3.0...v1.4.0) (2027-01-02)


### ✨ 新功能

* **assets:** add 3:4 character anchors and multi-angle AssetViewTarget views ([#4864](https://github.com/ArcReel/ArcReel/issues/4864)) ([1bff80a](https://github.com/ArcReel/ArcReel/commit/1bff80a71e77413a6fec8e44c87a124ce2c7b361))
* **assets:** 放宽场景变体默认约束并交由描述主导机位与光影 ([#4837](https://github.com/ArcReel/ArcReel/issues/4837)) ([fb51281](https://github.com/ArcReel/ArcReel/commit/fb51281c4a0fae43f5675d4199263cba11cf8efa))
* **images:** 支持将 Codex 与 Antigravity 订阅 Agent 作为图片生成后端 ([#4863](https://github.com/ArcReel/ArcReel/issues/4863)) ([f1f6d84](https://github.com/ArcReel/ArcReel/commit/f1f6d842aaf9689083399e4fd30f6af4771f6e29))
* **materials:** 支持项目已有产物及历史版本一步直存全局素材库 ([#4838](https://github.com/ArcReel/ArcReel/issues/4838)) ([6296cb8](https://github.com/ArcReel/ArcReel/commit/6296cb8402cbb02b36839f9664bc365f6cbc379a))
* **storyboard:** unify @ mentions with numbered reference strip and prompt preview ([#4872](https://github.com/ArcReel/ArcReel/issues/4872)) ([69d6fe9](https://github.com/ArcReel/ArcReel/commit/69d6fe90155ac8fbd71a0e73e9855b9fa8ac5d32))
* **storyboard:** 支持同项目镜头连戏引用与按依赖逐张生成分镜图 ([#4839](https://github.com/ArcReel/ArcReel/issues/4839)) ([d2df401](https://github.com/ArcReel/ArcReel/commit/d2df401fa5f34da77a2ced8132f43fa99b448798))


### 🐛 Bug 修复

* **agent:** 重构跨引擎斜杠菜单与技能显式调用分发并区分同名命令 ([#4840](https://github.com/ArcReel/ArcReel/issues/4840)) ([3342acb](https://github.com/ArcReel/ArcReel/commit/3342acb8c5466e82551afbc50d1b98fc218f07fb))
* **artifacts:** harden gap backfill, remote media proof, trash restore, and orphan recovery ([#4871](https://github.com/ArcReel/ArcReel/issues/4871)) ([3605e28](https://github.com/ArcReel/ArcReel/commit/3605e2899a9ef8840197f81ed08601164c29dd86))
* **desktop:** stage Windows NSIS updates atomically and refine boot failure diagnostics ([#4861](https://github.com/ArcReel/ArcReel/issues/4861)) ([8345dc7](https://github.com/ArcReel/ArcReel/commit/8345dc7101794aafe51f63642da26b59952c1634))
* **frontend:** 统一上传错误处理，防止弹窗重复提交和草稿附件串用 ([#4869](https://github.com/ArcReel/ArcReel/issues/4869)) ([809d88a](https://github.com/ArcReel/ArcReel/commit/809d88a948915606162d2be1ba5010a892b00332))
* **generation:** prevent wait_dispatchers busy-loop when task finishes before discard callback ([#4862](https://github.com/ArcReel/ArcReel/issues/4862)) ([bcf27e9](https://github.com/ArcReel/ArcReel/commit/bcf27e98ddcf8c3541471d6e55ed371a9b635929))
* **providers:** 自定义供应商分拆用途模型时按用途层分别补齐默认模型 ([#4866](https://github.com/ArcReel/ArcReel/issues/4866)) ([2094724](https://github.com/ArcReel/ArcReel/commit/209472437212fac4a20a2ac2add6c918d514205e))
* **runtime:** unify event-log normalizer and harden concurrency, grid, and provider boundaries ([#4870](https://github.com/ArcReel/ArcReel/issues/4870)) ([6aff6dd](https://github.com/ArcReel/ArcReel/commit/6aff6dde569da93af34a697ee26e201d00c41c30))
* **settings:** 首次接入可用模型时自动补齐全局默认值并移除顶层无效自动选择 ([#4865](https://github.com/ArcReel/ArcReel/issues/4865)) ([8723e1b](https://github.com/ArcReel/ArcReel/commit/8723e1b81631e11e65bed4259491a69d27bf438e))


### ⚡ 性能优化

* **frontend:** lazy-load workbench stages, settings views, and onboarding ([#4843](https://github.com/ArcReel/ArcReel/issues/4843)) ([91e6bfd](https://github.com/ArcReel/ArcReel/commit/91e6bfda498eacb069256afe34f51ffcf1601b28))

## [1.3.0](https://github.com/ArcReel/ArcReel/compare/v1.2.0...v1.3.0) (2027-01-01)


### 🌟 版本亮点

* **视频样片与一键转正片：** 可灵 4.5 Preview（可灵直连与阿里百炼）和火山方舟 Seedance 2.5 现已支持先出 480p 样片。在分镜检查器或全集批量栏可先用低成本样片试构图和动作，满意后在有效期内一键「样片转正片」（Seedance 2.5 支持 1080p 与 4K，可灵 4.5 Preview 支持 1080p），原样片仍会保留；导出前若时间线还有样片，会自动提醒并可跳回分镜处理。
* **场景变体与资产管理改版：** 同一场景现可添加多个场景变体（如不同机位、局部角落或昼夜光线），用 `@[场景/变体]` 引用，以基础场景为底图生成变体设定图，也能把重复场景合并成变体。资产检查器改为顶部切换造型与变体，减少嵌套；`@` 提及菜单按角色和场景分组，找资产更直接。
* **BreezeBlue 配音与音色试听：** 新增内置供应商 BreezeBlue（Breeze TTS 2），可在角色「用 TTS 生成参考音频」中通过「音色设计」「预设音色」或「声音克隆」制作样音。旁白配音换好音色不用先保存就能点「试听」，Grok、MiniMax 与 BreezeBlue 支持拉取实时音色列表；`[叹气]`、`(laugh)` 等语气标签只发给配音模型，导出字幕自动隐藏。分镜图生视频下，模型支持首帧与参考音频共存时也可直接启用角色「参考音频」。
* **Agent 音视频附件与对话改版：** 对话框支持上传、拖入或粘贴音视频附件给 Agent 参考，Agent 跑脚本时也可直接调用随包 `ffmpeg`。主会话支持把子任务委派给其他已配置的 Agent 或模型，工作台实时显示目标模型、进度与取消按钮。对话区精简为可按轮折叠的实时进度视图，计划清单移到输入框上方；脚本与原文页的快捷创作按钮改为先预填输入框，方便补充要求后再发送。
* **剪辑预览倍速：** 剪辑预览时间码旁新增 0.5x 至 2x 倍速切换并记住上次选择，快看通片或慢放核对切点更顺手，不影响导出成片和剪映草稿节奏。

### ✨ 新功能

* **agent:** lift over-restrictions across drivers and expose bundled ffmpeg ([#4782](https://github.com/ArcReel/ArcReel/issues/4782)) ([58197af](https://github.com/ArcReel/ArcReel/commit/58197af78ea9bfd1bfa63d0c4b52bbc747a0099d))
* **agent:** refactor delegate_task for cross-engine orchestration ([#4783](https://github.com/ArcReel/ArcReel/issues/4783)) ([c58d19b](https://github.com/ArcReel/ArcReel/commit/c58d19b0e87a5425931d3c25503a8a4a3208895c))
* **agent:** support staged audio and video multimodal attachments ([#4786](https://github.com/ArcReel/ArcReel/issues/4786)) ([e3b6129](https://github.com/ArcReel/ArcReel/commit/e3b6129c31c46448f7f3cd45be27a16e60f792b4))
* **assets:** support scene variants, unified asset inspector, and hierarchical mention picker ([#4781](https://github.com/ArcReel/ArcReel/issues/4781)) ([84fc731](https://github.com/ArcReel/ArcReel/commit/84fc73108a76da000deef84f87cf600f0da51e08))
* **audio:** add BreezeBlue TTS provider with dynamic voices, voice design, and voice cloning ([#4802](https://github.com/ArcReel/ArcReel/issues/4802)) ([0a87a55](https://github.com/ArcReel/ArcReel/commit/0a87a55ce99c9d46efefec6c87c921681f9b9d35))
* **audio:** unify voice sources, add dynamic voices, audition, and subtitle tag stripping ([#4799](https://github.com/ArcReel/ArcReel/issues/4799)) ([26ec8f7](https://github.com/ArcReel/ArcReel/commit/26ec8f75a2b9883b938108bfdadf955668476dc8))
* **backends:** support draft capture and upgrade for Kling 4.5, DashScope Kling V4.5, and Ark Seedance 2.5 ([#4789](https://github.com/ArcReel/ArcReel/issues/4789)) ([e088c3f](https://github.com/ArcReel/ArcReel/commit/e088c3ffce78912fb8a5ba5060f00db9795fdcfd))
* **capabilities:** declare video frame and reference audio mutual exclusions ([#4798](https://github.com/ArcReel/ArcReel/issues/4798)) ([e55dec9](https://github.com/ArcReel/ArcReel/commit/e55dec95727bc5aa51ab41c682af52533a35c3b0))
* **edit:** add preview playback speed control with saved preference ([#4807](https://github.com/ArcReel/ArcReel/issues/4807)) ([24a7372](https://github.com/ArcReel/ArcReel/commit/24a73728dc17e5c9ce764b7e959a197a26fd0fdd))
* **frontend:** add draft badges, expiry hints, single-shot and batch draft-to-HD UI, and user docs ([#4791](https://github.com/ArcReel/ArcReel/issues/4791)) ([bf75f2d](https://github.com/ArcReel/ArcReel/commit/bf75f2db9ade1aaee0ca3786143d3c03368c8ecb))
* **media:** decouple inspect_media signals, wire cache, and cap defaults ([#4780](https://github.com/ArcReel/ArcReel/issues/4780)) ([3c4ce6f](https://github.com/ArcReel/ArcReel/commit/3c4ce6f8a0d1164bfb2a9e03bd2472029b97d0ea))
* **storyboard:** bind character reference audio by model capability and polish voice fallback UX ([#4801](https://github.com/ArcReel/ArcReel/issues/4801)) ([ede039a](https://github.com/ArcReel/ArcReel/commit/ede039ac4c72f682b906231c32c11af589cd6d16))
* **studio:** prefill Agent authoring shortcuts in the composer before sending ([#4808](https://github.com/ArcReel/ArcReel/issues/4808)) ([881eb3b](https://github.com/ArcReel/ArcReel/commit/881eb3b25d515dfdad2a5e6df8d6f9f63ece8a87))
* **studio:** redesign Agent live timeline rendering and dock quiet plan strip ([#4815](https://github.com/ArcReel/ArcReel/issues/4815)) ([569ba20](https://github.com/ArcReel/ArcReel/commit/569ba20162714f2565802cc161fe69409bd144e1))
* **studio:** show delegated target model, cancel control, and subagent boundary ([#4784](https://github.com/ArcReel/ArcReel/issues/4784)) ([52a62e8](https://github.com/ArcReel/ArcReel/commit/52a62e837c25d0a59c1cc64150211047560aff28))
* **video:** add unified draft-to-HD lifecycle, ADR 0030, API, and MCP tools ([#4788](https://github.com/ArcReel/ArcReel/issues/4788)) ([15b3768](https://github.com/ArcReel/ArcReel/commit/15b3768bc9e097494f0ff28491c1c624efd93d15))


### 🐛 Bug 修复

* **audio:** skip qwen-audio-tts-next prefill, settle DashScope characters, and pick endpoints inline ([#4800](https://github.com/ArcReel/ArcReel/issues/4800)) ([3a44835](https://github.com/ArcReel/ArcReel/commit/3a448358d730826177de973925211f3238eafbfb))
* **decision:** align provider filter, endpoint input bounds, and automatic scoring selection ([#4796](https://github.com/ArcReel/ArcReel/issues/4796)) ([f6ba3e9](https://github.com/ArcReel/ArcReel/commit/f6ba3e905276de6ca7dac612b182231c93104a14))
* **deps:** 修复构建依赖安全告警并适配 fast-check 5 ([#4797](https://github.com/ArcReel/ArcReel/issues/4797)) ([f23fb0a](https://github.com/ArcReel/ArcReel/commit/f23fb0afd6dae791006878893fc7df3466d96960))
* **studio:** fix ShotInspector banner gap and EpisodeSourceView floating bar layout ([#4814](https://github.com/ArcReel/ArcReel/issues/4814)) ([4b39fb8](https://github.com/ArcReel/ArcReel/commit/4b39fb8b4bc603897d5b9618221f1b181504ac4a))
* **versions:** re-extract video thumbnail when restoring historical versions ([#4806](https://github.com/ArcReel/ArcReel/issues/4806)) ([ae796c3](https://github.com/ArcReel/ArcReel/commit/ae796c3f975ca10154ba05657854f35be9624394)), refs [#4804](https://github.com/ArcReel/ArcReel/issues/4804)
* 修复用量重复统计、回收站文件冲突和分集操作失败时的草稿丢失 ([#4816](https://github.com/ArcReel/ArcReel/issues/4816)) ([8562eeb](https://github.com/ArcReel/ArcReel/commit/8562eeb92387a9166c5ed1a5f5ccda95bf327c9e))

## [1.2.0](https://github.com/ArcReel/ArcReel/compare/v1.1.0...v1.2.0) (2026-12-29)


### 🌟 版本亮点

* **决策模型与自动优选：** 新增对决策模型的支持（可在「设置 → 供应商与模型」配置并设为默认），专门负责在后台替你审片把关。多候选生成完成后，系统会按画面质量、参考图和台词完成度给出百分制评分，并在多候选中标出「自动优选」（手动选版始终优先）；Agent 也会优先复查低分镜头，还能按镜核对剧情或商品细节。
* **富文本写台词与手动配旁白：** 脚本与分镜升级为富文本编辑器，用胶囊清晰区分 `@` 资产引用与「插入台词」角色对白，后期旁白收进独立的「画外音」栏，告别容易误判的花括号写法。同时在分镜、全集批量、剪辑缺配音提示和导出前补齐了手动生成与试听旁白配音的入口，不再只能找 Agent 代劳。
* **手机端工作台适配：** 工作台现已适配手机等窄屏浏览器，提供底部导航与下拉抽屉，大厅、设置和四阶段创作都能直接操作。看大图支持双指缩放和左右滑动切镜，四轨时间线也支持顺手滚动与修剪入出点。
* **宫格直切、沿用旧图与原图删除：** 宫格联合图现在直接在分镜舞台审阅，一键整张切分（自动裁去分隔线）或整张「不采用」；切分后支持对单镜「图片编辑」，只改视频提示词不再让分镜图过期。设定图和分镜图改字后，支持原处「查看改动」并免费「沿用旧图」；角色和商品上传的原图现可单张移除。
* **新模型接入与无水印出图：** 阿里百炼新增可灵 4.5 Preview 与 4.0 Flash 系列视频、PixVerse V7 参考生视频、Vidu I2.5 图片及 Z-Image-Turbo 文生图，可灵直连支持 4.5 Preview 多图参考；火山方舟 Seedream 出图默认关闭水印。ComfyUI 视频工作流支持直接绑定秒数，OpenAI 兼容视频会按项目画幅自动匹配尺寸。

> **升级提示**
>
> * **旧版台词与旁白写法：** 1.2.0 不再识别旧版台词列表与参考生视频的花括号 `{}` 写法，同一镜头也不能混写角色台词和后期旁白。从 `v0.40.0` 升级的项目会自动转换；已在 `v1.0.0` / `v1.1.0` 创建的项目请到脚本或分镜重新绑定台词、将旁白移入「画外音」栏。

### ✨ 新功能

* **agent:** 在批次唤醒时显示百分制评分和自动优选结果，支持按镜头提问 ([#4736](https://github.com/ArcReel/ArcReel/issues/4736)) ([14958a1](https://github.com/ArcReel/ArcReel/commit/14958a123a9b62e09cd7828d8c4289660849e50b))
* **assets:** allow deleting uploaded reference images in AssetOriginalsField ([#4764](https://github.com/ArcReel/ArcReel/issues/4764)) ([067107b](https://github.com/ArcReel/ArcReel/commit/067107ba03280ac1c616affd0e070099adcdba48))
* **catalog:** 支持多模态决策模型、自动分批和输入计费 ([#4731](https://github.com/ArcReel/ArcReel/issues/4731)) ([7c3205b](https://github.com/ArcReel/ArcReel/commit/7c3205b77c8c880867e334172f869b3de22d2188))
* **comfyui:** support direct duration binding in seconds for video workflows ([#4776](https://github.com/ArcReel/ArcReel/issues/4776)) ([31de229](https://github.com/ArcReel/ArcReel/commit/31de2293c0b1a4f3b7e7803f86b24b5a195e3804))
* **dashscope:** add DashScopeKlingVideoBackend endpoints for Kling 4.5 and 4.0 Flash ([#4773](https://github.com/ArcReel/ArcReel/issues/4773)) ([fbc6db3](https://github.com/ArcReel/ArcReel/commit/fbc6db3fcd6e4b51a48dee01c5a1f07676ff4299))
* **dashscope:** add DashScopePixVerseReferenceVideoBackend for PixVerse V7 R2V ([#4775](https://github.com/ArcReel/ArcReel/issues/4775)) ([3e0e01d](https://github.com/ArcReel/ArcReel/commit/3e0e01d53c3a52bef1b64bc467d90c25fd52070b))
* **dashscope:** add DashScopeViduI25ImageBackend for Vidu I2.5 async image generation ([#4774](https://github.com/ArcReel/ArcReel/issues/4774)) ([cd90e9d](https://github.com/ArcReel/ArcReel/commit/cd90e9d42b4dd466f9e8165e0e72650cbf38826b))
* **dashscope:** 支持百炼 Z-Image-Turbo 同步文生图 ([#4771](https://github.com/ArcReel/ArcReel/issues/4771)) ([914e60c](https://github.com/ArcReel/ArcReel/commit/914e60caf1b982ee48319e80b35f1e4d5c0e2fbd)), refs [#4748](https://github.com/ArcReel/ArcReel/issues/4748)
* **frontend:** add mobile layout mode (planStudioLayout) and touch UX across Web Studio ([#4738](https://github.com/ArcReel/ArcReel/issues/4738)) ([92c32dd](https://github.com/ArcReel/ArcReel/commit/92c32dd6f9ae1ec712fcbc67acc87a7d006edb81))
* **grid:** 整图切分或丢弃联合图，裁去分隔线，解耦视频提示词并支持单镜图片编辑 ([#4732](https://github.com/ArcReel/ArcReel/issues/4732)) ([56ac1d4](https://github.com/ArcReel/ArcReel/commit/56ac1d4cd1eedf601cf203360a3b91a40b68b981))
* **kling:** support Kling 4.5 Preview default resolutions and multi-image references ([#4772](https://github.com/ArcReel/ArcReel/issues/4772)) ([a0e59ae](https://github.com/ArcReel/ArcReel/commit/a0e59ae1fe0602c8e75a4d28c3fd68a4b781d5d1))
* **settings:** 管理和测试决策模型，设置实例默认模型并筛选用量 ([#4733](https://github.com/ArcReel/ArcReel/issues/4733)) ([2efaf84](https://github.com/ArcReel/ArcReel/commit/2efaf84c8d71b9d7e1362f664d9f090f693ae564))
* **studio:** 升级镜头富文本提示词编辑器、行内角色台词与独立后期旁白栏 ([#4739](https://github.com/ArcReel/ArcReel/issues/4739)) ([f2280b6](https://github.com/ArcReel/ArcReel/commit/f2280b6305c337189cccb7f69ad78d13fb8a728e))
* **studio:** 结合生成要求给出百分制辅助评分并自动优选候选版本 ([#4735](https://github.com/ArcReel/ArcReel/issues/4735)) ([89e0119](https://github.com/ArcReel/ArcReel/commit/89e0119f850aa5597a90b42ce9592a1c1673189d))
* **studio:** 设定图和分镜图支持一键沿用旧图并查看新旧描述 ([#4730](https://github.com/ArcReel/ArcReel/issues/4730)) ([4c48c4a](https://github.com/ArcReel/ArcReel/commit/4c48c4a95a24d5f544a81a2f9d3d61532144f5ed))
* **video:** resolve OpenAI-compatible video sizes from model capabilities ([#4770](https://github.com/ArcReel/ArcReel/issues/4770)) ([da6bffb](https://github.com/ArcReel/ArcReel/commit/da6bffbf45f810961f70785a6a57bdfe652de006))


### 🐛 Bug 修复

* **agent:** support system proxy and GitHub mirror fallback in CLI installer ([#4725](https://github.com/ArcReel/ArcReel/issues/4725)) ([78e530a](https://github.com/ArcReel/ArcReel/commit/78e530aa0b77edbc9c6f5f452abb8fcda474fd11))
* **agent:** use trust_env=False direct client for CLI update checks ([#4761](https://github.com/ArcReel/ArcReel/issues/4761)) ([6249939](https://github.com/ArcReel/ArcReel/commit/624993980c4266daf3f33b50ab46ecba1a128435))
* **diagnostics:** classify boundary fault origins and map missing-resource MCP errors ([#4726](https://github.com/ArcReel/ArcReel/issues/4726)) ([2e861ac](https://github.com/ArcReel/ArcReel/commit/2e861ac26d04ce07c5da70358f2d5e70d5d6f409))
* **image:** pass watermark=False in ArkImageBackend requests ([#4760](https://github.com/ArcReel/ArcReel/issues/4760)) ([63db2e8](https://github.com/ArcReel/ArcReel/commit/63db2e86480c63401cb6e9b64d412c9f643fc4de))
* **release:** preserve downloads and collapsed changes when applying highlights ([#4715](https://github.com/ArcReel/ArcReel/issues/4715)) ([e2ce971](https://github.com/ArcReel/ArcReel/commit/e2ce971a3ba17683003f9dd51537e0e6d933afde))
* **studio:** add manual narration TTS actions across shots, edit, and export ([#4766](https://github.com/ArcReel/ArcReel/issues/4766)) ([d00672b](https://github.com/ArcReel/ArcReel/commit/d00672b644116a362c9d97a4417e3ba6c2294881))
* **tests:** disable macOS system proxy discovery in pytest sessions ([#4763](https://github.com/ArcReel/ArcReel/issues/4763)) ([903212e](https://github.com/ArcReel/ArcReel/commit/903212ec56d93d2feddb6bd4522c68fe63bb9518))

## [1.1.0](https://github.com/ArcReel/ArcReel/compare/v1.0.0...v1.1.0) (2026-12-25)


### 🌟 版本亮点

* **性能与流畅度：** 优化了大项目启动、大厅与分镜刷新、模型目录、技能市场、Agent 流式对话和多镜头时间线预览的响应速度，切换页面时不再频繁闪出加载占位。静帧成片渲染减少了重复解码，项目备份和剪映草稿导出更快，导出和下载视频时的内存占用也随之下降。
* **桌面端改进：** 缩短了 Windows 安装和首次启动耗时。数据目录不可写或本地服务启动失败时，维护页会说明原因和路径，并提供「选择其他目录」「恢复默认目录」或「下载安装包」入口，不再卡在报错页。连接远程实例时顶部保留切换入口，也可按 `Ctrl/Cmd+Shift+L` 切回「本机工作区」。弹窗、侧边面板和暗房查看器移到窗口标题栏下方，关闭面板时不再误点窗口关闭按钮。
* **自定义风格：** 原来在项目设置选「自定义风格」必须先上传参考图，无法直接编辑文字，移除参考图还会清空描述。现在可以直接编写并保存风格描述，参考图改为可选，删图后保留文字；用 AI 从参考图提炼描述时，会先预览结果，选择替换、追加或取消，不会直接覆盖手写内容。
* **Windows 下的 Pi 与会话标题：** Windows 现支持在「设置 → Agent」安装和更新 Pi，桌面版内置的 Pi 也能在应用内更新，同时能识别通过 npm 或官方安装包安装的 CLI；安装失败会显示错误详情。从拆分原文、生成或改写脚本新建的会话会自动使用对应操作名作为标题，点击会话标题也可以直接重命名。
* **快速上手与示例项目：** 首次打开时按配置供应商、配置创作 Agent、新建项目三步引导，完成一项自动勾选，之后可在「设置 → 关于」重新打开。还没配置模型时，可以直接「打开示例项目」，在自带脚本、资产、分镜图和预演时间线的项目里浏览流程、试改台词，不产生模型费用。

### ✨ 新功能

* **agent:** 在 Windows 安装和更新托管 Pi，补齐原生 CLI 检测 ([#4668](https://github.com/ArcReel/ArcReel/issues/4668)) ([a2615c6](https://github.com/ArcReel/ArcReel/commit/a2615c68a2f0bda552b9ee6e57509f56f4be3e04))
* **onboarding:** redesign first-run guidance with driver.js checklist, mini-tours, and editable sample project ([#4714](https://github.com/ArcReel/ArcReel/issues/4714)) ([ecf17e7](https://github.com/ArcReel/ArcReel/commit/ecf17e74f93cc47db25084e59fe64a3752e4ac64))
* **settings:** allow direct custom style editing with optional reference image extraction ([#4670](https://github.com/ArcReel/ArcReel/issues/4670)) ([f7091c2](https://github.com/ArcReel/ArcReel/commit/f7091c2b85757ce200b4a49726af2437572ee828))


### 🐛 Bug 修复

* **agent-tooling:** add eval suite and harden MCP tools, runtime profile, and repo CLIs ([#4712](https://github.com/ArcReel/ArcReel/issues/4712)) ([3405525](https://github.com/ArcReel/ArcReel/commit/3405525559ec9e0f58bde56d0ded5f49d30044d6))
* **agent:** detect Windows npm CLI shims, unlock Desktop bundled Pi updates, and expose install diagnostics ([#4667](https://github.com/ArcReel/ArcReel/issues/4667)) ([41541ac](https://github.com/ArcReel/ArcReel/commit/41541ac088bd438d73ca46d53e17b974c6bff11c))
* **backend:** harden archive import and skill unpack, fix lease, validation, and runtime defects ([#4693](https://github.com/ArcReel/ArcReel/issues/4693)) ([43b4b94](https://github.com/ArcReel/ArcReel/commit/43b4b948fd5692e6ef7931052a0d3bd5a45b0f3d))
* **comfyui:** 仅对前缀通配参考音频端口校验数字后缀以兼容单口可选节点 ([#4659](https://github.com/ArcReel/ArcReel/issues/4659)) ([9789406](https://github.com/ArcReel/ArcReel/commit/978940657d3c02d18eb189fd18ad04f30d990b9f))
* **comfyui:** 裁剪执行错误留痕中的巨型张量快照以防诊断记录膨胀 ([#4658](https://github.com/ArcReel/ArcReel/issues/4658)) ([00bb813](https://github.com/ArcReel/ArcReel/commit/00bb813db40219b18973dffb346c0885be97c323))
* **deps:** 修复桌面打包与 HTML 解析依赖告警并更新工作区锁文件 ([#4655](https://github.com/ArcReel/ArcReel/issues/4655)) ([f3d3fef](https://github.com/ArcReel/ArcReel/commit/f3d3fef1c45c61897cc220b6822af767a9d87ae8))
* **desktop:** add data folder boot recovery and host-level remote workspace switcher ([#4663](https://github.com/ArcReel/ArcReel/issues/4663)) ([1abadd4](https://github.com/ArcReel/ArcReel/commit/1abadd485dbc4fca6090869ad39862606c84aeae))
* **desktop:** offset sheets, dialogs, and darkroom viewers below native window chrome ([#4672](https://github.com/ArcReel/ArcReel/issues/4672)) ([176c021](https://github.com/ArcReel/ArcReel/commit/176c0211c785a75850d1175891603debcf2e646c))
* **desktop:** 区分本地服务启动故障并提供官方安装包入口 ([#4664](https://github.com/ArcReel/ArcReel/issues/4664)) ([c87d173](https://github.com/ArcReel/ArcReel/commit/c87d173f7ec2768f935b9a17fc6fc81a80df8b3f))
* **generation:** 统一生成任务与端点试跑的失败分类和诊断处理 ([#4661](https://github.com/ArcReel/ArcReel/issues/4661)) ([acd664d](https://github.com/ArcReel/ArcReel/commit/acd664df0f5dc036e1ab31b514a0e05febec808b))
* **studio:** eliminate skeleton flashes via lazyNamed sync preload, delayed reveal, and session caches ([#4706](https://github.com/ArcReel/ArcReel/issues/4706)) ([af5e708](https://github.com/ArcReel/ArcReel/commit/af5e708acbbbccf0e29bcf122bddfd9f295deeec))
* **studio:** fix settings and session state bugs, repair broken tests, remove vacuous tests ([#4696](https://github.com/ArcReel/ArcReel/issues/4696)) ([33a367e](https://github.com/ArcReel/ArcReel/commit/33a367e26c9c29e9c99e7f18124191b3c7b036a0))
* **studio:** preset authoring session titles, harden _auto_title, and add inline rename ([#4682](https://github.com/ArcReel/ArcReel/issues/4682)) ([ce2e621](https://github.com/ArcReel/ArcReel/commit/ce2e6218d4d0afcc3b9e68a82a45e69221e79a9d))


### ⚡ 性能优化

* **agent:** eliminate O(N^2) streaming parse and chat re-render storms ([#4703](https://github.com/ArcReel/ArcReel/issues/4703)) ([a05657b](https://github.com/ArcReel/ArcReel/commit/a05657b7e2edd22dd13f86d22edabf06d08d53b0))
* **api:** cache project listings, optimize asset-sheet indexing, and stop workbench re-render cascades ([#4702](https://github.com/ArcReel/ArcReel/issues/4702)) ([f2381f5](https://github.com/ArcReel/ArcReel/commit/f2381f5dbc800edcf6ec9a5e61ab04e6f6acf639))
* **archive:** store media in ZIP, stream Jianying drafts, and cache canonical/probe lookups ([#4705](https://github.com/ArcReel/ArcReel/issues/4705)) ([f3a3ae2](https://github.com/ArcReel/ArcReel/commit/f3a3ae2f4f178814356957cee4dfc9d1ddaadad1))
* **artifacts:** batch SQLiteHistory queries and eliminate planner connection storms ([#4700](https://github.com/ArcReel/ArcReel/issues/4700)) ([d5bead9](https://github.com/ArcReel/ArcReel/commit/d5bead97132fb39cb74efb196382c589204ebd35))
* **catalog:** index catalog matching, skip unused provider models, and cache CLI version probes ([#4710](https://github.com/ArcReel/ArcReel/issues/4710)) ([8000f22](https://github.com/ArcReel/ArcReel/commit/8000f2283a145f407bf35fd8e165989f6bc75e6b))
* **db:** index hot queries and coalesce batch wakeups ([#4699](https://github.com/ArcReel/ArcReel/issues/4699)) ([bef7196](https://github.com/ArcReel/ArcReel/commit/bef71967fac2571cd39cdeaa0d49afcaeba03667))
* **desktop:** 缩短 Windows 同卷安装与首次启动耗时 ([#4671](https://github.com/ArcReel/ArcReel/issues/4671)) ([fe8a291](https://github.com/ArcReel/ArcReel/commit/fe8a29181b2b8490f672415f788f59d7fef8cfe1))
* **edit:** isolate timeline playhead updates from React renders at 60fps ([#4697](https://github.com/ArcReel/ArcReel/issues/4697)) ([9c7d50f](https://github.com/ArcReel/ArcReel/commit/9c7d50f13590caf32eec99f8ae27d0a3bc85bcbe))
* **events:** reuse cached project snapshot on unchanged task terminal batches ([#4677](https://github.com/ArcReel/ArcReel/issues/4677)) ([f371324](https://github.com/ArcReel/ArcReel/commit/f37132451c498babc2e29a0d6e65a01211efba5a))
* **ffmpeg:** decode still-image clips once and encode single frame before timestamp ([#4713](https://github.com/ArcReel/ArcReel/issues/4713)) ([d268d4d](https://github.com/ArcReel/ArcReel/commit/d268d4d35896a8c0250a203c1a8a31b03f79c6f2))
* **market:** cache parsed market index snapshots and O(1) slug lookups ([#4708](https://github.com/ArcReel/ArcReel/issues/4708)) ([f12b45e](https://github.com/ArcReel/ArcReel/commit/f12b45e202bc2eadc19446fc6c59cf41e74c0715))
* **queue:** add event-driven worker wake, bulk cancel/recovery, price/script caching, and SSE jitter ([#4704](https://github.com/ArcReel/ArcReel/issues/4704)) ([1affebc](https://github.com/ArcReel/ArcReel/commit/1affebcbc07561a53cf8aed3948aa8c5fc25d488))
* **script:** linearize source anchor matching, reuse reference catalog, and short-circuit PDF char scan ([#4709](https://github.com/ArcReel/ArcReel/issues/4709)) ([94a59a0](https://github.com/ArcReel/ArcReel/commit/94a59a0725d9d415263ad1120139a5148346391d))
* **startup:** eliminate O(P*E) boot backup globbing and defer startup maintenance ([#4698](https://github.com/ArcReel/ArcReel/issues/4698)) ([7203ef3](https://github.com/ArcReel/ArcReel/commit/7203ef3bf783392e449af66d5fa976064822049e))
* **storage:** cache boto3 S3 SDK client by ObjectStorageConfig ([#4707](https://github.com/ArcReel/ArcReel/issues/4707)) ([dae4951](https://github.com/ArcReel/ArcReel/commit/dae495158f2031b4f28de7818cd1c1dbbcdb0530))
* **tasks:** index per-request episode ledger and script lookups ([#4679](https://github.com/ArcReel/ArcReel/issues/4679)) ([cee2cac](https://github.com/ArcReel/ArcReel/commit/cee2cace5f7b9034ed88e0679a1f6a6122ac45c7))
* **tests:** eliminate fixed sleep and timeout waits in backend tests ([#4688](https://github.com/ArcReel/ArcReel/issues/4688)) ([a1954bf](https://github.com/ArcReel/ArcReel/commit/a1954bf41f717fba2a50599ae22ba74f91b6b62e))
* **tests:** run SQLite Alembic unification tests in-process with cached snapshots ([#4687](https://github.com/ArcReel/ArcReel/issues/4687)) ([187bc45](https://github.com/ArcReel/ArcReel/commit/187bc459e3dade043e0e60a7437e9125216e9533))
* **uploads:** bound upload reads to size limit plus one byte before rejecting ([#4681](https://github.com/ArcReel/ArcReel/issues/4681)) ([83459f1](https://github.com/ArcReel/ArcReel/commit/83459f1c60d4ba8af6e8e3529cda1febf509e6f0))
* **video:** stream OpenAI-compatible video downloads to disk ([#4676](https://github.com/ArcReel/ArcReel/issues/4676)) ([d02c25e](https://github.com/ArcReel/ArcReel/commit/d02c25ef40ca26432a38535768c8078e44bc5c61))

## [1.0.0](https://github.com/ArcReel/ArcReel/compare/v0.40.0...v1.0.0) (2026-12-23)


### 🌟 版本亮点

* **全新四阶段工作台与多轨剪辑：** 告别旧版繁琐的分步规划，以全新浅深双主题界面收敛为「脚本 → 资产 → 分镜 → 剪辑」四阶段。支持在工作台内直接多轨剪辑、管理多套剪法、逐条改字幕，并导出成片 MP4、剪映草稿、分镜表 PDF、分镜图包与预演。
* **自由接入 Agent 与技能市场：** 支持在「设置 → Agent」接入 Claude Code、Codex、Pi 等工具，可直接登录官方订阅账号或复用已有模型供应商，并提供一键安装更新、按风险分级审批与创作记忆。新增「技能市场」，可浏览安装或分享创作技能；外部 AI 工具也可通过 MCP 接入协作。
* **素材库、自由生成与多候选对比：** 新增全局与项目素材库，无需先建项目即可自由生成图片和视频，满意的成果可直接用作设定图、分镜图、参考图或加入剪辑。设定图、分镜图与视频均支持一次生成多个候选对比选版，并可为单个角色或关键镜头单独指定模型与分辨率。
* **桌面端公测（Beta）：** 推出 macOS（Apple Silicon）与 Windows 桌面安装包，无需部署 Docker，安装即可在本机创作、渲染并将草稿直接写入剪映目录；已有自托管服务也可在「设置 → 通用 → 工作区连接」直连。
* **统一供应商管理与更多接入：** 所有模型与密钥统一收口到「设置 → 供应商与模型」，清楚区分「按量付费」与「订阅内」用量，并支持导入 ComfyUI 工作流；新增 Anthropic、百炼可灵 V4 生图、HappyWan 视频与海外 BytePlus 接入指引。

> **升级提示**
>
> * **升级起点与备份：** 仅支持从 `v0.40.0` 直接升级（更早版本或旧项目备份请先经 `v0.40.0` 升级）。升级前请完整备份数据目录与数据库；1.0.0 不支持直接降级，回退须恢复备份。
> * **草稿、提示词与旧会话：** 升级会丢弃未确认的脚本规划草稿，并将旧版结构化提示词转为纯文本（已有正式脚本与手改内容不受影响），升级后可在顶栏「升级报告」核对变动。旧版对话保留为只读历史，继续创作请新建会话。
> * **Docker 与配置迁移：** Docker 用户请对照新版 `deploy/docker-compose.yml` 更新卷挂载并移除旧版权限放宽配置。原有 Agent 密钥会自动迁入「设置 → 供应商与模型」；曾手动放在 `.claude/skills/` 的自建技能，请备份打包为 ZIP 后通过「项目设置 → 技能 → 导入技能」导入。

### ✨ 新功能

* **ad:** 从创建向导进入四阶段工作台并在资产中核对商品原图 ([d167769](https://github.com/ArcReel/ArcReel/commit/d1677692ebb95780d1acb4ca27d1ab84b44cb700)), closes [#4503](https://github.com/ArcReel/ArcReel/issues/4503)
* **ad:** 将广告简报保存为单集原文并保留升级分歧 ([b6dc265](https://github.com/ArcReel/ArcReel/commit/b6dc265ac77044f421230350e16f2bbe142ff562)), closes [#4503](https://github.com/ArcReel/ArcReel/issues/4503)
* **agent:** align skill icons, slash command order, and four-locale labels ([6dc41f8](https://github.com/ArcReel/ArcReel/commit/6dc41f8188db328b2889714383aef1282bd4e20f)), closes [#4511](https://github.com/ArcReel/ArcReel/issues/4511)
* **agent:** one-click official CLI install/persistence and Docker/remote OAuth UX ([#4586](https://github.com/ArcReel/ArcReel/issues/4586)) ([ba2e2d5](https://github.com/ArcReel/ArcReel/commit/ba2e2d5c1ef045e14baf9b7efa59feab46b7ac1f))
* **agent:** process group isolation, decoupled session state & viewer-aware keepalive ([#4587](https://github.com/ArcReel/ArcReel/issues/4587)) ([4300c28](https://github.com/ArcReel/ArcReel/commit/4300c28dde68a268571d1aac877a80da5419ecf8))
* **agent:** redesign model picker, effort chip, explicit mentions and Pi config ([#4583](https://github.com/ArcReel/ArcReel/issues/4583)) ([abd81f5](https://github.com/ArcReel/ArcReel/commit/abd81f5e9c5aed5f7bfce6d11288be7c21a9baec))
* **agent:** simplify Agent settings, redesign failure card & clean up 4-locale copy ([#4588](https://github.com/ArcReel/ArcReel/issues/4588)) ([bd89fcf](https://github.com/ArcReel/ArcReel/commit/bd89fcfade2b493a561060569ed3de6baa13be13))
* **agent:** support cross-engine /compact slash commands and refine skill-creator ([#4618](https://github.com/ArcReel/ArcReel/issues/4618)) ([bd44f80](https://github.com/ArcReel/ArcReel/commit/bd44f80e43ced12509cfbd64172e4e7d81fc71dd))
* **agent:** unify Agent entity, session defaults, and streaming live message test ([#4566](https://github.com/ArcReel/ArcReel/issues/4566)) ([989ef50](https://github.com/ArcReel/ArcReel/commit/989ef50940650b761f0f7055725bae311a5a1d77))
* **agent:** unify API providers, dual-plane billing, and ArcReel API sunset migration ([#4399](https://github.com/ArcReel/ArcReel/issues/4399)) ([a5afddf](https://github.com/ArcReel/ArcReel/commit/a5afddf6c1db592dd59fb2e433c5c4744651b102)), closes [#4377](https://github.com/ArcReel/ArcReel/issues/4377)
* **agent:** 优化 Harness 更新检测与维护界面，支持 Pi 一键更新及首次接入就地安装 ([#4647](https://github.com/ArcReel/ArcReel/issues/4647)) ([46f215b](https://github.com/ArcReel/ArcReel/commit/46f215bc0a3192398caaddd81e2432bcf8e5ba99))
* **agent:** 实现会话级回环 MCP、统一异步批次唤醒与单层托管编排 ([#4358](https://github.com/ArcReel/ArcReel/issues/4358)) ([0eab084](https://github.com/ArcReel/ArcReel/commit/0eab084391b38f061b1d1f60b1825bd9f852a7cc)), closes [#4303](https://github.com/ArcReel/ArcReel/issues/4303)
* **agent:** 彻底重构多引擎 Agent 运行时、安全迁移、双平面计费与 Claude Code 闭环 ([#4359](https://github.com/ArcReel/ArcReel/issues/4359)) ([b1bfd06](https://github.com/ArcReel/ArcReel/commit/b1bfd064ea7612d6bb01fd094985052220f3e9da)), closes [#4304](https://github.com/ArcReel/ArcReel/issues/4304)
* **agent:** 接入 Codex、Pi、共享 ACP / Antigravity 引擎驱动与全协议能力门控 ([#4368](https://github.com/ArcReel/ArcReel/issues/4368)) ([6f376cf](https://github.com/ArcReel/ArcReel/commit/6f376cf972a96e7c421eb3c1dc414dd3d71d4a3c))
* **Agent:** 校验并托管 Pi 完整发行包，按版本引用会话凭据 ([e70a167](https://github.com/ArcReel/ArcReel/commit/e70a16716b06c373dade50e5f8a44ebaff01b743)), closes [#4514](https://github.com/ArcReel/ArcReel/issues/4514)
* **agent:** 用五个内置技能支持分批写稿、审片与跨宿主创作 ([#4611](https://github.com/ArcReel/ArcReel/issues/4611)) ([787b5da](https://github.com/ArcReel/ArcReel/commit/787b5dad38a718f5618c589dedcf018afb029e68))
* **agent:** 统一 MCP 服务注册表、CLI 生命周期管理、跨引擎技能投影与双作用域 LLM Wiki 记忆 ([#4362](https://github.com/ArcReel/ArcReel/issues/4362)) ([127d997](https://github.com/ArcReel/ArcReel/commit/127d997ae7f21d89e1ed616682a76982ecd5762c))
* **Agent:** 重构 Agent 添加与订阅登录流程、统一三栏模型选择器并解耦会话默认配置 ([#4639](https://github.com/ArcReel/ArcReel/issues/4639)) ([37efda3](https://github.com/ArcReel/ArcReel/commit/37efda3a55dfa006f147981411222ca0ef5ed0a6))
* **agent:** 重构内嵌 Agent 面板、液态玻璃开合动效与会话级审批边界 (PR-4a) ([#4555](https://github.com/ArcReel/ArcReel/issues/4555)) ([7bc1b2f](https://github.com/ArcReel/ArcReel/commit/7bc1b2f9249922e44a779e7637fced5458949a5b))
* **assets:** 重构项目资产阶段与全局资产库，并清理旧版 canvas 与 assets 目录 (PR-4b) ([#4556](https://github.com/ArcReel/ArcReel/issues/4556)) ([f796aaa](https://github.com/ArcReel/ArcReel/commit/f796aaab2d20eea3c0f6aebb7aeda40bdcb092ac))
* **auth:** 为自托管登录页补充首次登录指引 ([#4466](https://github.com/ArcReel/ArcReel/issues/4466)) ([2de0685](https://github.com/ArcReel/ArcReel/commit/2de0685f1439441047b225f11b0af59aab95c37c)), closes [#4461](https://github.com/ArcReel/ArcReel/issues/4461)
* **dashscope:** 接入百炼可灵 V4 生图与 HappyWan 系列视频生成 ([#4464](https://github.com/ArcReel/ArcReel/issues/4464)) ([156b783](https://github.com/ArcReel/ArcReel/commit/156b7830d2c3d3702958495cdc89741b0fec04c3)), closes [#4370](https://github.com/ArcReel/ArcReel/issues/4370) [#4371](https://github.com/ArcReel/ArcReel/issues/4371)
* **desktop:** add ArcReel 1.0 Electron host, bundled runtime, remote workspaces, and CI packaging ([#4598](https://github.com/ArcReel/ArcReel/issues/4598)) ([0100d8a](https://github.com/ArcReel/ArcReel/commit/0100d8a08d92dec1a48ffb024a7a7b608a84d28e))
* **edit:** 重构多轨剪辑、内联提示词与导出缺口核对 (PR-3) ([#4552](https://github.com/ArcReel/ArcReel/issues/4552)) ([2679f1a](https://github.com/ArcReel/ArcReel/commit/2679f1aa04028e7de07fc0cb5bef396640603e14))
* **frontend:** 新工作台 Studio Glass 主题与弧光青品牌换色 ([59448c1](https://github.com/ArcReel/ArcReel/commit/59448c116accb274e5e3cee3283014ffda7b03a6)), closes [#4483](https://github.com/ArcReel/ArcReel/issues/4483)
* **frontend:** 新工作台路由、项目侧栏与四阶段列宽布局 ([3f0bb7c](https://github.com/ArcReel/ArcReel/commit/3f0bb7c1022e5c8d11ecd9ba2227c554af185111)), closes [#4488](https://github.com/ArcReel/ArcReel/issues/4488)
* **lobby:** 重构项目大厅、新建项目与项目设置套件，并统一常驻顶栏 (PR-5a) ([#4557](https://github.com/ArcReel/ArcReel/issues/4557)) ([75bdd0c](https://github.com/ArcReel/ArcReel/commit/75bdd0c91f51b90033cf9b85dcf260b6277de2a4))
* **market:** 升级一级技能市场、多文件预览、离线分享改编闭环与社区评分排序 ([#4616](https://github.com/ArcReel/ArcReel/issues/4616)) ([9be164b](https://github.com/ArcReel/ArcReel/commit/9be164b5ee9d679b07fb5381b9a3f7de96719530))
* **market:** 扩展 1.1.0 技能市场规范、统一市场浏览安装与分享流程 ([#4608](https://github.com/ArcReel/ArcReel/issues/4608)) ([2c8bb66](https://github.com/ArcReel/ArcReel/commit/2c8bb6648c60cfd3085b4804fd36a0d895aa7b62))
* **market:** 按官方服务能力和文件限额开放技能投稿 ([#4633](https://github.com/ArcReel/ArcReel/issues/4633)) ([5a538e5](https://github.com/ArcReel/ArcReel/commit/5a538e531d12d79f82242499576a2831e74541c4))
* **materials:** 统一素材存储、生成内核与 Agent/MCP 工具集 ([#4580](https://github.com/ArcReel/ArcReel/issues/4580)) ([7da1c18](https://github.com/ArcReel/ArcReel/commit/7da1c1850c8db5a6bdd0097b12f701f93eb82536))
* **mcp:** 按宿主和项目状态提供工具，合并同类操作并独立审批删集 ([#4610](https://github.com/ArcReel/ArcReel/issues/4610)) ([0fdb55e](https://github.com/ArcReel/ArcReel/commit/0fdb55ee5c2e9a1c43a12476eccb3ea9dfd931be))
* **mcp:** 统一内嵌与外部工具风险说明，分别授权视频预检与提交、时间线改名与删除 ([e058d68](https://github.com/ArcReel/ArcReel/commit/e058d685576d02912d04892ac5db8fa9baeac7c8)), closes [#4487](https://github.com/ArcReel/ArcReel/issues/4487)
* **memory:** atomic facts store, global/project toggles, 3 MCP tools & redesigned memory UI ([#4585](https://github.com/ArcReel/ArcReel/issues/4585)) ([2b2ccdc](https://github.com/ArcReel/ArcReel/commit/2b2ccdc787e0cb8feeccb2754b34f6081a802e2d))
* **project:** 从 v0.40.0 升级时保留正式脚本并报告丢弃的规划草稿 ([e25f143](https://github.com/ArcReel/ArcReel/commit/e25f143f39f09ad8bcbfaa18326ac49f4ad9e499)), closes [#4489](https://github.com/ArcReel/ArcReel/issues/4489)
* **providers:** add unified vendor grouping registry, billing_mode, and Anthropic support ([#4386](https://github.com/ArcReel/ArcReel/issues/4386)) ([8583fb0](https://github.com/ArcReel/ArcReel/commit/8583fb07de68d2c4f7218a3848e7c3de1f1eea38))
* **providers:** batch model management, direct sync, perf optimization, unified skeletons & diagnostics relocation ([#4584](https://github.com/ArcReel/ArcReel/issues/4584)) ([3cd6f9a](https://github.com/ArcReel/ArcReel/commit/3cd6f9a5be6356731072164f40d00c28f2c70cb2))
* **script:** 按镜号并发编辑正式脚本并保留修订历史 ([8447813](https://github.com/ArcReel/ArcReel/commit/8447813f18a1cbcf140c118db27954f471a12baa)), closes [#4493](https://github.com/ArcReel/ArcReel/issues/4493)
* **script:** 支持强类型剧本增量补丁、确定性源文切分与无阻塞本地上传 ([#4607](https://github.com/ArcReel/ArcReel/issues/4607)) ([f91037d](https://github.com/ArcReel/ArcReel/commit/f91037dfc765bcb23a6ed59a454be9453135bf4a))
* **script:** 统一使用纯文本提示词并从正式脚本派生台词 ([2a6cb65](https://github.com/ArcReel/ArcReel/commit/2a6cb65086b3f36f2b5d5f7758cc1c915bf31f54)), closes [#4491](https://github.com/ArcReel/ArcReel/issues/4491)
* **settings,auth:** 重构系统设置、登录页并清理旧版页面 (PR-5b) ([#4564](https://github.com/ArcReel/ArcReel/issues/4564)) ([e2d641f](https://github.com/ArcReel/ArcReel/commit/e2d641f85b2aa712900609bc1fdb755aa4665583))
* **shots:** 重构分镜审片工作台、暗房查看器与分镜图过期核对闭环 ([#4548](https://github.com/ArcReel/ArcReel/issues/4548)) ([a0401be](https://github.com/ArcReel/ArcReel/commit/a0401be008bbc1a7ef309f69331330628ae1a5db))
* **skills:** 按引擎实例发现斜杠技能快照、内置通用 skill-creator 并自动纳管项目技能 ([#4615](https://github.com/ArcReel/ArcReel/issues/4615)) ([7a94968](https://github.com/ArcReel/ArcReel/commit/7a94968874b3a2d5bb03f265263e19914b9ec703))
* **skills:** 支持全局与项目双作用域技能管理、skills.sh 检索审计与外部安装 ([#4606](https://github.com/ArcReel/ArcReel/issues/4606)) ([aac979f](https://github.com/ArcReel/ArcReel/commit/aac979fa4fc67c8ead7cc5d1002f1edd27741b46))
* **studio:** polish TaskCenterPopover, AuxiliaryModelPicker, and skill market icons ([#4617](https://github.com/ArcReel/ArcReel/issues/4617)) ([64ed86d](https://github.com/ArcReel/ArcReel/commit/64ed86d01b983201028a50948b41bab6d7402e5d))
* **studio:** real audio waveforms, source anchors, SVG usage chart & welcome canvas ([#4565](https://github.com/ArcReel/ArcReel/issues/4565)) ([78331a4](https://github.com/ArcReel/ArcReel/commit/78331a49944396ac21955a4932b10de3fd6108ad))
* **studio:** upgrade Studio Glass workbench shell, global topbar, and task center (PR-0) ([#4547](https://github.com/ArcReel/ArcReel/issues/4547)) ([a7cca3e](https://github.com/ArcReel/ArcReel/commit/a7cca3ed22741b955e1554b3b5ef6f9f23ddda7d))
* **studio:** 优化任务中心整行定位与分镜空态取景框及模型配置联动 ([#4612](https://github.com/ArcReel/ArcReel/issues/4612)) ([8089748](https://github.com/ArcReel/ArcReel/commit/808974899d8e5ef8c6baeae6ae9769ac48b3b96b))
* **studio:** 在项目 Agent 会话中完成写稿、分集和故事设定 ([#4609](https://github.com/ArcReel/ArcReel/issues/4609)) ([ccb15cb](https://github.com/ArcReel/ArcReel/commit/ccb15cb4dc89018de41db61c2e474955371de7ba))
* **studio:** 统一待处理清单与下一步、失败画布的定位返回 ([0e174cf](https://github.com/ArcReel/ArcReel/commit/0e174cf32f57ca5447babcc3af7a9ac02b6d4fa2)), closes [#4492](https://github.com/ArcReel/ArcReel/issues/4492)
* **studio:** 统一素材库界面、多候选对比与多轨剪辑 v3 ([#4581](https://github.com/ArcReel/ArcReel/issues/4581)) ([36ab53c](https://github.com/ArcReel/ArcReel/commit/36ab53c080e1481294b6f2b24610db80268dc92e))
* **studio:** 统一轻量辅助文本模型、移除整组撤销并按分集路由创作会话 ([#4614](https://github.com/ArcReel/ArcReel/issues/4614)) ([62052e2](https://github.com/ArcReel/ArcReel/commit/62052e2020fae307bdaa388d4c755d0111ed3d80))
* **studio:** 重构脚本与原文工作流、项目级原文与分集及双栏修订历史 ([#4551](https://github.com/ArcReel/ArcReel/issues/4551)) ([4dbdbc1](https://github.com/ArcReel/ArcReel/commit/4dbdbc1ac9e2030d781b037d50b6966b4c4ab7b4))
* **ui:** 创作者术语表、项目大厅与两步向导、工作台导航与设置体系治理 ([#4355](https://github.com/ArcReel/ArcReel/issues/4355)) ([2f4a2e2](https://github.com/ArcReel/ArcReel/commit/2f4a2e22a18b6fd7ee373937265ca40a82665554))
* **workbench:** 单集工作台操作收口、共享播放器字幕防遮挡与 Agent 面板展示治理 ([#4357](https://github.com/ArcReel/ArcReel/issues/4357)) ([6074049](https://github.com/ArcReel/ArcReel/commit/60740497df01e8ffd666c1999aaefacbd472f343))
* 为脚本与剪辑提供独立的修订快照与保留机制 ([a12fe2f](https://github.com/ArcReel/ArcReel/commit/a12fe2fda88de0eedf30f342468adaba0d18e76a)), closes [#4486](https://github.com/ArcReel/ArcReel/issues/4486)
* **供应商:** 按厂商和接入方案管理模型与计费，导入并校对 ComfyUI 工作流 ([58448ae](https://github.com/ArcReel/ArcReel/commit/58448aec1326bb8fe8f0956eb16a0591630d77f7)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **分镜:** 在检查器编辑参考视频文稿并核对生成时长和视频版本 ([9d93745](https://github.com/ArcReel/ArcReel/commit/9d937458eb80ced1ccf55ee0249348caa019ad63)), closes [#4506](https://github.com/ArcReel/ArcReel/issues/4506)
* **分镜:** 在舞台上用胶片条、检查器与全集网格浏览和交接镜头 ([3ed2487](https://github.com/ArcReel/ArcReel/commit/3ed24877d395c404452b0cbbfd8c0f5bbb547797)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 按镜头选用模型并按批次生成宫格联合图 ([d6572fd](https://github.com/ArcReel/ArcReel/commit/d6572fd6325a9bc5477a7b7be02cec960e3a846e)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495)
* **剪辑:** Studio 剪辑舞台提供四轨编辑、具名剪法与原生播放器预览 ([07288f8](https://github.com/ArcReel/ArcReel/commit/07288f8ba6241bc3761fd027d30ded683b3f0a7d)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 在工作台选择五种交付格式，逐段定位缺片并按镜头报价 ([fdba180](https://github.com/ArcReel/ArcReel/commit/fdba180db1425ba94465bc128eb9f5eb0b8040b4)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **剪辑:** 字幕逐条改字存为剪法覆盖，预览与交付共用同一处替换 ([3a12d27](https://github.com/ArcReel/ArcReel/commit/3a12d278d118379825967bb4e3523024aa2428f9)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 按时间线严格提交并为历史和在途渲染分存修订 ([b36161a](https://github.com/ArcReel/ArcReel/commit/b36161a665f6bf47995e9a34bf5c0f766e75e751)), closes [#4497](https://github.com/ArcReel/ArcReel/issues/4497)
* **剪辑:** 按时间线导出分镜图、分镜表和预演，按确认范围补片 ([6364bc1](https://github.com/ArcReel/ArcReel/commit/6364bc14fe33323e4fcde3c7d568471b24ff251c)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **剪辑:** 按素材版本记录轨道信息，固定片段区间并统一预览与交付时间安排 ([dd26464](https://github.com/ArcReel/ArcReel/commit/dd26464d5b728e9a1715b03b860491bc2840333f)), closes [#4498](https://github.com/ArcReel/ArcReel/issues/4498)
* **剪辑:** 预览共用服务端时间安排，保留删镜位置并标明缺片区间 ([3edbcbe](https://github.com/ArcReel/ArcReel/commit/3edbcbeb8f6fe17d3a6def4be6c014c1ab07660b)), closes [#4498](https://github.com/ArcReel/ArcReel/issues/4498)
* **原文:** 以本集为写入边界，按余段续切并保全 v22 原文 ([dcbdbe6](https://github.com/ArcReel/ArcReel/commit/dcbdbe6aad1793232fb2593d915e887befce2da8)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* **大厅:** Studio 大厅玻璃顶栏、按名搜索与四种起点新建 ([7d1a375](https://github.com/ArcReel/ArcReel/commit/7d1a3752ae0e15292e99e4b82d65b0ea52124897)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **工作台:** 在脚本页生成、续写、确认重做与撤销 ([5cced8d](https://github.com/ArcReel/ArcReel/commit/5cced8d4d8a2b7b9a8a14e234b4766fabe3ff108)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **工作台:** 在资产详情核对设定图并按本集镜号勾选补图 ([2609a96](https://github.com/ArcReel/ArcReel/commit/2609a964543122b0ad19e46fffa02b6ea475cd0e)), closes [#4496](https://github.com/ArcReel/ArcReel/issues/4496)
* **工作台:** 按写入来源刷新项目并从通知定位变更对象 ([3c3f8f8](https://github.com/ArcReel/ArcReel/commit/3c3f8f8995b339342c5a8f5cd772b1e81132322e)), closes [#4485](https://github.com/ArcReel/ArcReel/issues/4485)
* **工作台:** 标记屏内外改动，按生成批次通知并在查看后返回原处 ([30572a3](https://github.com/ArcReel/ArcReel/commit/30572a3f5538f150d7d1316cf55193f72187509d)), closes [#4507](https://github.com/ArcReel/ArcReel/issues/4507)
* **工作台:** 统一原文编辑、逐镜对照与整本续切入口 ([73e2caa](https://github.com/ArcReel/ArcReel/commit/73e2caa72476f9768a972a410b8ae1de539f35d8)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* **工作台:** 默认进入四阶段工作台并保留既有审片和设置链接 ([81630d4](https://github.com/ArcReel/ArcReel/commit/81630d4d0e030c5670e8014acf9eb51b1c338280)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* **智能体:** 保存待发消息，支持插话和从指定消息继续 ([9ff8160](https://github.com/ArcReel/ArcReel/commit/9ff8160b544b9f1acfeb4debcb75a6052f7e4502)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **智能体:** 按操作风险审批并限制委派权限 ([597db1d](https://github.com/ArcReel/ArcReel/commit/597db1d27a993f9b7631199f96517f2f9c5f5953)), closes [#4500](https://github.com/ArcReel/ArcReel/issues/4500)
* **智能体:** 新工作台会话面板、对象绑定与输入框 ([6de51bf](https://github.com/ArcReel/ArcReel/commit/6de51bfcb5b37445bf06e13991c812a8c6f3289c)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **生成:** 按任务查询当前用户在项目内的所有关联批次 ([ccb3066](https://github.com/ArcReel/ArcReel/commit/ccb3066ff44046b95d259b204897043c9202e968)), closes [#4507](https://github.com/ArcReel/ArcReel/issues/4507)
* **生成:** 统一费用估算，按目标返回任务与在途冲突回执 ([b02971f](https://github.com/ArcReel/ArcReel/commit/b02971f6a7232571c40fd33795addcde0a42cb59)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **脚本:** 按广告目标和已写时长续写并接通 Agent 写稿指引 ([2be4504](https://github.com/ArcReel/ArcReel/commit/2be450459de116122bd736f81246b13d28a158d6)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **脚本:** 按本集原文逐批写稿并支持跨任务续写和整次撤销 ([1db8bc9](https://github.com/ArcReel/ArcReel/commit/1db8bc97c2da2dfe257f8ed3cdddef46bb9b8213)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **设置:** 全局设置收拢为六页，用量统一按订阅内与按量口径显示 ([98777fe](https://github.com/ArcReel/ArcReel/commit/98777feb37bb5304dba76487e72f7ea4e8777f2a)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **设置:** 按接入来源管理 Agent，选定引擎就地安装并显式选择 MCP 范围 ([74cc853](https://github.com/ArcReel/ArcReel/commit/74cc85350ec03460333b1253a4febefb0c238873)), closes [#4514](https://github.com/ArcReel/ArcReel/issues/4514)
* **项目设置:** 在工作台内提供六部分项目设置与文件备份 ([245e653](https://github.com/ArcReel/ArcReel/commit/245e6537b152ddf092294d86b265c21a099c9890)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)


### 🐛 Bug 修复

* **agent:** remove embedded mcp prefix from external-host project tools ([ea59ec3](https://github.com/ArcReel/ArcReel/commit/ea59ec3e91de4deb6f9423a1835028276de84258)), closes [#4511](https://github.com/ArcReel/ArcReel/issues/4511)
* **agent:** remove obsolete memory index and preserve model settings and provider drafts ([#4601](https://github.com/ArcReel/ArcReel/issues/4601)) ([e71b9b9](https://github.com/ArcReel/ArcReel/commit/e71b9b9254ecfc2d82c251a151431f3eeb2be77b))
* **Agent:** 复用同一 Pi 版本的安装任务并提示无法识别的版本 ([50bf0f4](https://github.com/ArcReel/ArcReel/commit/50bf0f4de18affbad9648631013948a231cbd370)), closes [#4514](https://github.com/ArcReel/ArcReel/issues/4514)
* **Agent:** 没有兼容模型时显示本地化的供应商配置链接 ([b20bd6a](https://github.com/ArcReel/ArcReel/commit/b20bd6a20aecccaf81f01cb7b51c76a1a3d3902d)), closes [#4514](https://github.com/ArcReel/ArcReel/issues/4514)
* **agent:** 消除 macOS 进程组退出为僵尸态时的关闭异常与租约残留 ([#4645](https://github.com/ArcReel/ArcReel/issues/4645)) ([b21ddb2](https://github.com/ArcReel/ArcReel/commit/b21ddb26b5d00ae92c071fb86c5468bbc83d037d))
* **Agent:** 离开连接表单时保护账号变更并隐藏不可用的保存操作 ([564561e](https://github.com/ArcReel/ArcReel/commit/564561e5cb7bd29ed6c3919263ebd0b60970f338)), closes [#4514](https://github.com/ArcReel/ArcReel/issues/4514)
* **Agent:** 防止托管升级或租约释放回收正在保存的 CLI 路径 ([ac2d2bd](https://github.com/ArcReel/ArcReel/commit/ac2d2bdc96d212ce9f9e184f433cd3a2e5d4348d)), closes [#4514](https://github.com/ArcReel/ArcReel/issues/4514)
* **archive:** 确认导入 ZIP 后可按升级报告找到原件副本 ([429bfca](https://github.com/ArcReel/ArcReel/commit/429bfcae9f30384cd4bdd7ddb6ff94640e31a23d)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* **backend:** 修复 Agnes 2.5 首尾帧请求契约与 Windows 成片烧字幕长路径失败 ([#4462](https://github.com/ArcReel/ArcReel/issues/4462)) ([7f2d29c](https://github.com/ArcReel/ArcReel/commit/7f2d29c629e30a88a1d98746843434e243f0a4fe))
* **ci:** 修正 release-please 目录校验使用无依赖供应商清单 ([#4642](https://github.com/ArcReel/ArcReel/issues/4642)) ([ec47961](https://github.com/ArcReel/ArcReel/commit/ec47961a9f70a3485289a7141a8400e2606ceaac))
* **db:** 修复 PostgreSQL 旧库配置时间列导致的升级失败 ([#4425](https://github.com/ArcReel/ArcReel/issues/4425)) ([b59331e](https://github.com/ArcReel/ArcReel/commit/b59331e3ef8f9398c8a63086651bf8eb5e963120))
* **deps:** 修复 semver 与 uuid 告警并更新 Python 和 pnpm 依赖 ([#4563](https://github.com/ArcReel/ArcReel/issues/4563)) ([dc4358e](https://github.com/ArcReel/ArcReel/commit/dc4358e027379c39777921963548dfb6bb71f910))
* **deps:** 修复前端和文档站的 Zod 告警并更新 Streamdown 与 Python 依赖 ([#4541](https://github.com/ArcReel/ArcReel/issues/4541)) ([b8fcc50](https://github.com/ArcReel/ArcReel/commit/b8fcc50edba007b3d8a78a468b51d0dce6840180))
* **deps:** 隔离提交钩子以修复 virtualenv 告警并更新应用依赖 ([#4600](https://github.com/ArcReel/ArcReel/issues/4600)) ([fafa2ee](https://github.com/ArcReel/ArcReel/commit/fafa2ee96819171851ab5de24b49ee0c368cb996))
* **docker:** 让容器入口脚本的 PATH 隔离覆盖全部 root 阶段 ([#4571](https://github.com/ArcReel/ArcReel/issues/4571)) ([20efc3f](https://github.com/ArcReel/ArcReel/commit/20efc3f8a5806dc481a8302302347a335da5c4eb))
* **e2e:** 补齐审批事件流依赖并核对分镜排序的实读修订 ([b86ac8f](https://github.com/ArcReel/ArcReel/commit/b86ac8f2801640eadcdbef9bfd473cb1ddd242ea)), closes [#4500](https://github.com/ArcReel/ArcReel/issues/4500) [#4493](https://github.com/ArcReel/ArcReel/issues/4493)
* **export:** 为不在当前剪法中的补片镜头逐一返回回执 ([e9c2e96](https://github.com/ArcReel/ArcReel/commit/e9c2e96ae6fc916598b2737369b027b6100c9d3d)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **export:** 按所选剪辑文件签发一次性下载凭证 ([40549af](https://github.com/ArcReel/ArcReel/commit/40549aff9ad3c86b8cee098c001397e0a5e419ae)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **export:** 排他登记剪辑下载并复核有效期 ([9240d40](https://github.com/ArcReel/ArcReel/commit/9240d40f0c052199ecf7d8129dd6dc4cd985a35d)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **generation,assets,market:** 补齐估算跳过明细、批量编辑占用跳过与市场代理引导 ([#4638](https://github.com/ArcReel/ArcReel/issues/4638)) ([009d947](https://github.com/ArcReel/ArcReel/commit/009d9479cef80e53adceed59d0598781a2362979))
* **market:** 串行化 PostgreSQL 端点投稿写入并放行内置技能副本校验 ([#4622](https://github.com/ArcReel/ArcReel/issues/4622)) ([f05025a](https://github.com/ArcReel/ArcReel/commit/f05025adb2ca0db8b4db39b1f1e25fbb86f45203))
* **market:** 引用行尾匹配停在注释前缀以继续扫描同行注释 ([#4625](https://github.com/ArcReel/ArcReel/issues/4625)) ([71132ad](https://github.com/ArcReel/ArcReel/commit/71132adb85df57915fc93529b206c0b2fdd24d89))
* **market:** 放行单行调用参数中的动态 f-string 并恢复长占位符扫描 ([#4630](https://github.com/ArcReel/ArcReel/issues/4630)) ([ffa0892](https://github.com/ArcReel/ArcReel/commit/ffa0892b74a5ee6e5626a779e7efd31467a85a53))
* **market:** 消除单行注释重复扫描与前缀字面量漏检并原子化测试写盘 ([#4624](https://github.com/ArcReel/ArcReel/issues/4624)) ([0a2322e](https://github.com/ArcReel/ArcReel/commit/0a2322ee8211778a577bb7ac3334310373d581b9))
* **market:** 消除多行占位符行尾查找的平方扫描并支持行内代码条件表达式 ([#4631](https://github.com/ArcReel/ArcReel/issues/4631)) ([53f3b20](https://github.com/ArcReel/ArcReel/commit/53f3b20e5c011bd8777cefdea27e08c12727b52d))
* **market:** 消除密钥扫描函数调用分支回溯并拦截格式化字面量 ([#4623](https://github.com/ArcReel/ArcReel/issues/4623)) ([8af035a](https://github.com/ArcReel/ArcReel/commit/8af035a5125ee514b86123cf5548d985623abe5b))
* **market:** 消除未闭合占位符平方扫描与动态 f-string 凭证误报 ([#4628](https://github.com/ArcReel/ArcReel/issues/4628)) ([b3ae622](https://github.com/ArcReel/ArcReel/commit/b3ae622d5f8070e984a997afc36f79845ddea90d))
* **planning,models:** 修复首次创作语言遵循与自定义视频模型时长输入限制 ([#4468](https://github.com/ArcReel/ArcReel/issues/4468)) ([548133f](https://github.com/ArcReel/ArcReel/commit/548133f2e9a31d04f21e624d4118dc455495e9de)), closes [#4465](https://github.com/ArcReel/ArcReel/issues/4465)
* **providers:** 保留 ComfyUI 重匹配结果与离开后的工作流重试入口 ([91f10b8](https://github.com/ArcReel/ArcReel/commit/91f10b882caa57a28d4b825fbd5b7491b97f3b47)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **release:** resolve four ArcReel 1.0 pre-release P1 defects ([#4648](https://github.com/ArcReel/ArcReel/issues/4648)) ([87f0357](https://github.com/ArcReel/ArcReel/commit/87f03578b583199189cd9fc5cb1ed4dba871a125))
* restore Windows runtime defaults and scale Studio layouts for 4K ([#4568](https://github.com/ArcReel/ArcReel/issues/4568)) ([e9d88a7](https://github.com/ArcReel/ArcReel/commit/e9d88a792dee53983f03ff3dbbcdd9f4dc854dae))
* **storyboard:** 避免同集分镜图并行生成时因产物回写误报剧本变化 ([#4637](https://github.com/ArcReel/ArcReel/issues/4637)) ([428f85d](https://github.com/ArcReel/ArcReel/commit/428f85d556e9db939633dd2d756f6f706d92935d)), closes [#4454](https://github.com/ArcReel/ArcReel/issues/4454)
* **studio:** backfill local media duration and fix workbench regressions ([#4582](https://github.com/ArcReel/ArcReel/issues/4582)) ([f91ba2e](https://github.com/ArcReel/ArcReel/commit/f91ba2e88cf0d0f7f1253ad24d1b9d53bcacff2c))
* **studio:** 历史写入冲突后重新对照最新稿并清除旧确认 ([102a5b8](https://github.com/ArcReel/ArcReel/commit/102a5b8ca923638c4530d5a1e97afcc123cd5dae)), closes [#4493](https://github.com/ArcReel/ArcReel/issues/4493)
* **studio:** 在项目工作台显示并按版本确认升级报告 ([8ce2288](https://github.com/ArcReel/ArcReel/commit/8ce22885d8945007e67e5ff5fc9661b2544c6905)), closes [#4516](https://github.com/ArcReel/ArcReel/issues/4516)
* **studio:** 恢复任务中心耗时读数并收敛运行时常驻上下文 ([#4604](https://github.com/ArcReel/ArcReel/issues/4604)) ([2cad145](https://github.com/ArcReel/ArcReel/commit/2cad14500d8b6f5ae9baec7205d403a7de3cf1d3))
* **studio:** 提高顶栏「下一步」和「返回原处」悬停时的文字对比度 ([f677b54](https://github.com/ArcReel/ArcReel/commit/f677b5488d93db4f84d90ac04923a1360b6cc88c)), closes [#4492](https://github.com/ArcReel/ArcReel/issues/4492)
* **video:** 已生成的视频下载失败后可重取原任务结果 ([c99e9f3](https://github.com/ArcReel/ArcReel/commit/c99e9f3377fb05f4b19ce76e014d25747b965b7e)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **会话:** 保留失败计划的错误详情并允许展开嵌套子 Agent ([b505bdb](https://github.com/ArcReel/ArcReel/commit/b505bdb3228e7031e1ef38077846da85c9f5c033)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **会话:** 保留所选引擎并提示重试模型加载与收藏失败 ([744b4e5](https://github.com/ArcReel/ArcReel/commit/744b4e5f92ef7bddccce8cfb3e01a3fc0f2b243f)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **会话:** 区分同一连接下的模型并保留最近的有效计划 ([6497f4e](https://github.com/ArcReel/ArcReel/commit/6497f4e389ec987868356e9bbc468c49cb9b9131)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **会话:** 发送结果不明时向在线窗口同步已保留的消息 ([4f65260](https://github.com/ArcReel/ArcReel/commit/4f652607dcaf550bb99a60b9575560c72da0e557)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **会话:** 在写入运行状态前记录普通投递的同步接纳回执 ([e4dac5c](https://github.com/ArcReel/ArcReel/commit/e4dac5c9fdb7d87202b9d8e1defaa9074672626e)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **会话:** 在接纳回执首次写入失败后按原消息补记历史 ([20d8807](https://github.com/ArcReel/ArcReel/commit/20d88076e2ef14f19cc487972858b09f05dbadce)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **会话:** 已入历史的插话不再阻止切档和分支 ([586019a](https://github.com/ArcReel/ArcReel/commit/586019ad887154847b108c49ba762ed501a9a085)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **会话:** 按地址保留草稿和引用并核对排队版本与迟到活动 ([82ee0af](https://github.com/ArcReel/ArcReel/commit/82ee0af4cee4468492d974cbf27ce649688a3a54))
* **会话:** 按接纳顺序补写消息并从队列移除已入历史的消息 ([7cd8600](https://github.com/ArcReel/ArcReel/commit/7cd8600fcdfde7296b5834d8677d5dc387d4d21f)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **会话:** 按消息引用保留图片、排队改字与延迟接纳的集号 ([ca06474](https://github.com/ArcReel/ArcReel/commit/ca06474fcba7eef1c09dc4d3c208579ebb5fe188)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **会话:** 清理已接纳消息暂时失败时继续显示回复 ([db3d6da](https://github.com/ArcReel/ArcReel/commit/db3d6daa9886eb0f09e146f308153904971ea0b7)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **会话:** 短暂写入失败后仍按先用户后回复的顺序显示排队消息 ([0ca2362](https://github.com/ArcReel/ArcReel/commit/0ca236251b806553fbd9cd83110d3dfeabeb8b47)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **会话:** 重开后按接纳顺序补写插话，清理残行失败仍可继续发送 ([2ca528d](https://github.com/ArcReel/ArcReel/commit/2ca528d78c08a21e88ff1ca5c09357b3ebae53e7)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **会话:** 首次接纳后将余稿与冻结引用交给新会话 ([138629b](https://github.com/ArcReel/ArcReel/commit/138629bedec0ad1b485f6b65a8661cee39d55c04)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **供应商:** 切换分区或接入方案后保留用户选择 ([bb91607](https://github.com/ArcReel/ArcReel/commit/bb91607075625951abf7e90f1af80d8791153490)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **供应商:** 刷新凭证和接入方案时保留当前草稿 ([bcd157a](https://github.com/ArcReel/ArcReel/commit/bcd157ac5c233c1f7088385f174188fd46c272de)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **供应商:** 在当前登录会话内保留离页后的工作流结果 ([15dfd05](https://github.com/ArcReel/ArcReel/commit/15dfd054b93e3ac9d7232af1a53b2f1840138b14)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **供应商:** 导入工作流后等到能涵盖本次保存的目录刷新 ([336b831](https://github.com/ArcReel/ArcReel/commit/336b8317a499293b3c8fe848a98393810b267317)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* 保留连续覆盖端点后最新保存的定义 ([c7b5755](https://github.com/ArcReel/ArcReel/commit/c7b5755f4751ba3e203ffdbe7e080c0f423829fe)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **写稿:** 完稿后手动补齐追加段也更新续写位置 ([429caaf](https://github.com/ArcReel/ArcReel/commit/429caaf6f4344ca5b02b0a6505ba01d434cb9790)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **写稿:** 拆镜换号后按全文核对断点两侧的摘录 ([15db7f9](https://github.com/ArcReel/ArcReel/commit/15db7f9519752ba21c76d6c8af758610135f4f92)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **写稿:** 核对每批落稿前的摘录，手动补齐后只续新增原文 ([b7d3c55](https://github.com/ArcReel/ArcReel/commit/b7d3c55fe7ee60bbcb29a8fe6df7eaa510b0fc68)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **写稿:** 续写时保留手改镜头已覆盖的后文 ([44d2620](https://github.com/ArcReel/ArcReel/commit/44d2620fd6085d934ec160a0a71a6f6811c838f2)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **写稿:** 补提示词后回执按首次写入顺序列出镜号 ([6705faa](https://github.com/ArcReel/ArcReel/commit/6705faab13ddd9043c36f01c43a9f5320f44742c)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **分镜:** 任务占用变化后刷新报价，写入后等待读回再换镜 ([c1c070a](https://github.com/ArcReel/ArcReel/commit/c1c070a825eb1edd27a38c1dbf1d505400e6c52e)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495) [#4505](https://github.com/ArcReel/ArcReel/issues/4505) [#4506](https://github.com/ArcReel/ArcReel/issues/4506) [#4507](https://github.com/ArcReel/ArcReel/issues/4507)
* **分镜:** 只切分作者审阅过的联合图，换图后保留原镜头 ([3a79968](https://github.com/ArcReel/ArcReel/commit/3a79968931f5b44dd4cec9a7eceff913994c15a1)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 只把已放行的前镜计入后镜参考和报价 ([b215ac8](https://github.com/ArcReel/ArcReel/commit/b215ac86dd5a664463a43387535a18642b713a87)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495)
* **分镜:** 在单镜、批量估算和交接中标明缺少分镜图提示词 ([7675ce7](https://github.com/ArcReel/ArcReel/commit/7675ce7ed03cf0cc83c7ac05dc15f18dc9d3a669)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* **分镜:** 在按需工作流程中保留新图审阅入口 ([fe1cf64](https://github.com/ArcReel/ArcReel/commit/fe1cf64e0259ebf27f1534af2fe918a34b5c0d40)), closes [#4511](https://github.com/ArcReel/ArcReel/issues/4511)
* **分镜:** 审片时收起全集并让放大查看跟随当前视频 ([c42f19a](https://github.com/ArcReel/ArcReel/commit/c42f19ad9f477796352be965df067f741240dd54)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* **分镜:** 按待处理事项选择动作并区分宫格预览与历史 ([5cfacb6](https://github.com/ArcReel/ArcReel/commit/5cfacb6f178df317f752a169a43edf00efc53c72)), closes [#4511](https://github.com/ArcReel/ArcReel/issues/4511)
* **分镜:** 按真机走查修正胶片条、检查器与查看器细节 ([8b44477](https://github.com/ArcReel/ArcReel/commit/8b4447776744a32965ca19ccf357cf894238f2cb)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 收起广告宫格入口并允许原位重试失败的估算 ([de4e71c](https://github.com/ArcReel/ArcReel/commit/de4e71c30da49b06cafdcf64b4f38363c90f37c4)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495) [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 明确镜头视频模型类型并为多语引用列表留足宽度 ([e73c947](https://github.com/ArcReel/ArcReel/commit/e73c94774ef4c8bbb4a81ad3a56a1e277db1fda3)), closes [#4506](https://github.com/ArcReel/ArcReel/issues/4506)
* **分镜:** 查看历史版本时保留当前镜头并核对可选版本 ([98c9d2b](https://github.com/ArcReel/ArcReel/commit/98c9d2b0daa55884b40f8b514e7770ef00471be1)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 模型配置读取失败后换镜即重读，不必离开检查器 ([50b6627](https://github.com/ArcReel/ArcReel/commit/50b6627efc3805da8e653c330b33c6b2649c1fee)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 滑动对比的两层铺满查看区，不随图片高度撑开 ([c3b3297](https://github.com/ArcReel/ArcReel/commit/c3b32979c24840994d820e80724619369f20e3b2)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 视频加载期间放大也保留审片位置 ([8622827](https://github.com/ArcReel/ArcReel/commit/86228273560d447673160c82d9740ddde0ec34ba)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* **分镜:** 视频对比只提供单个与并排，审阅对话框锁定打开时的图，冲突后刷新读模型 ([34688d6](https://github.com/ArcReel/ArcReel/commit/34688d6d23ad87dac69bba2a80aeccab31b0a059)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 草稿保存避开无关修订冲突并在网格内提供筛选 ([f072525](https://github.com/ArcReel/ArcReel/commit/f0725250484253ab3431a40110c30d6d8a773aaa)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 草稿只留真实差集，冲突改由作者采用，保存拆镜共用在途与写后刷新门控 ([5ee7497](https://github.com/ArcReel/ArcReel/commit/5ee7497989243e08e12e17a4282fe053bb5a8f79)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 长集深链时胶片条滚到当前镜头，滚轮可横滚，网格打开即见当前镜头 ([a2dc958](https://github.com/ArcReel/ArcReel/commit/a2dc95827c149f21b3a892dd05d4788afc0be3be)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 防止模型改名提交前在已扫描项目中写入旧引用 ([01b3af4](https://github.com/ArcReel/ArcReel/commit/01b3af42293720ab9cd17c5f97876b4090242845)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495)
* **分集:** 升级后可先补齐当前文件的余段再切下一份 ([aa26c49](https://github.com/ArcReel/ArcReel/commit/aa26c491ba330421a17fb56684a7db56f9a72e79)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* **创作:** 保护原文和续切进度并按写稿断点补缺 ([bab8d75](https://github.com/ArcReel/ArcReel/commit/bab8d757cfb7fe21ed7c16a3543a8393b6084bfc)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502) [#4503](https://github.com/ArcReel/ArcReel/issues/4503) [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **删集:** 只统计正式剪辑时间线并统一提示导出文件 ([05b0ab0](https://github.com/ArcReel/ArcReel/commit/05b0ab010d7b1a51b0aab5268507bd845198b7d0)), closes [#4497](https://github.com/ArcReel/ArcReel/issues/4497) [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **前端:** 限制统一生成请求只能从入队动作层提交 ([cfac6c7](https://github.com/ArcReel/ArcReel/commit/cfac6c7f6edd66fd9a4b7332c7704fc8d65d5959)), closes [#4496](https://github.com/ArcReel/ArcReel/issues/4496)
* **剪辑:** 保持性能基准可在生成本地视频前装配时间线 ([c0db170](https://github.com/ArcReel/ArcReel/commit/c0db1703d2ee5f590f264727653bb47b5897e99d)), closes [#4498](https://github.com/ArcReel/ArcReel/issues/4498)
* **剪辑:** 保留导出选择并按文件所属修订下载分镜成果 ([60b182f](https://github.com/ArcReel/ArcReel/commit/60b182fb6f5804b1e581f8b0862fc4ad9cf469bd)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **剪辑:** 其他剪法刷新后仍可下载已核实的导出版本 ([6180c06](https://github.com/ArcReel/ArcReel/commit/6180c067249daf2d42fc883cff30a33b4f965570)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **剪辑:** 其他窗口删除当前剪法后保留输入和冲突草稿 ([4d06a3c](https://github.com/ArcReel/ArcReel/commit/4d06a3ce7ca6461336114eb909173b8d120188e6)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 删除剪辑时间线时提示全部修订和导出文件随之移入回收站 ([cc86596](https://github.com/ArcReel/ArcReel/commit/cc8659609f2c58ae1d92a55a95f3ea640b37e58a)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 删除提示明确回收站保留 30 天 ([3489095](https://github.com/ArcReel/ArcReel/commit/348909530d20867360d6c12d79ba611c71fb469b)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 区分分割与复用，按实际素材区间对齐四轨和字幕 ([f4dd489](https://github.com/ArcReel/ArcReel/commit/f4dd48934e8d9a72aaf5d0ca73bd4ee72b09d211)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 四轨播放头与片段内容同源，宽屏片段号不再被裁切 ([19f0bfc](https://github.com/ArcReel/ArcReel/commit/19f0bfc281f99628729c51a14ba88fd79502734e)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 在提交时核对字幕原句并恢复已回滚的渲染引用 ([c6464d8](https://github.com/ArcReel/ArcReel/commit/c6464d85d2f0e78f0528c2d2ef09e0cb0fac733c)), closes [#4497](https://github.com/ArcReel/ArcReel/issues/4497) [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 字幕改字按片段与镜头内句序定位，只改选中的一句 ([c9f1965](https://github.com/ArcReel/ArcReel/commit/c9f1965aff6b9cad91e41d694707ad688949aa32)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 字幕检查器按片段与句序改字，未保存输入与读失败时的草稿受离开保护 ([f1e99e5](https://github.com/ArcReel/ArcReel/commit/f1e99e513298994f086e9ca6be088245820630ee)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 导出弹窗列出影响当前格式的问题，并修复剪映首页卡片、余额不足提示与配音计价 ([#4649](https://github.com/ArcReel/ArcReel/issues/4649)) ([f48ac21](https://github.com/ArcReel/ArcReel/commit/f48ac21c97a62a0a5639a2cb06a74e41f20887a7))
* **剪辑:** 将分镜导出纳入入队 API 调用约束 ([6f73f8c](https://github.com/ArcReel/ArcReel/commit/6f73f8ce0f083e1b2c41963177022d1be1c4dff4)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **剪辑:** 按开始编辑时的修订保存，保留冲突草稿并复用预览音轨 ([1849f25](https://github.com/ArcReel/ArcReel/commit/1849f25a61d15b4ea0d3076d5eabf23324dfecf5)), closes [#4497](https://github.com/ArcReel/ArcReel/issues/4497) [#4498](https://github.com/ArcReel/ArcReel/issues/4498) [#4499](https://github.com/ArcReel/ArcReel/issues/4499) [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **剪辑:** 支持用键盘聚焦和选中四轨内容 ([4b08d78](https://github.com/ArcReel/ArcReel/commit/4b08d78550f0f0f7155aa121b9e37488cb9f25cd)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 收起检查器时保留字幕输入，按开始改字时的修订保存 ([f0726fc](https://github.com/ArcReel/ArcReel/commit/f0726fccb6a8045aaddb8da3b20c37e0a606a8ee)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 数据库恢复后释放确认入队失败的修订引用 ([890ee1f](https://github.com/ArcReel/ArcReel/commit/890ee1fff7f74b4fd355a781e1027fcef96de9f5)), closes [#4497](https://github.com/ArcReel/ArcReel/issues/4497)
* **剪辑:** 用正式稿写入时间核实旧片段与首版视频的同秒顺序 ([f5749f9](https://github.com/ArcReel/ArcReel/commit/f5749f9da19c59d0d7af82b3bd75626d15454211)), closes [#4498](https://github.com/ArcReel/ArcReel/issues/4498)
* **剪辑:** 素材库收窄后仍可上传和放置音乐 ([beb88ab](https://github.com/ArcReel/ArcReel/commit/beb88ab2aa09bc3fe047aa6579c4385c6ad0930e)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 补偿终态渲染引用并在删集时保护在途修订 ([7c87149](https://github.com/ArcReel/ArcReel/commit/7c87149b432571ebd0c80180f5d5e54088bf1b3b)), closes [#4497](https://github.com/ArcReel/ArcReel/issues/4497)
* **剪辑:** 补片入队时复核剪法修订和仍缺视频的镜头 ([ae0b08a](https://github.com/ArcReel/ArcReel/commit/ae0b08aa802eb2bf9c86341b5c03161435b5701f)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **剪辑:** 让升级项目中已有的分镜图可用于导出和预演 ([#4636](https://github.com/ArcReel/ArcReel/issues/4636)) ([fda68fe](https://github.com/ArcReel/ArcReel/commit/fda68fefb39b4e97fe810af899e0246c2c8833ad)), closes [#4544](https://github.com/ArcReel/ArcReel/issues/4544)
* **剪辑:** 详情按实际切点列出字幕并保留被裁掉的改字 ([e0ecd54](https://github.com/ArcReel/ArcReel/commit/e0ecd548fac2eb305434aa2cafe0e67326c6576f)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 跟随定位更新检查器，读回失败时保留重试入口 ([1e8d13d](https://github.com/ArcReel/ArcReel/commit/1e8d13dfe2693964b197af746b4cf1c673486a0b)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 返回时打开音乐库，修剪短片段后结束手势并恢复预览 ([40957ef](https://github.com/ArcReel/ArcReel/commit/40957efb9a922c9915a46e1bbad241a0b3112a1b)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 选中片段或音乐后可直接按键删除 ([0ba9fa8](https://github.com/ArcReel/ArcReel/commit/0ba9fa8d1296f9e693e69de78020ede9979d0fa0)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 避免系统组合键误分割或删除片段 ([635d5f3](https://github.com/ArcReel/ArcReel/commit/635d5f30a4113178d9ce7a128f9ed1ee18f3ae05)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 重选原件时补测时长，避免清缓存后重复补片 ([fad8e10](https://github.com/ArcReel/ArcReel/commit/fad8e103bbd3035391737cabe2d5c7da6e9bffb8)), closes [#4498](https://github.com/ArcReel/ArcReel/issues/4498)
* **升级:** 工作台和备份导入仅返回可公开的升级原因 ([6fe3453](https://github.com/ArcReel/ArcReel/commit/6fe34536e9c518b28ff591e475676f5f7baf383c)), closes [#4516](https://github.com/ArcReel/ArcReel/issues/4516)
* **原文:** 在认领前退役依赖旧切分区间的规划任务 ([8f92abe](https://github.com/ArcReel/ArcReel/commit/8f92abe7ed0086430fdaffcd9d22dae1badb3a89)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* **原文:** 替换未切整本时在原位置更新显式类型 ([e5fecb3](https://github.com/ArcReel/ArcReel/commit/e5fecb3987a0da05a990203ca2a3beaded176896)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* **原文:** 核对只读工具、歧义原件与续切提示，清理旧入口 ([7a5fe14](https://github.com/ArcReel/ArcReel/commit/7a5fe14039910082648c8661d7e6f8521de33195)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* **原文:** 首次导入共用文件角色和故事设定失败指引 ([c5e0154](https://github.com/ArcReel/ArcReel/commit/c5e0154ae73b9a67f352e5cfaf7063e2b4a27037)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* **参考视频:** 保留并发插入冲突并同步其他镜头的能力 ([37061ca](https://github.com/ArcReel/ArcReel/commit/37061ca1910636dd705203f7d8e3fe6483529751)), closes [#4493](https://github.com/ArcReel/ArcReel/issues/4493)
* **参考视频:** 按实际发送的角色音频复用在途任务 ([0a97a11](https://github.com/ArcReel/ArcReel/commit/0a97a11551ac3dbbdf9f688c79ea3544ea2e6346)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **参考视频:** 新增时返回同版单元列表并区分移动目标缺失 ([5a99f76](https://github.com/ArcReel/ArcReel/commit/5a99f76ef731a93d4b1b98ce2a28c7a0026d017b)), closes [#4493](https://github.com/ArcReel/ArcReel/issues/4493)
* **参考视频:** 逐图提交时沿用画外角色的原稿音频摘要 ([a4a2d65](https://github.com/ArcReel/ArcReel/commit/a4a2d6596d5c65789e05403d688719560cd6964c)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **回收站:** 恢复旧镜头时保留冲突台词原件和升级报告 ([cf41bb4](https://github.com/ArcReel/ArcReel/commit/cf41bb47f032c1c1ba01fe035d6e802e233aaa7f)), closes [#4489](https://github.com/ArcReel/ArcReel/issues/4489) [#4491](https://github.com/ArcReel/ArcReel/issues/4491)
* **大厅:** 从设置返回后及时显示恢复的项目 ([daac2b4](https://github.com/ArcReel/ArcReel/commit/daac2b4c1033c23cfb6a197432351cc64737f603)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 写后项目列表超时可重试并忽略迟到结果 ([6297ea4](https://github.com/ArcReel/ArcReel/commit/6297ea47d030cd66e5fb273e3c61b22ac58a4fd7)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 切页隐藏新建弹窗时立即接管结果通知 ([6354c8f](https://github.com/ArcReel/ArcReel/commit/6354c8f2b97f48ccd1f79ca9d99e3d49423524c5)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 创建完成后返回大厅可操作并显示最新集数 ([4775009](https://github.com/ArcReel/ArcReel/commit/47750092b6e5d4f3511849950ba8d168535dd73c)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 区分同名卡片并校验首次和再次进入项目的分集 ([d986c36](https://github.com/ArcReel/ArcReel/commit/d986c3667a80e1961a5a93b15e08657087c93364)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 在项目锁内复用起稿首集并提示离页后的原文结果 ([01b144b](https://github.com/ArcReel/ArcReel/commit/01b144be8524dcd1acc44aa80fdb4ff0259f1b21)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 导入与升级修复共同等待最新项目列表 ([15a9ec1](https://github.com/ArcReel/ArcReel/commit/15a9ec1104b52438892ce19bc87dfd057bfaaefa)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 按实际接纳的消息定位活跃会话并隔离已删除项目 ([c1207ca](https://github.com/ArcReel/ArcReel/commit/c1207cac10ac823eb0bd6bd6ba314ce7e9fb8a0b)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 独立刷新任务与会话并校验活跃会话响应 ([a86414c](https://github.com/ArcReel/ArcReel/commit/a86414c161029936ef05cb3932a56d63709e5d37)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 离开新建项目时保护草稿并避免意外创建 ([27c0ee1](https://github.com/ArcReel/ArcReel/commit/27c0ee11cda078a94d39ae8f6a7d91afc6a25e78)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 离页后可从通知核对建集和原文导入结果 ([03d6524](https://github.com/ArcReel/ArcReel/commit/03d6524a0a025062e17266b793a4c799e4652b7a)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 说明如何在部署配置中开启登录 ([8a8a515](https://github.com/ArcReel/ArcReel/commit/8a8a5151def7a72bace087bf9dc745c90096b57b)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **大厅:** 读取项目后重新核对活跃会话归属 ([489bdda](https://github.com/ArcReel/ArcReel/commit/489bddaa569084ae0a8261c3854a224e9487e6a2)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **审批:** 工作区更新后按原目标刷新生成估算 ([5f2f580](https://github.com/ArcReel/ArcReel/commit/5f2f58097f8f0085d7447c42402cec8d0221e8d6)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **审批:** 按分镜图出图方式估算并说明缺少的提示词 ([bd4fcaf](https://github.com/ArcReel/ArcReel/commit/bd4fcaf8a7cc1fb1a3e51448d90cac957183cfb2)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* **审片:** 打开旧剪辑链接时定位到指定片段并保留片内时间 ([42eed62](https://github.com/ArcReel/ArcReel/commit/42eed62354cc7e39e2d763dfc71323ea700fb3b9)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* **审片:** 补全时间线和重开会话时保留审片位置 ([83bfbb0](https://github.com/ArcReel/ArcReel/commit/83bfbb07439d5429f3c9c2fabef28e5c5d38d1e6)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* 宫格整批受阻时审批卡不再估算未提交的镜头 ([3633c3e](https://github.com/ArcReel/ArcReel/commit/3633c3ef8a604668f965cb0fec3343fcf882d873)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* **宫格:** 重做和排队时按镜头模型校验，混用模型时提示重新分组 ([6d10cf4](https://github.com/ArcReel/ArcReel/commit/6d10cf4ed5450278c7f5cf6177b7b82947556c7d)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495)
* **导出:** 分镜文件换版后保留弹窗并提示重新下载 ([0627e8b](https://github.com/ArcReel/ArcReel/commit/0627e8b968aa428e3f24511fb2df1acb4139f702)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **工作台:** 从通知定位并返回原镜头，修正侧栏让位和空白集状态 ([cb1382e](https://github.com/ArcReel/ArcReel/commit/cb1382eed8426f0808c8eeecd6abfd3eccef3081))
* **工作台:** 保留已提交的模型改名和导入结果，避免联合图重复高亮 ([f530165](https://github.com/ArcReel/ArcReel/commit/f530165b94c06bb9be2da4bcaf042d4f51bedf4f)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495) [#4496](https://github.com/ArcReel/ArcReel/issues/4496) [#4507](https://github.com/ArcReel/ArcReel/issues/4507)
* **工作台:** 允许重试片段定位并优先显示新通知的镜头 ([af8da05](https://github.com/ArcReel/ArcReel/commit/af8da0585948e56d54a1edaaaf804db4ecdc0dfd))
* **工作台:** 外来剪辑改动按时间线提示，不打亮正在编辑的另一条剪法 ([f302cfe](https://github.com/ArcReel/ArcReel/commit/f302cfed6f7d902f0e64b5778656088c226d78bb)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **工作台:** 定位资产时保留名称中的百分号编码文本 ([047711d](https://github.com/ArcReel/ArcReel/commit/047711d09306214fd26d1ba0a70f1f97a1923ddf))
* **工作台:** 将写稿登记为入队接口并恢复分集规划标记 ([cde24d5](https://github.com/ArcReel/ArcReel/commit/cde24d5a9e3bf72bc2fc9695ddda979cae59c83a)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **工作台:** 屏外改动滚入视野时提示并定位抽屉内的造型 ([f188ecd](https://github.com/ArcReel/ArcReel/commit/f188ecd3a2389fc9d5bb98d1af7689ebbb564fa5)), closes [#4507](https://github.com/ArcReel/ArcReel/issues/4507)
* **工作台:** 恢复任务通知、加载重试和抽屉键盘操作 ([c570378](https://github.com/ArcReel/ArcReel/commit/c5703782bac2541ed3dc1a39dc4e1fbab27b3cec))
* **工作台:** 恢复项目摘要性能探针并统一脚本规划模式解析 ([5ffb9e9](https://github.com/ArcReel/ArcReel/commit/5ffb9e98d6fde855bc7d4436b4e26c497dca2ca2))
* **工作台:** 按估算范围提交镜头并保留逐项回执与版本确认 ([f7e149c](https://github.com/ArcReel/ArcReel/commit/f7e149cd7b78c75387bb1bdf699a97afdced4751)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495) [#4496](https://github.com/ArcReel/ArcReel/issues/4496) [#4505](https://github.com/ArcReel/ArcReel/issues/4505) [#4506](https://github.com/ArcReel/ArcReel/issues/4506) [#4507](https://github.com/ArcReel/ArcReel/issues/4507)
* **工作台:** 按可执行镜头估算联合图，保留跨项目回执和模型改名结果 ([6decc45](https://github.com/ArcReel/ArcReel/commit/6decc45fc181aca92a4bc95303e69ae0e8e60159)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495) [#4496](https://github.com/ArcReel/ArcReel/issues/4496) [#4505](https://github.com/ArcReel/ArcReel/issues/4505) [#4506](https://github.com/ArcReel/ArcReel/issues/4506) [#4507](https://github.com/ArcReel/ArcReel/issues/4507)
* **工作台:** 按字段合并原文冲突并在确认写入和刷新后开放后续操作 ([b165b04](https://github.com/ArcReel/ArcReel/commit/b165b04e3e36cbb18ee30942d24d0e2059c0d6e1)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* **工作台:** 旁观窗收到联合图任务终态时补报后续批次 ([cf019ff](https://github.com/ArcReel/ArcReel/commit/cf019ff76b10282c2f55535a15a3613390407d6c)), closes [#4507](https://github.com/ArcReel/ArcReel/issues/4507)
* **工作台:** 本机偏好无法保存时仍可进入项目和切换分集 ([6ea0319](https://github.com/ArcReel/ArcReel/commit/6ea03191f5c9d65418a5357ee73b6c00499deaeb)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **工作台:** 查看通知时将目标镜头滚入可见区域 ([83bfaad](https://github.com/ArcReel/ArcReel/commit/83bfaadced27d7aa59d6256ae60c2471968a0c68))
* **工作台:** 标明首次导入与辅助续切价格并提高按钮悬停对比度 ([e0d010f](https://github.com/ArcReel/ArcReel/commit/e0d010fa7a03f2c127402c26218fc765c6ab1a69)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502) [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **工作台:** 用最新时间线定位片段并修正列宽与品牌色恢复 ([7dee794](https://github.com/ArcReel/ArcReel/commit/7dee794c72e7657c85caecd1c28a20185598268f))
* **工作台:** 补报复用同一任务的后续批次和新增镜头 ([22ed08d](https://github.com/ArcReel/ArcReel/commit/22ed08d03dcf82c2d6726685f66b3e24d80429ae)), closes [#4507](https://github.com/ArcReel/ArcReel/issues/4507)
* **工作台:** 项目首页跳转首集时不预读整本余段 ([b57b522](https://github.com/ArcReel/ArcReel/commit/b57b522494ec728428df831fd428409fe063a75e)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* 恢复单集时保留冲突脚本原件，统一待处理清单与退役工具提示 ([cc9faca](https://github.com/ArcReel/ArcReel/commit/cc9facaab6486492ae7322e651ca7e0a7201fc02))
* **投递:** 补写已接纳的消息并在认领竞争后重读队首 ([62e4deb](https://github.com/ArcReel/ArcReel/commit/62e4deb9a59d5b2c7a9a02f384c42f2b863a9402)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* 按工作台所选文件版本下载成片和剪映草稿 ([4e2bfee](https://github.com/ArcReel/ArcReel/commit/4e2bfeeb5fa96af946942dd393ecca8077d90ea6)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* 按方舟视频输入给出拒审建议并修复素材库凭证绑定 ([#4365](https://github.com/ArcReel/ArcReel/issues/4365)) ([718c1cf](https://github.com/ArcReel/ArcReel/commit/718c1cfe67587edc656f9d11d3186c23aa14c972))
* **智能体:** 停止或改写消息时撤销已中断回合的待审批请求 ([0a6f46e](https://github.com/ArcReel/ArcReel/commit/0a6f46ec5a915ef7a74ce86b795d783cdefecabb)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **智能体:** 审批卡的设定图对象显示类型与名称 ([2cd15ab](https://github.com/ArcReel/ArcReel/commit/2cd15ab3a534c2f4a2c2c3379e6e4c56d3109ee2)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **智能体:** 审批定位到具体造型，收藏状态与写入结果保持一致 ([df292cd](https://github.com/ArcReel/ArcReel/commit/df292cde59646aaa92ed2fa00bf0ece552ea6a0a))
* **智能体:** 审批明细说明设定图的已知跳过原因 ([2f69e5b](https://github.com/ArcReel/ArcReel/commit/2f69e5bbbe1013d5dbe37a50e9e5e4ec11b655b9)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **智能体:** 换会话作废转码中的附件，批量审批明细在卡内滚动 ([6ea8414](https://github.com/ArcReel/ArcReel/commit/6ea84147e81cdfb0d1941cba610c2675b8e61b96)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **智能体:** 脚本入口预填接上新面板，草稿与引用按会话保留 ([3f177fa](https://github.com/ArcReel/ArcReel/commit/3f177fa6b3958af6716583b10f08ec7927c453fb)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **智能体:** 逐批核对消息回执，结果未知时仍可继续对话 ([c44a898](https://github.com/ArcReel/ArcReel/commit/c44a898185588d67c26fcb70ad47ae6afad0e7e0)), closes [#4509](https://github.com/ArcReel/ArcReel/issues/4509)
* **模型:** 改名时同步正式稿中的镜头模型并保留历史 ([4d4f363](https://github.com/ArcReel/ArcReel/commit/4d4f3637e1896fa13c68f38be90178cb925d4fcd)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495)
* **模型:** 显式选择的图片型号失效时阻止改用其他型号生成 ([04657bc](https://github.com/ArcReel/ArcReel/commit/04657bc776e5c75d5c6159caf284fb17290b2fcf)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495)
* **生成:** 区分待确认报价与可执行目标并逐项报告批次失败 ([9788e94](https://github.com/ArcReel/ArcReel/commit/9788e94a3df8b872bf83f836333f89dd5f77cf61))
* **生成:** 单项请求被拒时提示原因并等待占用任务 ([3fba4bd](https://github.com/ArcReel/ArcReel/commit/3fba4bd1ce8dcc6a287871d9cd6074caf44b3db1)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **生成:** 向 MCP 报告已失败的批次并保留跨档确认 ([809f810](https://github.com/ArcReel/ArcReel/commit/809f810002b6cec4259377cc7a885d10ba1ffc67)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **生成:** 审批估算覆盖设定图全项目与按类型补图 ([1d4ef27](https://github.com/ArcReel/ArcReel/commit/1d4ef27a2d7c8f18b0eae189ed9d440663a0da7c)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **生成:** 按入队时同次解析的供应商和模型判断复用 ([6076261](https://github.com/ArcReel/ArcReel/commit/60762615afd52efcbf28b799fea4a4fb956d16bd)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **生成:** 按实际执行的模型更新在途请求的去重身份 ([3d0b6c7](https://github.com/ArcReel/ArcReel/commit/3d0b6c77aa60980a23119a0d5229b200ce975fbe)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **生成:** 按执行时的输入和模型判断在途任务能否复用 ([7c2ed47](https://github.com/ArcReel/ArcReel/commit/7c2ed47d374598697731f8b75b2ca2f4e109fa78)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **生成:** 按界面语言显示未提交原因和下一步操作 ([d0b927c](https://github.com/ArcReel/ArcReel/commit/d0b927cad1cacb87590dbb09dd8b18eeeaf6ff82)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **生成:** 点名设定图的审批报价按资产名等价解析到同一对象 ([b6913ba](https://github.com/ArcReel/ArcReel/commit/b6913ba7c8998d02ad4a014004a8a47f69e967de)), closes [#4501](https://github.com/ArcReel/ArcReel/issues/4501)
* **生成:** 让任务完成通知查到所有复用它的批次 ([b75bbc7](https://github.com/ArcReel/ArcReel/commit/b75bbc743f5e5f13cbd1d03529c5cfa41e310149)), closes [#4507](https://github.com/ArcReel/ArcReel/issues/4507)
* **生成队列:** Worker 离线时拒绝文本和同步等待任务 ([fd0f7a6](https://github.com/ArcReel/ArcReel/commit/fd0f7a6ffb990a38affee95027de5a2637b2621e)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **用量:** 保留小额与多币种，区分订阅、缺价和零费用 ([6c7dab1](https://github.com/ArcReel/ArcReel/commit/6c7dab199b49be9afc228ef258fab979b2409375)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **用量:** 区分趋势中的订阅、未定价和零费用 ([cb76590](https://github.com/ArcReel/ArcReel/commit/cb7659036095785c154d987511acc40d27afddb4)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **视频生成:** 归一存量角色名以复用相同音频的在途任务 ([0eb226a](https://github.com/ArcReel/ArcReel/commit/0eb226a6269ed2977f6eff80d17678ab74f12e18)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* 离开设置后仍可从通知找回声明式端点导入结果 ([6a3d8f9](https://github.com/ArcReel/ArcReel/commit/6a3d8f93fdbf36c5b773486ae712ddd912f4f729)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **端点:** 按原范围重试节点识别并保留校对期间的修改 ([c12370d](https://github.com/ArcReel/ArcReel/commit/c12370d1824e7f9311afb9118b6fc16d47a8e4ad)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **端点:** 换文件时撤销旧校验，保存工作流后可单独重试目录加载 ([d4f7bc0](https://github.com/ArcReel/ArcReel/commit/d4f7bc0e1779163b92db1fdbad82a8e36d1338df)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **编辑:** 逐段合并拆镜改动并按本次保存回执推进草稿修订 ([b70f764](https://github.com/ArcReel/ArcReel/commit/b70f764b888cfb1d1ef5db61c983a8f736faf014)), closes [#4493](https://github.com/ArcReel/ArcReel/issues/4493)
* **脚本:** 保留后续批次进度并在创建空稿前复核原文 ([2bd6c48](https://github.com/ArcReel/ArcReel/commit/2bd6c4834bd55e8357b4ffe1313d4dd1e50274a5)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **脚本:** 写入后刷新失败时留在当前页 ([2d87f93](https://github.com/ArcReel/ArcReel/commit/2d87f935746fee0b50119183a61e5f12fdc39ba1)), closes [#4493](https://github.com/ArcReel/ArcReel/issues/4493)
* **脚本:** 写稿与确认替换时显示未能预估的价格 ([abc16c8](https://github.com/ArcReel/ArcReel/commit/abc16c8adef05305cb4fc5817fa65505c722d56b)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **脚本:** 创建首份正式稿前在项目锁内复核原文 ([b3af4c3](https://github.com/ArcReel/ArcReel/commit/b3af4c3bf1f0bf107d92610d2574c11266e0e3e4)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **脚本:** 发起写稿请求前复核本集原文修订 ([7134164](https://github.com/ArcReel/ArcReel/commit/713416470c45f15a3d864d09ccbbb740c46697ca)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **脚本:** 在工具摘要中显示写稿集号并统一撤销与创作术语 ([bcf4cd0](https://github.com/ArcReel/ArcReel/commit/bcf4cd02305156a42981e5361c6eb4549f42010b)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **脚本:** 将首批镜头和正式稿合为一次提交并兼容旧稿绑定 ([59b871e](https://github.com/ArcReel/ArcReel/commit/59b871e4c03fd0d4f90a4a83548133c4bc7157ba)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **脚本:** 拆镜采纳新版时平分时长并保留手改 ([a216afe](https://github.com/ArcReel/ArcReel/commit/a216afe05dce660d012912d5fb8931b673b80e7f)), closes [#4493](https://github.com/ArcReel/ArcReel/issues/4493)
* **脚本:** 按实际改动提示重做并区分缺失修订与空撤销 ([9f54b9a](https://github.com/ArcReel/ArcReel/commit/9f54b9a7c934018ca3e208ff73c7658b7c9da08a)), closes [#4493](https://github.com/ArcReel/ArcReel/issues/4493)
* **脚本:** 撤销删除和恢复历史时一并取回镜头媒体与登记 ([873bdde](https://github.com/ArcReel/ArcReel/commit/873bdde327bbbcdc90cb6abb2e9bb56bfcfd9ed6)), closes [#4493](https://github.com/ArcReel/ArcReel/issues/4493)
* **脚本:** 根据故事设定和可用视频时长写稿 ([3545581](https://github.com/ArcReel/ArcReel/commit/35455818a48f5884bb87b5792a8977a2feb69781)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **脚本:** 记录写稿超时的错误码和重试指引 ([d2f6ea6](https://github.com/ArcReel/ArcReel/commit/d2f6ea6fd029399d854f9bdaf49cc253ad635de6)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* **补片:** 在批次和通知中保留提交前跳过的镜头及原因 ([54bf2c9](https://github.com/ArcReel/ArcReel/commit/54bf2c91d5d83a45a891113179203b539f59a5f0)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508) [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **补片:** 逐镜回报提交前已补齐或仍需调整的片段 ([77d7dda](https://github.com/ArcReel/ArcReel/commit/77d7ddaa453e316573139cb9293565aa8e4af633)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **设置:** 为长语言的导航标签和会话明细列预留空间 ([21ab09c](https://github.com/ArcReel/ArcReel/commit/21ab09c1e59ffce57dbc1be24f8129daca034d45)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **设置:** 依据所选方案初始化模型并简化引擎状态回读 ([f78551b](https://github.com/ArcReel/ArcReel/commit/f78551b94770cf4e5d0e1733730cff7658f6b9b1)), closes [#4514](https://github.com/ArcReel/ArcReel/issues/4514)
* **设置:** 关闭找回弹窗后仍刷新当前大厅的项目列表 ([ac5d368](https://github.com/ArcReel/ArcReel/commit/ac5d3684f76c341f08eb8a0ccc4c8379887b9d55)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **设置:** 切页后同步彻底删除的结果并保留失败提示 ([2f987be](https://github.com/ArcReel/ArcReel/commit/2f987be89aa1921caadede9fe6a4cc36674a49b3)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **设置:** 在供应商和 Agent 选项中区分同名接入方案 ([ec0c353](https://github.com/ArcReel/ArcReel/commit/ec0c3538423711e8ed9a89f7853868ec93806f66)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513) [#4514](https://github.com/ArcReel/ArcReel/issues/4514)
* **设置:** 存储配置晚到时保持已删除项目可见 ([15ef495](https://github.com/ArcReel/ArcReel/commit/15ef495ccd5473a59a2c2b45d4ea138737bccd19)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **设置:** 恢复项目时跨页保留在途状态并刷新当前列表 ([56b9c0c](https://github.com/ArcReel/ArcReel/commit/56b9c0cd33833e14ee84a6a7c77e0302c671eecc)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **设置:** 成功回读后开放此前已确认的恢复项目 ([60a7baa](https://github.com/ArcReel/ArcReel/commit/60a7baa4f7b660f98d73e8d8e51d8ccf64d8837a)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **设置:** 标签页存储已满时仍可打开工作台并返回当前项目 ([2661790](https://github.com/ArcReel/ArcReel/commit/2661790dab7727ac340caa1271df44fc62527b6e)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **设置:** 登录状态共用布尔校验，读取显示名时先检查数据结构 ([c8ef6ef](https://github.com/ArcReel/ArcReel/commit/c8ef6ef37feb02cde48ab91c4e55b216d61b17b6)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **设置:** 离页后仍可查看项目恢复结果并打开恢复的副本 ([249d117](https://github.com/ArcReel/ArcReel/commit/249d1170fa97cc9587b4b759d33914efe6c2e401)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **设置:** 稳定深链定位和返回目标，保护登出前的草稿 ([4a4a76b](https://github.com/ArcReel/ArcReel/commit/4a4a76b94e7acd6f84a406454abd269f66d1eefd)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **语言:** 让文档语言随界面语言初始化和切换 ([ffeb7ee](https://github.com/ArcReel/ArcReel/commit/ffeb7ee35abd15ee0b86c122cd4fdaf0634da3e9)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **调用端点:** 允许保存重新识别出的参考图下游绑定 ([de12b40](https://github.com/ArcReel/ArcReel/commit/de12b4097e2a08cca000fdfec1a7ad8637646b6c)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **项目备份:** 跳过已删除且无版本可恢复的资产图并提示缺失路径 ([#4635](https://github.com/ArcReel/ArcReel/issues/4635)) ([c63b87e](https://github.com/ArcReel/ArcReel/commit/c63b87e9bcb5233777326dfa4136b4ed9932eb8f)), closes [#4549](https://github.com/ArcReel/ArcReel/issues/4549)
* **项目:** 恢复后等列表刷新再开放入口，跨页保留操作结果 ([f7aa9c5](https://github.com/ArcReel/ArcReel/commit/f7aa9c51728088eb1f4413951f90fba9086aa5fb)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510) [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **项目设置:** 从文件列表打开选中的记忆文件并保留刷新位置 ([b14bd1e](https://github.com/ArcReel/ArcReel/commit/b14bd1e3eaeb2e6b83f2f444c9473698702403a8)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 保留故事设定的编辑基线并在保存后刷新工作台 ([efa0911](https://github.com/ArcReel/ArcReel/commit/efa09116561e2aca2ef523faa87a60b48804e49b)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 刷新失败时按项目写入时间保留已保存的故事和另窗修改 ([e279f4c](https://github.com/ArcReel/ArcReel/commit/e279f4c955cbdb1b52d6c53f5aeef67d4e7868d0)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 区分故事回执前后的外部更新 ([20a3023](https://github.com/ArcReel/ArcReel/commit/20a30233cc3aea4b74abfcaaba6a31a36511b0ea)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 同步另一个窗口在保存后改回的故事原文 ([e34a0fe](https://github.com/ArcReel/ArcReel/commit/e34a0fe36357549b1431a5787b41c3269df11908)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 放弃冲突稿时采用最新内容，区分未写入和保存后刷新失败 ([5cc4e00](https://github.com/ArcReel/ArcReel/commit/5cc4e007733cecc0bc7feacd47a6a13d5828c1a1)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 故事保存回执丢失后保留续写并恢复重试 ([2deeea2](https://github.com/ArcReel/ArcReel/commit/2deeea24ba5e770edaa9a33874beed519299d56a)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 故事冲突时保留保存中改回的原文 ([c730538](https://github.com/ArcReel/ArcReel/commit/c7305381b0ed1c493ce76e10027aad091f5bae82)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 确认故事回读结果并在放弃时保留另窗修改 ([bdb4a0f](https://github.com/ArcReel/ArcReel/commit/bdb4a0fce65fd863c6781b10c8867b06c1b4a3da)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 重试保存故事时保留另窗内容和续写的原值 ([83eddc7](https://github.com/ArcReel/ArcReel/commit/83eddc7583f057156a9db0bc2182b9a5d485bf80)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 重试未完成的保存时保留另窗修改与本地续写 ([55e8874](https://github.com/ArcReel/ArcReel/commit/55e8874bc0656de45497be0a34f307d0c5970d09)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目通知:** 事件流重连时刷新指纹未覆盖的网格列表 ([0da357f](https://github.com/ArcReel/ArcReel/commit/0da357f649a12dbeeaea7d27f6c220f1875ef8f8))
* **项目通知:** 保存资产时区分发起窗口与其他修改 ([6220e22](https://github.com/ArcReel/ArcReel/commit/6220e221f55f4e25212f55130718a9d339f40609)), closes [#4485](https://github.com/ArcReel/ArcReel/issues/4485)
* **项目通知:** 保留读盘期间已投递的变更来源 ([d51d327](https://github.com/ArcReel/ArcReel/commit/d51d327d3434e1a28dbd2f4ad6fd2d1a4911bec0)), closes [#4485](https://github.com/ArcReel/ArcReel/issues/4485)
* **项目通知:** 在快照重建恢复后补发失败的显式批次 ([9ec947c](https://github.com/ArcReel/ArcReel/commit/9ec947ce4e88067dc4248cd9fed0f5ecdadad8e3))
* **项目通知:** 按字段保留与音频确认并发的角色修改 ([78cdd39](https://github.com/ArcReel/ArcReel/commit/78cdd3965c0da854ce126e57ab6d3ee0652191cd))
* **项目通知:** 避免扫描误归因和未改变镜头的重复提醒 ([4505d2e](https://github.com/ArcReel/ArcReel/commit/4505d2ea6cd977db945a6a2e80760989ab1d6e70))
* 首次引导打开时隔离迟到的大厅控件 ([b46d431](https://github.com/ArcReel/ArcReel/commit/b46d4315d385e6dc2711ca3333d7fb8d4ef2c36e)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)


### ⚡ 性能优化

* **gate:** 修复 testmon 增量缓存校验并收窄本地快检范围 ([#4629](https://github.com/ArcReel/ArcReel/issues/4629)) ([703b67e](https://github.com/ArcReel/ArcReel/commit/703b67e1a12662e7db89eb479482a1f1a7a010f8))
* **project:** 参考生视频项目打开项目详情与摘要更快 ([#4394](https://github.com/ArcReel/ArcReel/issues/4394)) ([8fbde01](https://github.com/ArcReel/ArcReel/commit/8fbde01f291a360a883b87309e315cf0b7860956))
* **project:** 项目超过 32 个时，项目列表不再每次重新解析全部产物清单 ([#4396](https://github.com/ArcReel/ArcReel/issues/4396)) ([f2e559f](https://github.com/ArcReel/ArcReel/commit/f2e559f663f5f3df7bc2f3780136ff10e1effb08))
* **剪辑:** 直接按批内操作返回已删除片段 ([9257d86](https://github.com/ArcReel/ArcReel/commit/9257d866b35701a89c95d8c4b37bf345b7fbcabf)), closes [#4497](https://github.com/ArcReel/ArcReel/issues/4497)
* **模型设置:** 改名时跳过无关项目的日志数据库连接 ([6ac0339](https://github.com/ArcReel/ArcReel/commit/6ac0339489871c69ed737811cf07dab9044005e2)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495)


### ♻️ 重构

* **agent:** consolidate creative skills into four stages and project management ([aabd100](https://github.com/ArcReel/ArcReel/commit/aabd10086239b89da6f26af67be36344f9e414d9)), closes [#4511](https://github.com/ArcReel/ArcReel/issues/4511)
* **agent:** relax edit-video scope rules and preserve files-and-backup guidance ([b9b3cef](https://github.com/ArcReel/ArcReel/commit/b9b3cefa111f9a47b652d99e08a43775e1fb448a)), closes [#4511](https://github.com/ArcReel/ArcReel/issues/4511)
* **agent:** 务实重构多引擎 Agent 运行时并补齐 ACP 协议能力 ([#4569](https://github.com/ArcReel/ArcReel/issues/4569)) ([c7ff1f5](https://github.com/ArcReel/ArcReel/commit/c7ff1f59353e8526ee398397da9e30e995653860))
* **ark:** replace volcengine-python-sdk with direct httpx calls ([#4372](https://github.com/ArcReel/ArcReel/issues/4372)) ([bafc662](https://github.com/ArcReel/ArcReel/commit/bafc662b7455e1d3bf0c091a4eca1098db228072))
* **backend:** consolidate 6 duplicated business-logic paths into single sources ([#4453](https://github.com/ArcReel/ArcReel/issues/4453)) ([a1660e1](https://github.com/ArcReel/ArcReel/commit/a1660e166414c921a9519d5ef97e8beb0fbd8031))
* **backend:** decompose core project/artifact/archive hubs, narrow silent catches, and unify runtime containers ([#4411](https://github.com/ArcReel/ArcReel/issues/4411)) ([#4437](https://github.com/ArcReel/ArcReel/issues/4437)) ([3934b53](https://github.com/ArcReel/ArcReel/commit/3934b530516e44567aa43f9cbd5a0b5720f946aa))
* **catalog:** 用锁定的官方数据包提供出厂模型目录 ([#4640](https://github.com/ArcReel/ArcReel/issues/4640)) ([998c924](https://github.com/ArcReel/ArcReel/commit/998c92449122594e7cc2bf0dc19971a3cb606da8))
* **db:** squash pre-v0.40.0 Alembic migrations and add read-only upgrade guard ([#4407](https://github.com/ArcReel/ArcReel/issues/4407)) ([#4423](https://github.com/ArcReel/ArcReel/issues/4423)) ([a22596f](https://github.com/ArcReel/ArcReel/commit/a22596fdd6d295d20e02d9d37d1ce56db88ff528))
* **db:** unify 1.0.0 schema types, JSON columns, UTC timestamps, and drift guardrails ([#4424](https://github.com/ArcReel/ArcReel/issues/4424)) ([#4426](https://github.com/ArcReel/ArcReel/issues/4426)) ([037b323](https://github.com/ArcReel/ArcReel/commit/037b323356aedb16d320262ed1572e421d0f8035))
* **frontend:** zero empty catches, split assistant/projects state, and consolidate micro-stores ([#4412](https://github.com/ArcReel/ArcReel/issues/4412)) ([#4432](https://github.com/ArcReel/ArcReel/issues/4432)) ([0bb3edf](https://github.com/ArcReel/ArcReel/commit/0bb3edf449cffa2ca8273ce30d9b97c1add9b307))
* **governance,perf:** fix [#4430](https://github.com/ArcReel/ArcReel/issues/4430) manifest/subtitle rewrite latency, decompose session_manager, and zero non-frozen guardrail baselines ([#4441](https://github.com/ArcReel/ArcReel/issues/4441)) ([1ed45d6](https://github.com/ArcReel/ArcReel/commit/1ed45d6c21b9f5373658dc700670c89103f06952))
* **http:** migrate transport layer and SDKs to httpx2 and replace respx ([#4373](https://github.com/ArcReel/ArcReel/issues/4373)) ([7a3263e](https://github.com/ArcReel/ArcReel/commit/7a3263e5834d9a7f5f79059c37cdb7ec0b36d037))
* **mcp:** upgrade mcp to v2 and remove legacy httpx ([#4375](https://github.com/ArcReel/ArcReel/issues/4375)) ([ede8c89](https://github.com/ArcReel/ArcReel/commit/ede8c898d98a2b599cf197a9a0776a633aba887b))
* **migrations:** cut project migrations to v0.40.0 (v22) baseline ([#4406](https://github.com/ArcReel/ArcReel/issues/4406)) ([#4422](https://github.com/ArcReel/ArcReel/issues/4422)) ([0ad482a](https://github.com/ArcReel/ArcReel/commit/0ad482a723ea74a3df2d193e7eab243bc1be9aff))
* **providers:** 将赞助商 ModelGo 改为自定义供应商预设并走模型发现 ([#4646](https://github.com/ArcReel/ArcReel/issues/4646)) ([2cf6fb7](https://github.com/ArcReel/ArcReel/commit/2cf6fb7aca2bfc60d097a1b1352b93963e7e2753))
* reorganize repo directories, split frontend api, and add MCP/app subprocess smoke tests ([#4408](https://github.com/ArcReel/ArcReel/issues/4408)) ([#4427](https://github.com/ArcReel/ArcReel/issues/4427)) ([5042f28](https://github.com/ArcReel/ArcReel/commit/5042f28ba0c68a76c2bac7bc2409b161564c44b2))
* **server:** consolidate apply_to_project and dismantle tool_runtime into server/services ([#4410](https://github.com/ArcReel/ArcReel/issues/4410)) ([#4433](https://github.com/ArcReel/ArcReel/issues/4433)) ([c5d1ded](https://github.com/ArcReel/ArcReel/commit/c5d1ded0d460b50f6b8dac183af27b1731c85f52))
* **storyboard:** 移除 segment_break 与隐式串图并补齐产物依据升级迁移 ([#4605](https://github.com/ArcReel/ArcReel/issues/4605)) ([3e1de07](https://github.com/ArcReel/ArcReel/commit/3e1de0737d8cc95ed7f94d8bf5d2a9957c8b406c))
* **tests,runtime:** replace 9 *_for_tests() backdoors with atomic runtime scopes, purge unit SQLite & redundant tests ([#4413](https://github.com/ArcReel/ArcReel/issues/4413)) ([#4436](https://github.com/ArcReel/ArcReel/issues/4436)) ([df5abe1](https://github.com/ArcReel/ArcReel/commit/df5abe111179f69060697cbd776e296c3427b6da))
* **tests:** govern all backends & custom_provider tests (Wave 3, [#4400](https://github.com/ArcReel/ArcReel/issues/4400)) ([#4447](https://github.com/ArcReel/ArcReel/issues/4447)) ([9a9773b](https://github.com/ArcReel/ArcReel/commit/9a9773b418aaa1f9ab148193cc37dcbfdf09aaad))
* **tests:** govern all non-frozen frontend tests (Wave 5, [#4400](https://github.com/ArcReel/ArcReel/issues/4400)) ([#4446](https://github.com/ArcReel/ArcReel/issues/4446)) ([3fb1c8b](https://github.com/ArcReel/ArcReel/commit/3fb1c8b2ae50dede79dd2b98715324dcd10865b6))
* **tests:** govern all remaining backend unit tests (Wave 4b, [#4400](https://github.com/ArcReel/ArcReel/issues/4400)) ([#4445](https://github.com/ArcReel/ArcReel/issues/4445)) ([6409680](https://github.com/ArcReel/ArcReel/commit/640968030c9d23c714944550ac804fbd73109407))
* **tests:** govern integration/lib, scripts & package tests (Wave 4a, [#4400](https://github.com/ArcReel/ArcReel/issues/4400)) ([#4448](https://github.com/ArcReel/ArcReel/issues/4448)) ([1c87650](https://github.com/ArcReel/ArcReel/commit/1c87650f26c6f80bf5fc240335163cc529ff964e))
* **tests:** govern server services, runtime, toolset & mcp integration tests (Wave 2, [#4400](https://github.com/ArcReel/ArcReel/issues/4400)) ([#4449](https://github.com/ArcReel/ArcReel/issues/4449)) ([8261efc](https://github.com/ArcReel/ArcReel/commit/8261efcfcb9fd170590d8421439732c3c8ff5065))
* **tests:** retire low-value tests across frontend and backend below 0.60:1 ratio ([#4452](https://github.com/ArcReel/ArcReel/issues/4452)) ([4405fe2](https://github.com/ArcReel/ArcReel/commit/4405fe22c72bccf341c180ad14ef312c7f144775))
* **剪辑:** 把可复用的预览与时间线模块移到 Studio 剪辑目录 ([24e5295](https://github.com/ArcReel/ArcReel/commit/24e529506e5ba28c48354739c9a473e48c355103)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* 将项目摘要、正式稿与原文读写从旧流程中拆出 ([ad38d69](https://github.com/ArcReel/ArcReel/commit/ad38d69d3630807f49260d75934129e99cb6ba88)), closes [#4484](https://github.com/ArcReel/ArcReel/issues/4484)
* **工作台:** 只订阅当前项目和分集绑定的脚本状态 ([b72ca27](https://github.com/ArcReel/ArcReel/commit/b72ca271574ac3888009c1a370e723ddb394bb14))
* **提示词:** 移除只服务查阅页的模板接口与源码读取 ([26d37d6](https://github.com/ArcReel/ArcReel/commit/26d37d6f81a955f1ff78804a606875693036681d)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **生成:** 按操作估算费用，项目用量只汇总已发生的调用 ([6bd72d2](https://github.com/ArcReel/ArcReel/commit/6bd72d2835c0d04b3f823c499e9c9fc5ca8ca61e)), closes [#4494](https://github.com/ArcReel/ArcReel/issues/4494)
* **资产:** 复用逐项回执的跳过原因翻译 ([d6f714f](https://github.com/ArcReel/ArcReel/commit/d6f714faf6cd4009d0635a194ae17b8230893964)), closes [#4496](https://github.com/ArcReel/ArcReel/issues/4496)
* **资产:** 移除旧页面外壳和资产编辑器的演示与生成分支 ([5e5e561](https://github.com/ArcReel/ArcReel/commit/5e5e561299a11c385408bd022c5eeb1b1d90cded)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* 退役旧制作流程，支持直接编写正式脚本与新建剪辑 ([ff00d9d](https://github.com/ArcReel/ArcReel/commit/ff00d9dc4a3fe2038aa9d1959376550fbbf6cfb5)), closes [#4490](https://github.com/ArcReel/ArcReel/issues/4490)
* **项目设置:** 复用保留微秒精度的写入时间解析 ([76ebb02](https://github.com/ArcReel/ArcReel/commit/76ebb02098c2388dc865d9f85d1f4350ecf19812)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **项目设置:** 将页签定义与解析限制在组件文件内 ([83789e1](https://github.com/ArcReel/ArcReel/commit/83789e11cfd87c8d4927c0c2f0691baf31fd3fb5)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)


### 📚 文档

* add CompShare (UCloud) as a sponsor ([#4363](https://github.com/ArcReel/ArcReel/issues/4363)) ([1fcf3eb](https://github.com/ArcReel/ArcReel/commit/1fcf3eb51f65de569d40449029f9fdd41a61ab27))
* add ModelGo as a sponsor ([#4554](https://github.com/ArcReel/ArcReel/issues/4554)) ([9925c26](https://github.com/ArcReel/ArcReel/commit/9925c265db778f894186d8bc0305bfeac9bfab50))
* **adr:** 按 1.0 决策地图重建 ADR 库并统一术语 ([#4481](https://github.com/ArcReel/ArcReel/issues/4481)) ([300a0ae](https://github.com/ArcReel/ArcReel/commit/300a0ae34d1863ba255dc2f337731d9a823ed80b))
* **ad:** 同步广告创作、原文编辑和升级指引 ([0461fff](https://github.com/ArcReel/ArcReel/commit/0461fffcd9ee3ecfbdd4ff584e4dd68c0b05ea6c)), closes [#4503](https://github.com/ArcReel/ArcReel/issues/4503)
* **Agent:** 区分项目找回、文件恢复和升级副本的入口 ([e2e2c85](https://github.com/ArcReel/ArcReel/commit/e2e2c855e2d955f37cb2a2c077dc9fc307b73251)), closes [#4511](https://github.com/ArcReel/ArcReel/issues/4511)
* **Agent:** 同步托管安装、新会话默认值和第三方 MCP 设置指南 ([ec39998](https://github.com/ArcReel/ArcReel/commit/ec39998ca38b6c16567a489a0de519aaa7326682)), closes [#4514](https://github.com/ArcReel/ArcReel/issues/4514)
* **agent:** 收敛 1.0.0-rc 领域术语、AS-IS ADR Wiki 与中英文公开文档 ([#4369](https://github.com/ArcReel/ArcReel/issues/4369)) ([8c0d85b](https://github.com/ArcReel/ArcReel/commit/8c0d85bff24eea74cb312c19ddc5c3a8e55de092)), closes [#4309](https://github.com/ArcReel/ArcReel/issues/4309)
* **design:** 收录 Studio Glass 工作台定调原型 V7 ([#4479](https://github.com/ArcReel/ArcReel/issues/4479)) ([78f743e](https://github.com/ArcReel/ArcReel/commit/78f743e34acfbfece12bbe0d613f9704d0d1df9b))
* **guide:** 从 OpenAI 兼容接口问题引导用户验证 Agent 接入 ([#4474](https://github.com/ArcReel/ArcReel/issues/4474)) ([061d757](https://github.com/ArcReel/ArcReel/commit/061d75741233c4f0dbff6aa81815ccc35f9454c0))
* **guide:** 补充 Agent 权限档位、root 降级处理与外部 Agent 接入说明 ([#4537](https://github.com/ArcReel/ArcReel/issues/4537)) ([9df90c0](https://github.com/ArcReel/ArcReel/commit/9df90c0d91a284e892d9fd9338d2a5876f420633))
* **guide:** 补充海外 BytePlus ModelArk 接入 Seedream 与 Seedance 说明 ([#4524](https://github.com/ArcReel/ArcReel/issues/4524)) ([2b01afb](https://github.com/ArcReel/ArcReel/commit/2b01afb8990633d6abfa7b05a70adfb8b596cf92))
* **providers:** converge 1.0.0 unified provider domain docs, bilingual guides, and onboarding copy ([#4418](https://github.com/ArcReel/ArcReel/issues/4418)) ([22886e6](https://github.com/ArcReel/ArcReel/commit/22886e634100d4f818d2659210c9829823e4016d))
* **readme:** update Metaso sponsor copy ([#4435](https://github.com/ArcReel/ArcReel/issues/4435)) ([39d8865](https://github.com/ArcReel/ArcReel/commit/39d886535bf193eaca4cb05a0597fde88655255d))
* **readme:** update Metaso sponsor copy ([#4542](https://github.com/ArcReel/ArcReel/issues/4542)) ([973d482](https://github.com/ArcReel/ArcReel/commit/973d48293db41498a35bdc8f0d0617c43b94eb1a))
* **triage:** 对带 community-bot 标记的 needs-triage 议题跳过重复初判 ([#4473](https://github.com/ArcReel/ArcReel/issues/4473)) ([c649274](https://github.com/ArcReel/ArcReel/commit/c6492749208ef6b7dd1340260bc39c0913cc8019))
* **供应商:** 同步方案凭证、模型高级设置和工作流导入说明 ([894c3a2](https://github.com/ArcReel/ArcReel/commit/894c3a2db2bdb3252d6e61d80adea0489a2cf5b0)), closes [#4513](https://github.com/ArcReel/ArcReel/issues/4513)
* **入门:** 说明四种起点、灵感确认与备份导入 ([3fd7e64](https://github.com/ArcReel/ArcReel/commit/3fd7e640364e328455a07aca800cf5a98e37a201)), closes [#4510](https://github.com/ArcReel/ArcReel/issues/4510)
* **分镜:** 说明宫格升级与按模型分组，补充沿用设定图的指引 ([1b98745](https://github.com/ArcReel/ArcReel/commit/1b987458bf628fc917c30f74e57bccdf9dd5005e)), closes [#4495](https://github.com/ArcReel/ArcReel/issues/4495) [#4496](https://github.com/ArcReel/ArcReel/issues/4496) [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 说明联合图换图保护、冲突处理和视频历史预览 ([5a11574](https://github.com/ArcReel/ArcReel/commit/5a11574266df09f9430e3c6d03d062c90a09360d)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 说明胶片条、检查器、全集网格与联合图切分的新入口 ([6b7a2a2](https://github.com/ArcReel/ArcReel/commit/6b7a2a224cc8be849d85b6c3c6f758712e4e3205)), closes [#4505](https://github.com/ArcReel/ArcReel/issues/4505)
* **分镜:** 部分镜头受阻时让作者选择是否先生成其余镜头 ([945ab83](https://github.com/ArcReel/ArcReel/commit/945ab837eeaef4b824d80f0a365640d087fdab25)), closes [#4511](https://github.com/ArcReel/ArcReel/issues/4511)
* **剪辑:** 说明冲突核对、修订保留和升级行为 ([3c14d13](https://github.com/ArcReel/ArcReel/commit/3c14d1356268cf16d1ec4183e3e6df5a3cfa10b9)), closes [#4497](https://github.com/ArcReel/ArcReel/issues/4497)
* **剪辑:** 说明多剪法、四轨直接编辑、字幕改字、冲突草稿与转场预览 ([71a8b03](https://github.com/ArcReel/ArcReel/commit/71a8b03410ca00b296e8025e52c76c739f045744)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 说明字幕只改选中的一句、未保存改字与读失败时的草稿保护 ([8fa7695](https://github.com/ArcReel/ArcReel/commit/8fa7695f85976f49630b6b123376e33cdddf3d5f)), closes [#4499](https://github.com/ArcReel/ArcReel/issues/4499)
* **剪辑:** 说明导出选项、补片范围和剪映草稿下载 ([57a65eb](https://github.com/ArcReel/ArcReel/commit/57a65eb506e411bb552c3da33c264ca2314059d5)), closes [#4508](https://github.com/ArcReel/ArcReel/issues/4508)
* **剪辑:** 说明首次装配、换版缺口和旧片段的升级核对方法 ([9e1da85](https://github.com/ArcReel/ArcReel/commit/9e1da85f09012460561fcd845d84652564c8fc67)), closes [#4498](https://github.com/ArcReel/ArcReel/issues/4498)
* **原文:** 同步工作台、Agent 和升级指南 ([909eda3](https://github.com/ArcReel/ArcReel/commit/909eda39050ccf0decf00795090fd08fa7b593f5)), closes [#4502](https://github.com/ArcReel/ArcReel/issues/4502)
* **备份:** 区分当前分镜图片和保留的版本记录 ([95f96c7](https://github.com/ArcReel/ArcReel/commit/95f96c75f16bedfae4703a1b61f3fea93361cf96)), closes [#4515](https://github.com/ArcReel/ArcReel/issues/4515)
* **工作台:** 同步中英文入口和操作说明并移除离线设计原型 ([f1cf99a](https://github.com/ArcReel/ArcReel/commit/f1cf99ad6418d408316c9a24a3f454064b723418)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* **工作台:** 按首次引导和脚本页实测结果更新指南与核验说明 ([022c497](https://github.com/ArcReel/ArcReel/commit/022c497ebc5b767324f5568ea14a7bba58cb32f4)), closes [#4517](https://github.com/ArcReel/ArcReel/issues/4517)
* **工作流:** 说明逐镜续写、重做和整次撤销 ([09d2593](https://github.com/ArcReel/ArcReel/commit/09d25939c3e0565b2e81ea73c9aa1522906dc6bd)), closes [#4504](https://github.com/ArcReel/ArcReel/issues/4504)
* 补齐 1.0 桌面端安装迁移与国内 Docker 拉取说明 ([#4632](https://github.com/ArcReel/ArcReel/issues/4632)) ([4f26426](https://github.com/ArcReel/ArcReel/commit/4f264263ad9abfffa86d22ab6735622edb99a92a)), closes [#4619](https://github.com/ArcReel/ArcReel/issues/4619)
* **设置:** 同步中英文设置路径、项目找回与费用说明 ([3060169](https://github.com/ArcReel/ArcReel/commit/3060169228ec53ea96ae6319ce024ea02525f3b4)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512)
* **设置:** 说明失败调用费用的估算范围和旧会话的凭证轮换步骤 ([1d7c416](https://github.com/ArcReel/ArcReel/commit/1d7c416e66c0da32171fe3c60abb5e8d82cd2141)), closes [#4512](https://github.com/ArcReel/ArcReel/issues/4512) [#4513](https://github.com/ArcReel/ArcReel/issues/4513) [#4514](https://github.com/ArcReel/ArcReel/issues/4514)

## [0.40.0](https://github.com/ArcReel/ArcReel/compare/v0.39.0...v0.40.0) (2026-12-06)


### 🌟 版本亮点

* **供应商连接测试与「获取模型」升级：** 在「设置 → 供应商」的模型列表中，文本、图片、视频、音频模型均支持单行「测试」或勾选后「测试已选」批量实测（最多 3 路并发，可随时「停止」），产生真实费用前会弹出扣费确认并计入使用记录。新增密钥、上传 Vertex AI 服务账号 JSON 或新建自定义供应商保存后自动发起只读验证，失败不阻断保存并展示分类错误原因，补齐 Agnes 等全部内置供应商。「获取模型」弹窗改为按「官方供应商模型」「目录名匹配」「未收录」分组，支持搜索与按模态筛选，Vertex AI 合并查询 `global` 与 `us-central1` 区域。
* **参考图大图预览与当前参考图：** 参考生视频提示词编辑器新增实时「当前参考图」条带，按序标出「图 1」「图 2」并提示「缺资产图」或「未登记」状态。`@` 引用选单、分镜参考图、引用编辑弹窗、尾帧选择器、多宫格参考图与使用记录详情统一支持悬停看大图、点击全屏看原图。
* **阿里百炼新调用端点：** 新增「阿里百炼（PixVerse 视频）」与「阿里百炼（Vidu 异步图片）」内置调用端点，分别适配百炼 PixVerse V6 Max 文生/首帧图生视频与 Vidu 异步图像生成；在阿里百炼高级配置中填写「业务空间接口地址（Wan 3.0 / PixVerse / Vidu）」即可启用，首帧与参考图需通过图片 URL 传入。
* **更多改进：** 展开态的分镜与视频单元列表改为首行显示完整稳定 ID，并统一纯数字按位置、非纯数字按 ID 或正文的搜索规则；统一图片、语音、视频及自定义供应商的单层提交重试，轮询与下载失败不再重提付费任务，Grok 视频改为异步流程；开启对象存储后通过 URL 或供应商素材库传图不再提前拉回远端图片；修复成片预览播完后再次点击播放无反应，多宫格失败提示去除堆栈、路径与凭据并按当前语言展示。

### ✨ 新功能

* **dashscope:** 适配百炼 PixVerse 视频与 Vidu 异步图片调用端点 ([2f23076](https://github.com/ArcReel/ArcReel/commit/2f2307647a679d860a77b6680d1dccfd88fa71f4)), closes [#4199](https://github.com/ArcReel/ArcReel/issues/4199)
* **editor:** 统一资产与参考小图大图预览并展示参考生视频当前参考图 ([#4290](https://github.com/ArcReel/ArcReel/issues/4290)) ([e465b80](https://github.com/ArcReel/ArcReel/commit/e465b808bc53bd0aab1af12bb9e1f1e298853abb))
* **frontend:** 分镜与视频单元列表显示完整稳定 ID 并统一搜索规则 ([#4317](https://github.com/ArcReel/ArcReel/issues/4317)) ([47ac5a3](https://github.com/ArcReel/ArcReel/commit/47ac5a3997169a261f1c03a5b835a73144681a11))
* **providers:** 重构供应商连通性验证、模型发现与全模态统一模型连接测试 ([#4299](https://github.com/ArcReel/ArcReel/issues/4299)) ([7e35ede](https://github.com/ArcReel/ArcReel/commit/7e35ede89aab227127d63b49e97764b1bd3668af))


### 🐛 Bug 修复

* **backends:** unify SDK video submission retry boundary with ADR 0123 ([e6314da](https://github.com/ArcReel/ArcReel/commit/e6314da7ac7683049a3721606882ee05472aa98e)), closes [#4229](https://github.com/ArcReel/ArcReel/issues/4229)
* **backends:** 补齐续跑重试、冻结图预检、歧义提交结构化失败与预填安全修复 ([fe95cac](https://github.com/ArcReel/ArcReel/commit/fe95cac856d72837719979c4ef6cb0d3c64a15b3))
* **backends:** 避免 Gemini Interactions 视频在提交结果不明时重复创建 ([a4927da](https://github.com/ArcReel/ArcReel/commit/a4927dab16fa2ad7e18039b7c3f30a964c7eaac4)), closes [#4282](https://github.com/ArcReel/ArcReel/issues/4282)
* **frontend:** 成片预览播完后再次点击播放无反应 ([#3998](https://github.com/ArcReel/ArcReel/issues/3998)) ([1ab44d3](https://github.com/ArcReel/ArcReel/commit/1ab44d3892c5f4778322a0d44a0a2b29e725db2c))
* **server:** 剥离宫格失败信息中的堆栈、宿主机路径与凭据 ([f8f67e5](https://github.com/ArcReel/ArcReel/commit/f8f67e53a233c2b356181cff90d7beeef7990c9d)), closes [#4270](https://github.com/ArcReel/ArcReel/issues/4270)
* **server:** 收口宫格错误脱敏、REST 本地化与取消结算测试断言 ([001c6c9](https://github.com/ArcReel/ArcReel/commit/001c6c97968d99224e8801bdda8e4b7a674ff7fd))
* **tasks:** decouple execution freeze from local image materialization ([7e27628](https://github.com/ArcReel/ArcReel/commit/7e27628a399debc8714d0fea2e827a50cb1ea491)), closes [#4237](https://github.com/ArcReel/ArcReel/issues/4237)
* **tasks:** harden freeze protection recovery and staging consistency ([f07c8ea](https://github.com/ArcReel/ArcReel/commit/f07c8eaf9f53086f74827d9b33c8c26a09af5bc2))
* **tests:** relax cancellation settlement timeouts under parallel load ([b5a3465](https://github.com/ArcReel/ArcReel/commit/b5a3465ea302a2d9b077f24a8b0bd38f775960dd)), closes [#4268](https://github.com/ArcReel/ArcReel/issues/4268)


### ♻️ 重构

* **providers:** 收敛媒体生成提交重试为单层共享策略，取件失败不再重提 ([#4291](https://github.com/ArcReel/ArcReel/issues/4291)) ([786640a](https://github.com/ArcReel/ArcReel/commit/786640afa8a20f6059de5bdfdda21c91313cd064))
* **providers:** 放宽试跑有界并发并收口 Google 共享客户端与测试状态机 ([#4301](https://github.com/ArcReel/ArcReel/issues/4301)) ([91c805d](https://github.com/ArcReel/ArcReel/commit/91c805d86d7b28031cd9561449fc7ff367ce140c))

## [0.39.0](https://github.com/ArcReel/ArcReel/compare/v0.38.0...v0.39.0) (2026-12-03)


### 🌟 版本亮点

* **通用对象存储与安全切换：** 支持任意 S3 兼容对象存储，在「设置 → 媒体存储」内置阿里云 OSS、腾讯云 COS、火山引擎 TOS、Cloudflare R2、七牛云 Kodo、AWS S3 与 MinIO 预设。更换或断开仍在使用的连接时，可一键将旧桶在用图片拉回本地，旧桶无法访问时也能抢救本地副本后断开。开启对象存储后，分镜尾帧、角色和商品原图以及风格参考图也会一并保存过去。
* **通过图片 URL 传图：** 在「设置 → 供应商」可按模型将「图片传入方式」切换为「通过图片 URL 传入」，方便接入不接受 Base64 的模型接口和中转网关，自定义调用端点也同步支持图片 URL 编码。取图链接优先使用对象存储预签名；未配置对象存储的公网实例，可在「设置 → 媒体存储」填写「实例公网访问地址」生成临时单文件链接，同样支持向火山方舟或 BytePlus 供应商素材库上传图片。
* **推理强度与 Agent 会话内切换：** ArcReel Agent 输入栏支持直接切换 Agent 供应商、模型和「推理强度」，并新增「上下文窗口」用量圆环；切换只作用于当前会话和后续新会话，不影响历史会话与全局设置。普通文本模型在全局和项目设置的「简单任务」「复杂任务」旁新增「推理强度」选择与「测试连接」，生成前即可实测参数是否可用。
* **Agent 创作能力更完整：** 补齐项目设置修改、分集与角色衍生管理、图片和配音等全类型版本恢复、尾帧与多宫格操作、角色音色试听、本地全局资产库复用，以及活跃任务与费用查询；同时精简了 Agent 工具与子智能体，减少上下文占用，内嵌与外部 Agent 共享同一套创作技能。
* **模型与端点更新：** 火山方舟的 Seedance 2.5 新增 4K 分辨率支持与参考计价（Agent Plan 渠道暂保持 480p / 720p / 1080p）；新增「Kling 图片（新版 API）」调用端点，支持用 API Key 调用 Kling Image 4.0 生成 2K / 4K / 8K 单图（最多 10 张参考图）。
* **更多改进：** 大项目打开工作台首页更快，先加载轻量概览再补全各集摘要；提交生成任务遇到网关 502 / 504 不再自动重试，减少重复扣费风险；参考生视频中「待编写」的视频单元会在批量生成前被拦截；停用自定义供应商最后一个视频模型后，重启服务仍可取回已在途的视频；修复参考生视频脚本规划完成后未自动进入内容确认、连续上传风格图或修改项目语言偶尔被覆盖等问题。

> **升级提示**
>
> * 原「设置 → 素材库与存储」已拆分为「媒体存储」和「供应商素材库」。既有火山引擎 TOS 连接会自动迁移为 S3 兼容连接，如原先填写了自定义域名，请到「设置 → 媒体存储」核对 Endpoint 并测试连接。
> * 本次精简并重命名了部分 Agent 工具，不再兼容旧工具名。通过「外部 Agent 接入」连接 MCP 的用户，如本地安装了旧版技能或有引用旧工具名的提示词和脚本，升级后请同步更新。

### ✨ 新功能

* **agent-toolset:** add asset/derivative preview & management, full-media version restore, local global asset library, and audio voices/two-step voice samples ([362212c](https://github.com/ArcReel/ArcReel/commit/362212cabc6741d8860a725a5641226814a903f2)), closes [#4254](https://github.com/ArcReel/ArcReel/issues/4254)
* **agent-toolset:** add project settings, episode lifecycle, task/cost, end-frame, grid, and timeline delete tools ([4b31b4e](https://github.com/ArcReel/ArcReel/commit/4b31b4e0e5f7d745edeecb77b3252b6c50349269)), closes [#4253](https://github.com/ArcReel/ArcReel/issues/4253)
* **agent:** support per-session model, credential, and reasoning effort switching ([00655de](https://github.com/ArcReel/ArcReel/commit/00655dedd6d75379a982147b617ef44896f47b9c)), closes [#4249](https://github.com/ArcReel/ArcReel/issues/4249)
* **agent:** track atomic context window usage and show ring indicator ([41f9f4e](https://github.com/ArcReel/ArcReel/commit/41f9f4e30e34ce3b9b0bb3cfbfe4dcc1c05ff745)), closes [#4250](https://github.com/ArcReel/ArcReel/issues/4250)
* **archive:** support unversioned remote images in project ZIP archives ([2fdc8ba](https://github.com/ArcReel/ArcReel/commit/2fdc8ba0b65927abf90a277862f21901ff3e5f8e)), closes [#4217](https://github.com/ArcReel/ArcReel/issues/4217)
* **ark:** 接入官方方舟 Seedance 2.5 普通版 4K 能力与计量 ([842f2c3](https://github.com/ArcReel/ArcReel/commit/842f2c37f13dc5ddbcad29959cc11fd23c4154a0)), closes [#4142](https://github.com/ArcReel/ArcReel/issues/4142)
* **custom-endpoints:** support url image encoding, trial run leases, and market version gating ([4d6aaf6](https://github.com/ArcReel/ArcReel/commit/4d6aaf62e4334fd6cce19ece0f9cfb847892b55e)), closes [#4214](https://github.com/ArcReel/ArcReel/issues/4214)
* **episode:** 迁移归一化分集源文文件名并收口运行时别名兼容 ([e1a2781](https://github.com/ArcReel/ArcReel/commit/e1a2781af2c714bdb4de5702505c16d5cdfcebb4)), closes [#4088](https://github.com/ArcReel/ArcReel/issues/4088)
* **kling:** 支持 Kling Image 4.0 新版普通单图调用端点 ([9e8bd3d](https://github.com/ArcReel/ArcReel/commit/9e8bd3d8205ad38772303695505eff9271ac89cc)), closes [#4067](https://github.com/ArcReel/ArcReel/issues/4067)
* **material:** add decoupled SQLite project media locator table and storage lifecycle integration ([df19b4b](https://github.com/ArcReel/ArcReel/commit/df19b4b3698b8b14f9fea308c606069ec048187d)), closes [#4209](https://github.com/ArcReel/ArcReel/issues/4209)
* **material:** store unversioned project images in object storage ([d53a87c](https://github.com/ArcReel/ArcReel/commit/d53a87c9d0895b6bae962707d352462f84478a1f)), closes [#4216](https://github.com/ArcReel/ArcReel/issues/4216)
* **media-storage:** add unified external image URL supply, public single-file relay, and generalized fetch leases ([a405bcd](https://github.com/ArcReel/ArcReel/commit/a405bcde03e156612fc5e8102cd350ddcbf2e71b)), closes [#4213](https://github.com/ArcReel/ArcReel/issues/4213)
* **object-storage:** add local convergence workflow and force disconnect with SHA-256 salvage ([21ba75c](https://github.com/ArcReel/ArcReel/commit/21ba75cb4b467f43d4b4f2662892d04e4ccbd2ab)), closes [#4211](https://github.com/ArcReel/ArcReel/issues/4211)
* **object-storage:** add staged connection probes, 7 provider presets, and split media storage settings ([3bcfdb1](https://github.com/ArcReel/ArcReel/commit/3bcfdb176a31235244e16329bbfb849b59044f27)), closes [#4210](https://github.com/ArcReel/ArcReel/issues/4210)
* **object-storage:** unify S3 client, remove legacy TOS SDK, and migrate existing connections ([94dde10](https://github.com/ArcReel/ArcReel/commit/94dde10bf1e5fb03cbec444c81e71e631dbc3ac6)), closes [#4208](https://github.com/ArcReel/ArcReel/issues/4208)
* **providers:** add model-level external image URL input mode and built-in channel support ([4b7cab5](https://github.com/ArcReel/ArcReel/commit/4b7cab50e6be2da16eafdab1c6fe2b8439a739f3)), closes [#4215](https://github.com/ArcReel/ArcReel/issues/4215)
* **text:** add per-tier reasoning effort settings and text model test ([b912570](https://github.com/ArcReel/ArcReel/commit/b91257039da4bfe23146d22fa1226b8fd63187a1)), closes [#4248](https://github.com/ArcReel/ArcReel/issues/4248)
* **text:** establish reasoning_effort capabilities and 8-endpoint wire protocols ([2135cc2](https://github.com/ArcReel/ArcReel/commit/2135cc28c6683263246f9dc1eabbbf5a9b01c3c5)), closes [#4247](https://github.com/ArcReel/ArcReel/issues/4247)


### 🐛 Bug 修复

* **agent-toolset:** resolve Stage 1 integration review findings for asset status, script plan, and skills ([f7a13f2](https://github.com/ArcReel/ArcReel/commit/f7a13f24ac71cd56823edf26947825bf843477e7))
* **agent-toolset:** resolve Stage 2 integration and PR review defects ([4c2018e](https://github.com/ArcReel/ArcReel/commit/4c2018e546f7ff96e10cce96df7aefc5167290d0))
* **agent:** harden session config switching, SSE sync, and context usage isolation ([605eaa0](https://github.com/ArcReel/ArcReel/commit/605eaa063c8d9a4361433b6fb8804ff02766cfd0)), closes [#4249](https://github.com/ArcReel/ArcReel/issues/4249) [#4250](https://github.com/ArcReel/ArcReel/issues/4250)
* **backends:** 补齐网关提交失败的重试边界与核对提示 ([fc2e85b](https://github.com/ArcReel/ArcReel/commit/fc2e85bdff7c03127e4526a4c895a0c34b997f9b))
* **backends:** 非幂等媒体提交收到 502/504 时停止自动重试 ([ff65e22](https://github.com/ArcReel/ArcReel/commit/ff65e221b8895916a75f0a6b88dc623db18ecb8d)), closes [#4223](https://github.com/ArcReel/ArcReel/issues/4223)
* **catalog:** 供应商模型列表价格摘要与 unpriced 标记随渠道分辨率收窄同步裁剪 ([3ca5d5b](https://github.com/ArcReel/ArcReel/commit/3ca5d5bb8b6f3004c3fee481f93df51a08db18bc)), closes [#4221](https://github.com/ArcReel/ArcReel/issues/4221)
* **db:** 收口 Stage 2 集成与 PR 审查发现并加固迁移目标与 fork 锁安全 ([abeb207](https://github.com/ArcReel/ArcReel/commit/abeb207b8358bfb8556b7bbd71db5f90fb054ea5))
* **diagnostics:** preserve four-slash sqlite url when no credentials or query ([cd1c450](https://github.com/ArcReel/ArcReel/commit/cd1c4503387d1de411a1f6f9cfccca65ac8ddb5c)), closes [#4108](https://github.com/ArcReel/ArcReel/issues/4108)
* **docker:** prevent runtime uv sync of dev dependencies ([79e000a](https://github.com/ArcReel/ArcReel/commit/79e000a5a3a05780fa433b841e449867cfbaf55c))
* **docker:** use --locked for uv sync during image build ([575d5e5](https://github.com/ArcReel/ArcReel/commit/575d5e5622a244903cc78926ae4b457e56ae4f13))
* **external-image-url:** harden lease lifecycle, redaction, probe, endpoint mode, and UI sync ([5493453](https://github.com/ArcReel/ArcReel/commit/5493453a44ea81a2a9791499a092b59eb162c169))
* **frontend:** 从空白开始丢弃规划前补接离开拦截与资源占用守卫 ([8e1a69e](https://github.com/ArcReel/ArcReel/commit/8e1a69e08d1694c4f97b53ec29a1a8bb77dea388)), closes [#4098](https://github.com/ArcReel/ArcReel/issues/4098)
* **generation:** recover submitted videos after the last model is disabled ([c38f3f5](https://github.com/ArcReel/ArcReel/commit/c38f3f5935212800db32e7de0252e537dffaa503)), closes [#4101](https://github.com/ArcReel/ArcReel/issues/4101)
* **history:** commit SQLite history before enabling WAL ([c895f68](https://github.com/ArcReel/ArcReel/commit/c895f689d7949b9191f4fb2410c7aeab786fb146))
* **image:** validate catalog and i2i capability before image edit enqueue ([c6edf47](https://github.com/ArcReel/ArcReel/commit/c6edf475d78fbfeaaca0796bf95759e062fb51b3)), closes [#4103](https://github.com/ArcReel/ArcReel/issues/4103)
* **market-core:** require keyword arguments for VideoGenerationRequest ([c91cc1c](https://github.com/ArcReel/ArcReel/commit/c91cc1c3b6813385c9f36f737704cb631a31ff8b)), closes [#4192](https://github.com/ArcReel/ArcReel/issues/4192)
* **material:** harden media cleanup, recovery, and concurrent cache access ([0e67c57](https://github.com/ArcReel/ArcReel/commit/0e67c57fb3b1735925fc7bb058beaa13442b226b))
* **migrations:** 收口 v22 迁移边界、诊断 URL 脱敏与测试基线 ([505787e](https://github.com/ArcReel/ArcReel/commit/505787e621fb46e32b53e43dc0a10d3cf867fe67))
* **object-storage:** harden relocation, CodeQL URL matching, QA-04, and review fixes ([48ff9d2](https://github.com/ArcReel/ArcReel/commit/48ff9d25d5a5a025c3ca56322b1f520b84285773))
* **project:** preserve newer style uploads and language edits ([b02e26e](https://github.com/ArcReel/ArcReel/commit/b02e26e6b196ee92c60cedfff61444d862ece6e8)), closes [#4111](https://github.com/ArcReel/ArcReel/issues/4111)
* **script-plan:** 脚本规划成功后同步刷新分集状态以自动进入内容确认 ([7dca7f7](https://github.com/ArcReel/ArcReel/commit/7dca7f7f5e59fd028f72e0043728c744e94648fa)), closes [#4184](https://github.com/ArcReel/ArcReel/issues/4184)
* **skills:** eliminate shell rm cleanup in AFK and review-loop scripts ([0d0e99f](https://github.com/ArcReel/ArcReel/commit/0d0e99ff3e1efbb4ad01b918a349329357c421ee)), closes [#4078](https://github.com/ArcReel/ArcReel/issues/4078)
* **skills:** surface cleanup errors and keep round show python-free ([83b73b1](https://github.com/ArcReel/ArcReel/commit/83b73b14f244d58421cf8d87834f938b4a837768))
* **stage-4:** 收口审查发现的兄弟控件占用同步、资源 ID 编解码与测试规范 ([d052c7d](https://github.com/ArcReel/ArcReel/commit/d052c7d781408808fda1611b1f6f20434a7d6d74))
* **stage-5:** 收口渠道分辨率计价收窄、鉴权错误结构化与测试契约边界 ([2014225](https://github.com/ArcReel/ArcReel/commit/201422505ce8cac6d02e79b35369df8a69c0058d))
* **stage-6:** 补齐排队初载草稿保护、价格与 unpriced 单一派生、时间线索引兜底及回归测试 ([083258d](https://github.com/ArcReel/ArcReel/commit/083258d481878ffbe02a6b455235c25b9c0fbd38))
* **system-config:** skip custom models with unresolvable endpoints ([d057dd3](https://github.com/ArcReel/ArcReel/commit/d057dd3c70bfc7c8b1c4288a86cffb1f96efbd24)), closes [#4100](https://github.com/ArcReel/ArcReel/issues/4100)
* **text:** harden reasoning effort validation, overrides UI, and error redaction ([58043b2](https://github.com/ArcReel/ArcReel/commit/58043b22f78af3bbe04e35e2a5decfd5fbae940a))
* **video:** block pending_authoring entries across video admission ([8e88150](https://github.com/ArcReel/ArcReel/commit/8e8815028447201a828c22f08074963855423537)), closes [#4069](https://github.com/ArcReel/ArcReel/issues/4069)
* **video:** enforce pending_authoring at execution and restore candidate fallback ([9a4dc08](https://github.com/ArcReel/ArcReel/commit/9a4dc0843dfd727b090d38fee09f66c9ec1db094))
* **video:** 可灵新版视频端点 JWT 鉴权拒绝改为结构化能力错误与四语文案 ([93bf113](https://github.com/ArcReel/ArcReel/commit/93bf1139c432a77c90ecc41ee8d7d4aaf1260b92)), closes [#4222](https://github.com/ArcReel/ArcReel/issues/4222)


### ⚡ 性能优化

* **workspace:** 减少打开工作台首页时的全项目读取 ([c044c66](https://github.com/ArcReel/ArcReel/commit/c044c6698ff9bb2471f4693d583485ed70b40142)), closes [#4195](https://github.com/ArcReel/ArcReel/issues/4195)


### ♻️ 重构

* **agent-toolset:** consolidate MCP tool skeleton and eliminate bare HTTP bypasses ([5d79898](https://github.com/ArcReel/ArcReel/commit/5d798983decd10c6326e3970b2c6d1a12b3a8c5b)), closes [#4252](https://github.com/ArcReel/ArcReel/issues/4252)
* **agent:** retire orchestration subagents and make script plan workflow host-agnostic ([537ddfb](https://github.com/ArcReel/ArcReel/commit/537ddfbb355dfddfaf338a6d4af755ad0b3a95d9)), closes [#4251](https://github.com/ArcReel/ArcReel/issues/4251)
* **agent:** unify four-layer harness and single-source shared skills ([7a76673](https://github.com/ArcReel/ArcReel/commit/7a766739a8dc3c477650fe0fd41607faec2d34c2)), closes [#4255](https://github.com/ArcReel/ArcReel/issues/4255)
* **db:** make async engine lazy with single-point runtime binding ([9d0b2f5](https://github.com/ArcReel/ArcReel/commit/9d0b2f5ae12b1662bed156c9c2155293a0979378)), closes [#4258](https://github.com/ArcReel/ArcReel/issues/4258)


### 📚 文档

* **adr:** 记录对象存储 S3 统一、外部图片 URL 供给与媒体定位解耦决策 ([ed07a45](https://github.com/ArcReel/ArcReel/commit/ed07a454d97d0c7874d75885e6cca08c41fb8f91)), closes [#4204](https://github.com/ArcReel/ArcReel/issues/4204) [#4205](https://github.com/ArcReel/ArcReel/issues/4205) [#4206](https://github.com/ArcReel/ArcReel/issues/4206)

## [0.38.0](https://github.com/ArcReel/ArcReel/compare/v0.37.0...v0.38.0) (2026-11-27)


### 🌟 版本亮点

* **脚本规划直接修改，提示词逐单元写入：** 原来脚本规划或参考生视频提示词编写出现局部不合规时，会转入单独的「待修复草稿」面板，Agent 编辑规划期间也会锁定页面。现在取消「待修复草稿」，脚本规划直接在内容确认页标出「确认阻断项」，修改并保存至无阻断项即可确认，已有规划重新生成不合规时报错并保留原规划；参考生视频提示词编写改为逐单元写入正式脚本，部分失败时保留已写入单元，失败单元可单独重试。
* **长文本生成实时进展与并发执行：** 原来分集规划、脚本规划和提示词编写只显示「生成中」，且同时只能运行一条文本任务。现在不同项目和分集的文本任务可并发执行，界面实时显示当前阶段（等待模型响应、已接收字数、思考中或重试次数）与已耗时；等待超时不再无限挂起，分集规划遇到输出截断会自动缩小批次重试。
* **旁白配音默认跟随全局：** 原来新建项目会固定写入当时的全局配音配置，更换模型或音色还会使已有旁白配音过期。现在新建项目默认「跟随全局」，可在项目设置的「配音」页切换为「项目覆盖」，更换模型时自动重置配音语速并选用建议音色；旁白配音的时效只追踪正文，更换模型、音色或配音语速不再使已有旁白配音过期。
* **新模型与推荐更新：** MiniMax 新增 H3 图片调用端点，支持 MiniMax H3 Image 与 MiniMax H3 Image Highspeed 文生图及最多 16 张参考图编辑；Vidu 新增 Vidu Q3 Drama、Vidu Q3 Mix 与 Vidu Q3 Ad 参考生视频调用端点。同步更新了 Google Gemini、火山方舟（含 Agent Plan）和阿里百炼的推荐模型，已有配置不会被自动修改，可在「全局设置 → 默认模型」按需切换。
* **大项目性能与稳定性：** 数百集项目原来打开缓慢且容易内存溢出，现在改为按集加载，打开工作台、切换分集和批量生成期间保持流畅稳定；重启服务时无需先关闭浏览器页面，正在执行的任务与 Agent 会话会自动完成收尾。
* **更多改进：** 手动上传的视频片段支持混入旁白配音、生成字幕，并可在版本历史中双向切回；文生图与图生图使用不同模型时可分别选择分辨率；同一角色的本体资产图、衍生资产图与音色试听可并行生成；「设置 → 供应商」按厂商合并多渠道（Google Gemini 与火山方舟），界面新增「使用文档」入口。

> **升级提示**
>
> * 项目中尚未处理的旧「待修复草稿」会在升级时移入「项目回收站」（30 天内可恢复），待修复草稿面板已移除。
> * 已有完整旁白配音设置的项目升级后保持不变；配置不完整的旧项目会改为「跟随全局」，全局设置中与当前模型不匹配的旧音色会自动清理或重置。

### ✨ 新功能

* **capabilities:** 统一模型能力覆盖与请求协议边界求值 ([a87032d](https://github.com/ArcReel/ArcReel/commit/a87032d28ca9191af70237828e74c2f51631281e)), closes [#4006](https://github.com/ArcReel/ArcReel/issues/4006)
* **catalog:** 刷新出厂模型推荐与协议回退 ([e78cf84](https://github.com/ArcReel/ArcReel/commit/e78cf84bf3b7d3c75a7ef529a0e4df85ac4e06f9)), closes [#4060](https://github.com/ArcReel/ArcReel/issues/4060)
* **edit:** 在剪辑片段详情中提示转场效果以导出为准 ([778acc1](https://github.com/ArcReel/ArcReel/commit/778acc1162bbc2135998149e3355220c480f1cec)), closes [#3952](https://github.com/ArcReel/ArcReel/issues/3952)
* **frontend:** 内容确认页收口到单一规划编辑视图并实时展示确认阻断项 ([171ba88](https://github.com/ArcReel/ArcReel/commit/171ba88ae74ef5176b2ec91248d6f1e61778aba0)), closes [#4032](https://github.com/ArcReel/ArcReel/issues/4032)
* **history:** 支持项目内 SQLite 版本历史与正式提交恢复 ([8930a3c](https://github.com/ArcReel/ArcReel/commit/8930a3c609ce15500af5a9957551763989c5df96)), closes [#4046](https://github.com/ArcReel/ArcReel/issues/4046)
* **image:** MiniMax 新增 H3 图片调用端点，支持文生图与至多 16 张参考图编辑 ([e0bb274](https://github.com/ArcReel/ArcReel/commit/e0bb27456ce9f5c04745a0d94418a4f14d7ea68c)), closes [#3777](https://github.com/ArcReel/ArcReel/issues/3777)
* **image:** 收口图片能力与装配并统一 OpenRouter 物理及远端硬上限 ([60b1f59](https://github.com/ArcReel/ArcReel/commit/60b1f5912234d69398f52372f1b3962df7bbfb9f)), closes [#4014](https://github.com/ArcReel/ArcReel/issues/4014)
* move retired episode drafts to project trash on upgrade ([819686d](https://github.com/ArcReel/ArcReel/commit/819686db05f2be6a0c737c61ec609e073de59210)), closes [#4035](https://github.com/ArcReel/ArcReel/issues/4035)
* **narration:** 让旁白配音按正文判定时效并支持继承全局设置 ([c1ef1eb](https://github.com/ArcReel/ArcReel/commit/c1ef1ebdb8084d75c9566b14da236dabce533511)), closes [#4061](https://github.com/ArcReel/ArcReel/issues/4061)
* **narration:** 让项目配音默认跟随全局并支持整组覆盖 ([d0a67b5](https://github.com/ArcReel/ArcReel/commit/d0a67b590c2a51c1b047bb9b989bc95a6982bc5b)), closes [#4062](https://github.com/ArcReel/ArcReel/issues/4062)
* **perf:** 恢复启动迁移基准并冻结大项目重构前基线 ([847b7e1](https://github.com/ArcReel/ArcReel/commit/847b7e18d7eca10c449c27815ec6e73e2aeb2a6c)), closes [#4045](https://github.com/ArcReel/ArcReel/issues/4045)
* **project-settings:** 图生图与文生图使用不同模型时提供独立分辨率设置 ([d4fff6b](https://github.com/ArcReel/ArcReel/commit/d4fff6bc09a95dba9f7b9eb3ecf0886308be8e0d)), closes [#3951](https://github.com/ArcReel/ArcReel/issues/3951)
* **project:** 将版本历史迁入 SQLite 并保留 ZIP 归档兼容性 ([c0965dc](https://github.com/ArcReel/ArcReel/commit/c0965dcd112cc82b34552ba7d535ca4cf22fdb6b)), closes [#4047](https://github.com/ArcReel/ArcReel/issues/4047)
* **reference-video:** 移除提示词草稿面板并展示部分完成与失败重试 ([955a218](https://github.com/ArcReel/ArcReel/commit/955a2182c57b39d03bbded82fd23eb1ee02b4063)), closes [#4033](https://github.com/ArcReel/ArcReel/issues/4033)
* **runtime:** 收口文本能力与图像输入闸并迁移文本音频运行时装配 ([38ce8c5](https://github.com/ArcReel/ArcReel/commit/38ce8c53d9b4b1d24a8a9830abfb388b09a363ca)), closes [#4015](https://github.com/ArcReel/ArcReel/issues/4015)
* **script:** 按单元写回参考生视频提示词并恢复失败单元 ([642a7e6](https://github.com/ArcReel/ArcReel/commit/642a7e6e8150bd69e932d7a02a0c5c9da761e282)), closes [#4031](https://github.com/ArcReel/ArcReel/issues/4031)
* **script:** 支持原子增量编辑未确认的脚本规划 ([58b5aa5](https://github.com/ArcReel/ArcReel/commit/58b5aa5eea98fb7ccd61e58093a23c44eeeae68c)), closes [#4030](https://github.com/ArcReel/ArcReel/issues/4030)
* **script:** 统一脚本规划实时校验与生成结构约束 ([111d1c5](https://github.com/ArcReel/ArcReel/commit/111d1c552d7cc21f6a593c247e6c380cfead1dd7)), closes [#4028](https://github.com/ArcReel/ArcReel/issues/4028)
* **script:** 首次规划保留待修内容，失败重生成保留原规划 ([f64d48d](https://github.com/ArcReel/ArcReel/commit/f64d48d5b8e54e726b224bf1065c73d315e8f2bd)), closes [#4029](https://github.com/ArcReel/ArcReel/issues/4029)
* **settings:** 切换全局配音模型时同步配置音色与语速 ([0a21508](https://github.com/ArcReel/ArcReel/commit/0a215082f08a500563f0be9c0b2734a45ab8a9f8)), closes [#4059](https://github.com/ArcReel/ArcReel/issues/4059)
* **settings:** 按厂商收纳多渠道供应商并补充方舟 Agent Plan 条款提示 ([#3992](https://github.com/ArcReel/ArcReel/issues/3992)) ([7c1be80](https://github.com/ArcReel/ArcReel/commit/7c1be80a75a021844d5cee5cc789d52e944ff12f))
* **tasks:** 在提示词编写期间显示实时生成进展 ([1949223](https://github.com/ArcReel/ArcReel/commit/1949223ad953c29fa1b5fde7a2e8a2e0651693e0)), closes [#4121](https://github.com/ArcReel/ArcReel/issues/4121)
* **tasks:** 支持查询活跃与指定生成任务 ([ef7af5a](https://github.com/ArcReel/ArcReel/commit/ef7af5aa73b76428ab5a9a4ab24234e2042a2a20)), closes [#4018](https://github.com/ArcReel/ArcReel/issues/4018)
* **tasks:** 补齐长文本等待进度反馈、超长原文引导与等待超时提示 ([75d0137](https://github.com/ArcReel/ArcReel/commit/75d0137d3f53e8907270a1e4703a5275b86bcb4d)), closes [#4122](https://github.com/ArcReel/ArcReel/issues/4122)
* **text:** 以流式进展和终态计量执行 Responses 与 Grok 生成 ([e4df35f](https://github.com/ArcReel/ArcReel/commit/e4df35f7c36939a92c8e479596e386e7418d9438)), closes [#4119](https://github.com/ArcReel/ArcReel/issues/4119)
* **text:** 接入 Gemini 流式生成并保留自定义路径与逐请求用量 ([ef56e56](https://github.com/ArcReel/ArcReel/commit/ef56e561fc4f175b26a839cdfd9be48b669c89e1)), closes [#4120](https://github.com/ArcReel/ArcReel/issues/4120)
* **text:** 统一 OpenAI Chat 兼容通道的流式生成与计量 ([a45290c](https://github.com/ArcReel/ArcReel/commit/a45290c129c84b49853a16765694ec045f3bc40f)), closes [#4118](https://github.com/ArcReel/ArcReel/issues/4118)
* **text:** 限制流式等待并保留失败调用的已知费用 ([0ec57d1](https://github.com/ArcReel/ArcReel/commit/0ec57d192c30dc78b86e18521b3d19a400585f30)), closes [#4115](https://github.com/ArcReel/ArcReel/issues/4115)
* **ui:** 在大厅、工作区顶栏与设置关于页提供文档快捷入口 ([79ca21e](https://github.com/ArcReel/ArcReel/commit/79ca21e1ab916d7d1b4e3a7350dc474844072529)), closes [#3804](https://github.com/ArcReel/ArcReel/issues/3804)
* **video:** Vidu 支持 Q3 Drama、Mix、Ad 参考生视频 ([a6dc923](https://github.com/ArcReel/ArcReel/commit/a6dc92325a50d505565d38a7d39420545dc96406)), closes [#3864](https://github.com/ArcReel/ArcReel/issues/3864)
* **video:** 从同一次解析装配视频通道与测试连接 ([0768301](https://github.com/ArcReel/ArcReel/commit/0768301c50a3b38bd968baad864f6a197e75efd3)), closes [#4010](https://github.com/ArcReel/ArcReel/issues/4010)
* **video:** 支持切回手动上传的视频版本 ([8c315d2](https://github.com/ArcReel/ArcReel/commit/8c315d22e452d35115ff4d0aeee71c2571490d40)), closes [#4038](https://github.com/ArcReel/ArcReel/issues/4038)
* **worker:** 允许跨项目和分集并发执行文本任务 ([007f127](https://github.com/ArcReel/ArcReel/commit/007f1271941165ef1c833ff1bf290c63957ed8bb)), closes [#4116](https://github.com/ArcReel/ArcReel/issues/4116)
* **workflow:** 工作流 v3 仅报告目标集引用的资产 ([6e89d0a](https://github.com/ArcReel/ArcReel/commit/6e89d0ad632a2c940e4c488f44affd48c1cc40fd)), closes [#4050](https://github.com/ArcReel/ArcReel/issues/4050)
* **workspace:** 切换工作台按集加载与事件刷新 ([a2183b6](https://github.com/ArcReel/ArcReel/commit/a2183b6a48361a9473eee58e566c2d31c15c39c4)), closes [#4053](https://github.com/ArcReel/ArcReel/issues/4053)
* **workspace:** 提供首屏广度摘要、按需衍生引用与跨集条目定位 ([2049ac3](https://github.com/ArcReel/ArcReel/commit/2049ac36554a5071e7a98f33c514feed1b30935b)), closes [#4052](https://github.com/ArcReel/ArcReel/issues/4052)


### 🐛 Bug 修复

* **agent:** re-check session state after eviction wait and tighten concurrency tests ([9132904](https://github.com/ArcReel/ArcReel/commit/91329040ed76ccc61cabaf20843b6a4ad02b35a7)), closes [#4085](https://github.com/ArcReel/ArcReel/issues/4085)
* **agent:** wait for session eviction before deleting records ([78ef99f](https://github.com/ArcReel/ArcReel/commit/78ef99fb6168ee58ebc328ee9eb768b789d13a5f)), closes [#4085](https://github.com/ArcReel/ArcReel/issues/4085)
* **agent:** 停机时等待 Agent 会话刷盘与状态结算 ([21f4bd0](https://github.com/ArcReel/ArcReel/commit/21f4bd0a3ab47014021604b6c6036f4d7ca1bfe8)), closes [#4073](https://github.com/ArcReel/ArcReel/issues/4073)
* **agent:** 防止切换会话后显示旧响应，补全发送后遗漏的消息 ([b03b844](https://github.com/ArcReel/ArcReel/commit/b03b84404ba44520b92960e04157ef2e1080be83)), closes [#4064](https://github.com/ArcReel/ArcReel/issues/4064)
* allow longer Vidu Q3 Turbo reference prompts ([c595b29](https://github.com/ArcReel/ArcReel/commit/c595b29a1af7b795e888a5386ecd8359e1721f46)), closes [#3897](https://github.com/ArcReel/ArcReel/issues/3897)
* **assets:** 修复资产批量入队与素材导入的占用校验 ([7a08baa](https://github.com/ArcReel/ArcReel/commit/7a08baadc7997e359f7c2a1d7d2abebe7761e2fe))
* **assets:** 分开守卫资产图、衍生图与音色试听 ([ff880c4](https://github.com/ArcReel/ArcReel/commit/ff880c415f38d359e538578f2fa84cac611d8b11)), closes [#4024](https://github.com/ArcReel/ArcReel/issues/4024)
* **assets:** 应用到项目时逐项报告忙碌资产 ([c2b5716](https://github.com/ArcReel/ArcReel/commit/c2b5716671f8bd001196b37dbd5bef86e8571e23)), closes [#4020](https://github.com/ArcReel/ArcReel/issues/4020)
* **assets:** 生成任务占用资产时拦截冲突入队与导出 ([b72b342](https://github.com/ArcReel/ArcReel/commit/b72b342b3a05fa76db9ed86ab074e6142abdf140)), closes [#4019](https://github.com/ArcReel/ArcReel/issues/4019)
* **assets:** 生成期间保护项目资产的冲突写入 ([44a61fa](https://github.com/ArcReel/ArcReel/commit/44a61fa3447de01a692b20e79b547dba59c69843)), closes [#4021](https://github.com/ArcReel/ArcReel/issues/4021)
* **assets:** 资产占用时禁用入库覆盖 ([302f67c](https://github.com/ArcReel/ArcReel/commit/302f67ce7d3d68407b9aacc30d40da7ae92a451c))
* **billing:** 按实际图片请求与默认画质计算参考费用 ([9a66f67](https://github.com/ArcReel/ArcReel/commit/9a66f67c363d12f3804ff377011d85925442b5cd)), closes [#3871](https://github.com/ArcReel/ArcReel/issues/3871)
* **catalog:** 保留 Gemini 生图限流并去耦出厂快照测试 ([8e5b45d](https://github.com/ArcReel/ArcReel/commit/8e5b45de75971a88f61c1196cc21b4d4dc630f70)), closes [#4060](https://github.com/ArcReel/ArcReel/issues/4060)
* close legacy draft routes and preserve retired files through upgrades ([fb0b48a](https://github.com/ArcReel/ArcReel/commit/fb0b48a909dcf58b82a88b1646d001402dcc072f))
* **episode:** 保留切分和重置时无法重建的同号旧稿 ([ba58a15](https://github.com/ArcReel/ArcReel/commit/ba58a153ffef568b4e6e397707571d8dc3dca735)), closes [#3999](https://github.com/ArcReel/ArcReel/issues/3999)
* **episode:** 修复规划失败提示的长文本溢出与详情对比度 ([dab0f6a](https://github.com/ArcReel/ArcReel/commit/dab0f6aad251f82c5216ad413121643e6dd80890)), closes [#3811](https://github.com/ArcReel/ArcReel/issues/3811)
* **episode:** 重新规划因出错中断时，方案栏显示失败原因 ([224dbc5](https://github.com/ArcReel/ArcReel/commit/224dbc5bde3bd65b820d80ab87245a220bb243b9)), closes [#3811](https://github.com/ArcReel/ArcReel/issues/3811)
* **episode:** 锁内收齐源文快照回滚路径并统一集成细节 ([c83bb1a](https://github.com/ArcReel/ArcReel/commit/c83bb1aa4dcc3d5f225054267c878c51c9037760))
* **frontend:** 保留并发确认时的本地编辑并恢复历史提示词重试入口 ([734f846](https://github.com/ArcReel/ArcReel/commit/734f846f686f0916a295699d6df9092617d692c2))
* **frontend:** 项目快照刷新失败时不自动跳转聚焦 ([a0d895e](https://github.com/ArcReel/ArcReel/commit/a0d895e8acf0dac312d868fdb4865e711384ddce)), closes [#4066](https://github.com/ArcReel/ArcReel/issues/4066)
* **gemini-image:** 内容被拦截时报出原因，不再抛 TypeError ([#3605](https://github.com/ArcReel/ArcReel/issues/3605)) ([ed44ab2](https://github.com/ArcReel/ArcReel/commit/ed44ab25a3d25d3c4c68ffaca003fc25869a4e2c))
* **generation:** 停机时排空已受理任务并复用已提交的视频版本 ([8c32a0e](https://github.com/ArcReel/ArcReel/commit/8c32a0e621d24fbb8f8463e3265df6bcdb0f25b1)), closes [#4072](https://github.com/ArcReel/ArcReel/issues/4072)
* **history:** 支持 SQLite WAL 并发读、嵌套事务回滚并收口审查问题 ([6fed184](https://github.com/ArcReel/ArcReel/commit/6fed1842b04c28a2f4cf515a8f1b2c7fb09317c8))
* **lessons-sweep:** 从固定窗口终点读取上次巡检标记 ([fed952b](https://github.com/ArcReel/ArcReel/commit/fed952b5f25fb48a9b26e70a5878705c9ecbf988))
* **lessons-sweep:** 补全浅克隆历史后收集巡检窗口 ([2e01498](https://github.com/ArcReel/ArcReel/commit/2e01498834ebc1de3a0914c13309f0fa4103b6d3)), closes [#3824](https://github.com/ArcReel/ArcReel/issues/3824)
* **lorebook:** 按任务独立结算试听占用 ([ed7e354](https://github.com/ArcReel/ArcReel/commit/ed7e35490ece1b448c1de1d62acfa6eaaff28e87))
* **lorebook:** 音色试听任务移出最近列表后仍按任务 ID 结算 ([69e00af](https://github.com/ArcReel/ArcReel/commit/69e00af85cea42f62f3c96593308126e0648f045)), closes [#3955](https://github.com/ArcReel/ArcReel/issues/3955)
* **migrations:** 保留旧项目旁白交付与归档登记 ([73f1a95](https://github.com/ArcReel/ArcReel/commit/73f1a958d36352131a000dda742fefcc3d8a0bc1)), closes [#4058](https://github.com/ArcReel/ArcReel/issues/4058)
* **narration:** 补齐旁白配音提交前校验、目录异常透传与全局设置视觉基线 ([2278351](https://github.com/ArcReel/ArcReel/commit/2278351589f09361dc48eec634de4bb5c4895e74))
* **project:** 串行化新建与覆盖导入并验证同名项目完整性 ([3fa5c5c](https://github.com/ArcReel/ArcReel/commit/3fa5c5c67b2b1e32283da81629c1b6390046b6cc))
* **project:** 仅当前版本归档保留上传分镜图的版本证据 ([a264538](https://github.com/ArcReel/ArcReel/commit/a2645385b1fff2261d4ea335b865c066804fd0ae)), closes [#4039](https://github.com/ArcReel/ArcReel/issues/4039)
* **project:** 保留旧媒体绝对引用的目录别名 ([b58cf93](https://github.com/ArcReel/ArcReel/commit/b58cf933bdf9e53e2fc8b35d7ea4ad28a0ac1b87))
* **project:** 修复符号链接别名下的旧项目迁移 ([82de8c3](https://github.com/ArcReel/ArcReel/commit/82de8c375671d1a125cf5553f1af074eecd0bea0)), closes [#3987](https://github.com/ArcReel/ArcReel/issues/3987)
* **project:** 修复经符号链接路径升级和导入旧项目 ([e30979a](https://github.com/ArcReel/ArcReel/commit/e30979a33e4908e56f43f436182f024cc7cf090b)), closes [#3891](https://github.com/ArcReel/ArcReel/issues/3891)
* **project:** 悬空别名引用撞上副本落点时不再误改绑 ([433f415](https://github.com/ArcReel/ArcReel/commit/433f415271a6b73102baac41c15b74da061e2ace)), closes [#3987](https://github.com/ArcReel/ArcReel/issues/3987) [#3954](https://github.com/ArcReel/ArcReel/issues/3954)
* **project:** 新建项目时风格参考图上传失败，提示带上服务端给出的原因 ([9fe6564](https://github.com/ArcReel/ArcReel/commit/9fe65649ad9b3c1242a1661713aeab9829ff9bcc)), closes [#3872](https://github.com/ArcReel/ArcReel/issues/3872)
* **project:** 新建项目时风格参考图因网络或网关错误上传失败，回落到通用提示 ([7c35042](https://github.com/ArcReel/ArcReel/commit/7c350420b259fe45b30a75afa33fefe265b86b66)), closes [#3872](https://github.com/ArcReel/ArcReel/issues/3872) [#3678](https://github.com/ArcReel/ArcReel/issues/3678)
* **project:** 统一编号发号边界与回收站常量、收敛按集预览状态并校对说明 ([0b8df14](https://github.com/ArcReel/ArcReel/commit/0b8df146d177f115af0df868cd272b04ec19f849)), closes [#4054](https://github.com/ArcReel/ArcReel/issues/4054) [#4055](https://github.com/ArcReel/ArcReel/issues/4055) [#4194](https://github.com/ArcReel/ArcReel/issues/4194)
* **project:** 补齐归档历史快照一致性校验并收口 Stage 2 审查问题 ([7abbc16](https://github.com/ArcReel/ArcReel/commit/7abbc16b267fdf62b783ac5eded0a2a4041ee76b))
* **project:** 规范风格参考图上传失败后的重试提示 ([2412efc](https://github.com/ArcReel/ArcReel/commit/2412efc2e21b3e170681a60105bdb7c98f2e666c)), closes [#3896](https://github.com/ArcReel/ArcReel/issues/3896)
* **project:** 资产字段里超长的配音风格不再让视频结算失败 ([#3881](https://github.com/ArcReel/ArcReel/issues/3881)) ([fb64e26](https://github.com/ArcReel/ArcReel/commit/fb64e2689d30f4f655108474555a5a2a7b522c99))
* **project:** 避免归档导入与并发新建共用项目目录 ([32e920e](https://github.com/ArcReel/ArcReel/commit/32e920e9b50f4bd8f4f52994f5244e2d484221a7)), closes [#4087](https://github.com/ArcReel/ArcReel/issues/4087)
* **project:** 避免恢复与并发新建共用项目目录 ([fd62aa5](https://github.com/ArcReel/ArcReel/commit/fd62aa55b52433f8d90f67aed0e2f8afef9fc634)), closes [#3954](https://github.com/ArcReel/ArcReel/issues/3954)
* **prompts:** 角色资产图默认提示词去掉未设定的「体表花纹」引导 ([878864e](https://github.com/ArcReel/ArcReel/commit/878864e52278f37edeb0cf8b285ea8b1429f7116)), closes [#3678](https://github.com/ArcReel/ArcReel/issues/3678)
* **providers:** 允许无估算规则的按 token 计价图片条目收录价格，固定有声的 Vidu Mix 拒绝静音请求 ([22e9603](https://github.com/ArcReel/ArcReel/commit/22e96030cf3cbdc31fca8c3ebbb236fc4b0a5c32)), closes [#3864](https://github.com/ArcReel/ArcReel/issues/3864) [#3777](https://github.com/ArcReel/ArcReel/issues/3777)
* **providers:** 自定义视频音轨保留端点开关与模型出声事实 ([ee9dd1f](https://github.com/ArcReel/ArcReel/commit/ee9dd1ffea4d399fe5300b14ee886ab70d48aaca)), closes [#3868](https://github.com/ArcReel/ArcReel/issues/3868)
* **providers:** 试听弹窗的手填音色补上页面回归，图片计价口径写进端点与供应商文档 ([4a53414](https://github.com/ArcReel/ArcReel/commit/4a5341496fb9474cc4ebb405f1111b2e7c486822)), closes [#3858](https://github.com/ArcReel/ArcReel/issues/3858) [#3871](https://github.com/ArcReel/ArcReel/issues/3871)
* **queue:** 并发保存供应商配置或同步模型目录时，并发上限始终按最新设置生效 ([1c7f215](https://github.com/ArcReel/ArcReel/commit/1c7f215deff01553b2f0724751ab41edface8114)), closes [#3812](https://github.com/ArcReel/ArcReel/issues/3812)
* reject incomplete or excess generation references before submission ([cd65c94](https://github.com/ArcReel/ArcReel/commit/cd65c94d6e38d384fe341799ed2d96f1b31eaeeb)), closes [#3869](https://github.com/ArcReel/ArcReel/issues/3869)
* **runtime:** 对齐图片预检与报价并清理旧装配路径 ([8bfd139](https://github.com/ArcReel/ArcReel/commit/8bfd139075fd3decb2ef47aa2c19097251532872))
* **script:** 文本任务失败摘要按界面语言显示，不再带出数据库原文与给 Agent 的工具报告 ([32b25a7](https://github.com/ArcReel/ArcReel/commit/32b25a751f9f34582388fbb4224cdfaab09775b3)), closes [#3809](https://github.com/ArcReel/ArcReel/issues/3809)
* **script:** 草稿自定义校验说明随界面语言显示 ([ac70fbb](https://github.com/ArcReel/ArcReel/commit/ac70fbb54fa980f547fc5b40fc5c771b868c0bf7)), closes [#3815](https://github.com/ArcReel/ArcReel/issues/3815)
* **script:** 补齐脚本规划实时校验、重生成发号与集成审查修复 ([2a933d2](https://github.com/ArcReel/ArcReel/commit/2a933d2aa0ffef3a6d761f01bff7afa7c2419fec))
* **script:** 防止并发确认与资产改名死锁或漏改正式剧本 ([d71d5ff](https://github.com/ArcReel/ArcReel/commit/d71d5ff2aff32bc5d648aff0e1349a8049db5850)), closes [#4097](https://github.com/ArcReel/ArcReel/issues/4097)
* **server:** 停机信号到达时关闭任务准入并结束实时连接 ([5fca040](https://github.com/ArcReel/ArcReel/commit/5fca0406eac5380f9d4fc0a5c59a70fc5ae43dea)), closes [#4074](https://github.com/ArcReel/ArcReel/issues/4074)
* **server:** 收敛停机准入交接、非中断终态写库与视频结果构造 ([3a2f47a](https://github.com/ArcReel/ArcReel/commit/3a2f47a279bdbfd1b1a1a1392597966dcc09ae5a))
* **settings:** 保留换端点兼容覆盖并完善视频能力校验提示与测试边界 ([7908570](https://github.com/ArcReel/ArcReel/commit/7908570f3678395ff3f277fdca8e6e009d87ab91))
* **settings:** 修正全局旁白配音校验、预填音色隔离与界面交互边界 ([e61b190](https://github.com/ArcReel/ArcReel/commit/e61b19008cd60521691b2470f54321bd37d48cf2))
* **settings:** 按端点协议保存视频能力与成片音轨覆盖 ([c205504](https://github.com/ArcReel/ArcReel/commit/c205504a0869d82f18aa31b9d1eee48a99314fb4)), closes [#4009](https://github.com/ArcReel/ArcReel/issues/4009)
* **storyboard:** 提交分镜图时统一计入在途的上一分镜图 ([23ed593](https://github.com/ArcReel/ArcReel/commit/23ed5932e210e0ac50fdfa6320158f7ed0e4d50a)), closes [#4000](https://github.com/ArcReel/ArcReel/issues/4000)
* **tasks:** 保留长项目的活跃占用并按任务结果对账 ([37549a5](https://github.com/ArcReel/ArcReel/commit/37549a5f2450b8f3386385169d8d7a8528aa1556)), closes [#4022](https://github.com/ArcReel/ArcReel/issues/4022)
* **tasks:** 修复批次抑制、活跃任务刷新与名称归一化审查项 ([18acf12](https://github.com/ArcReel/ArcReel/commit/18acf12f3770cb9153bd37668f05a889209e7fc2))
* **tasks:** 修正长文本进展计数、快照竞争与重新规划提示 ([2f3549b](https://github.com/ArcReel/ArcReel/commit/2f3549b66d9b8904274dd714d9c895879e170b06))
* **tasks:** 让试听和批量生成按任务 ID 收尾 ([6152bbb](https://github.com/ArcReel/ArcReel/commit/6152bbb804125a468f7a6be94c77ab403897d700)), closes [#4023](https://github.com/ArcReel/ArcReel/issues/4023)
* **text:** 修复流式建连重试、截断告警与网关兼容问题 ([c78c217](https://github.com/ArcReel/ArcReel/commit/c78c2178bc930e72e2389bf401d164bb0818d881))
* **text:** 修正流式等待与断流计量并补全项目费用汇总 ([af20f66](https://github.com/ArcReel/ArcReel/commit/af20f66c1845380bfe646247840cacdb4d2fbc4f)), closes [#4115](https://github.com/ArcReel/ArcReel/issues/4115)
* **text:** 按模型输出能力规划批次并在截断时缩批重试 ([99a1f47](https://github.com/ArcReel/ArcReel/commit/99a1f4772c6f680ce90262df32404f2f9624a4ee)), closes [#4117](https://github.com/ArcReel/ArcReel/issues/4117)
* **tts:** 修复百炼配音 WAV 帧数和时长 ([ea45042](https://github.com/ArcReel/ArcReel/commit/ea450429145a1b4b5cda5769bdafa986059afefd)), closes [#3994](https://github.com/ArcReel/ArcReel/issues/3994)
* **tts:** 旁白音色候选只列能确认适用于所选型号的音色，认不出的型号照常手填 ([43ab212](https://github.com/ArcReel/ArcReel/commit/43ab212606ae0a246159344a6c54c2252d913dbc)), closes [#3858](https://github.com/ArcReel/ArcReel/issues/3858)
* **tts:** 补全百炼 WAV 头修复的占位值与尾部块边界 ([69d9b64](https://github.com/ArcReel/ArcReel/commit/69d9b64ccd68ef4149f57306b6d5a1bad2eb7bcd))
* **ui:** 悬停打开的提示首次点击时保持可见 ([82bddee](https://github.com/ArcReel/ArcReel/commit/82bddee04e6ee279dc67edff1f662e16810222e2)), closes [#4002](https://github.com/ArcReel/ArcReel/issues/4002)
* **ui:** 悬停提示点击后移出保持固定并同步受控关闭状态 ([00aceb1](https://github.com/ArcReel/ArcReel/commit/00aceb14608a5f61248ab48f45f36d014021691c)), closes [#4002](https://github.com/ArcReel/ArcReel/issues/4002)
* **ui:** 直接打开分镜和视频单元链接时定位预览 ([22ff7ee](https://github.com/ArcReel/ArcReel/commit/22ff7ee6db3a01f528f169eef91a58b69a7bdf95)), closes [#4065](https://github.com/ArcReel/ArcReel/issues/4065)
* **usage:** 使用记录的输入图标题改用独立的「参考图」文案，各生成入口补上来源路径回归 ([31f8db8](https://github.com/ArcReel/ArcReel/commit/31f8db84ef124af95d1b540433cbfa040292006f)), closes [#3810](https://github.com/ArcReel/ArcReel/issues/3810)
* **usage:** 使用记录里的参考图输入在任务结束后仍能打开，标题不再显示内部角色名 ([e28489c](https://github.com/ArcReel/ArcReel/commit/e28489c65dc8d76fa614467b74e7d58bb40cb827)), closes [#3810](https://github.com/ArcReel/ArcReel/issues/3810)
* **usage:** 在使用记录详情保留参考音频来源路径 ([6cdcf8a](https://github.com/ArcReel/ArcReel/commit/6cdcf8aa89dd31e08d1da4520aa74992095d8276)), closes [#3895](https://github.com/ArcReel/ArcReel/issues/3895)
* **video:** 为手动上传视频混入旁白并生成字幕 ([e6d2543](https://github.com/ArcReel/ArcReel/commit/e6d2543e20d80b8b66d8925750e3c57ddaef9b58)), closes [#3993](https://github.com/ArcReel/ArcReel/issues/3993)
* **video:** 保留有效裁切的剪映草稿时效并修复集成审查发现 ([1286ad8](https://github.com/ArcReel/ArcReel/commit/1286ad8cf8ceffb498095896b0fed270cf6e2a95))
* **video:** 修复视频解析类型契约、单次读取边界与回查缺陷 ([076a3d9](https://github.com/ArcReel/ArcReel/commit/076a3d94931483bb16307ba5c061db1091216b80))
* **video:** 修复音轨续跑计量与尾帧准入边界 ([2c3174e](https://github.com/ArcReel/ArcReel/commit/2c3174e76851dd2f93a0f079ed09b9bf928194c7))
* **video:** 对齐视频报价、实际请求与音频计费档位 ([8b55a23](https://github.com/ArcReel/ArcReel/commit/8b55a23da76a7e701be02af7d6985632e5a22d1a)), closes [#4013](https://github.com/ArcReel/ArcReel/issues/4013)
* **video:** 挂尾帧时按模型时长约束预检与选档 ([2d52757](https://github.com/ArcReel/ArcReel/commit/2d52757e3f16c84af28a761ce06d5cccf67bed90)), closes [#3867](https://github.com/ArcReel/ArcReel/issues/3867)
* **video:** 用同源能力快照执行视频生成并按检查点续跑 ([4c51904](https://github.com/ArcReel/ArcReel/commit/4c519048c87dda317b96b6f996c95a24e9af8c95)), closes [#4011](https://github.com/ArcReel/ArcReel/issues/4011)
* **video:** 补齐视频端点硬边界、视图降级与定义解码测试 ([5435d31](https://github.com/ArcReel/ArcReel/commit/5435d31ee09fc06df2852077c56c2acb22cc3f7b))
* **workflow:** 补齐仅衍生引用准入、合流循环重建与 v3 契约回归 ([eadc230](https://github.com/ArcReel/ArcReel/commit/eadc2300742d4ec46b30fb73124c4de2f7fa6b31))
* **workspace:** 在项目汇总返回前开放分集草稿编辑 ([0d7ec47](https://github.com/ArcReel/ArcReel/commit/0d7ec477f2f240de4d8ef71b62230f507719c32f))
* **workspace:** 按变更集刷新工作台并校正跨集条目定位 ([6730a13](https://github.com/ArcReel/ArcReel/commit/6730a13bcd89302e87312d308c0d4f9349d0ee55))
* **workspace:** 补全会话失效清理与参考生视频单元定位 ([2c68e3b](https://github.com/ArcReel/ArcReel/commit/2c68e3bc3dfa862dc231bc6e9a9c9ed11ad6e1d0))
* 保留图片模型的画质与分辨率恢复入口 ([3b838d2](https://github.com/ArcReel/ArcReel/commit/3b838d24312a968705b06685f439a87ee2b74118))
* 修复成片弹窗关闭竞态并稳定异步用例 ([#3975](https://github.com/ArcReel/ArcReel/issues/3975)) ([67cef37](https://github.com/ArcReel/ArcReel/commit/67cef373cad1cf4407e5123e442f3645e66e679f))
* 停止分集规划后保留当窗并取消后续窗口 ([b0b345e](https://github.com/ArcReel/ArcReel/commit/b0b345eeaf3f6d3284239107bbb364ac85c530eb)), closes [#3953](https://github.com/ArcReel/ArcReel/issues/3953)
* 单分镜提交按在途任务计入上一分镜图上限 ([7afdfa9](https://github.com/ArcReel/ArcReel/commit/7afdfa9c581b355cd60b34234ab3166d381a5af0))
* 单分镜提交时计入计划携带的上一分镜图 ([2da1296](https://github.com/ArcReel/ArcReel/commit/2da129647d9d81174e6e6d7743b640e608ad8769)), closes [#3899](https://github.com/ArcReel/ArcReel/issues/3899)
* 参考图超限提示与能力查询对齐规则与术语 ([0904cb8](https://github.com/ArcReel/ArcReel/commit/0904cb8e0a010f540ddedff5a25d0e5be6246872))
* 同名资产入库冲突时提供覆盖入口 ([a6209f0](https://github.com/ArcReel/ArcReel/commit/a6209f0c2252d60c9757b82530b85e3427c1b4e6)), closes [#3956](https://github.com/ArcReel/ArcReel/issues/3956)
* 补齐分集规划停止登记竞态复核与当窗提交保护 ([f8809a3](https://github.com/ArcReel/ArcReel/commit/f8809a353d971f43f8a3d84aff0840630eefd7dc)), closes [#3953](https://github.com/ArcReel/ArcReel/issues/3953)
* 让官方直连的 Vidu Q3 Mix 使用专用请求规则 ([c2f81a5](https://github.com/ArcReel/ArcReel/commit/c2f81a569b5ed5a44f18d51785a6c902c4a07375)), closes [#3898](https://github.com/ArcReel/ArcReel/issues/3898)


### ⚡ 性能优化

* **artifacts:** 按单键核对产物时效并在切集时释放规划状态 ([c0665be](https://github.com/ArcReel/ArcReel/commit/c0665be5a33f9027969863f7f1de0bd77e88be50)), closes [#4048](https://github.com/ArcReel/ArcReel/issues/4048)
* **project:** 按次归档覆盖剧本并复用分集准入数据 ([44a7860](https://github.com/ArcReel/ArcReel/commit/44a786056a3081051218f6634410d5958d6a7340)), closes [#4054](https://github.com/ArcReel/ArcReel/issues/4054)
* **workflow:** 合流跨入口的项目读取并复用目标集快照 ([d3ec1cb](https://github.com/ArcReel/ArcReel/commit/d3ec1cbe8353a60812d6fc67e18edc5fed3f8065)), closes [#4051](https://github.com/ArcReel/ArcReel/issues/4051)
* **workflow:** 按完成事实选集并分页返回逐集下一步 ([07841f3](https://github.com/ArcReel/ArcReel/commit/07841f31dcdaf30e3b23fe6dd2ef929cca0726ef)), closes [#4049](https://github.com/ArcReel/ArcReel/issues/4049)
* **workspace:** 缩短冷开工作台和直达分集的等待 ([0cb8259](https://github.com/ArcReel/ArcReel/commit/0cb8259b0b6af388dc81a03dc40494350fd8f453)), closes [#4194](https://github.com/ArcReel/ArcReel/issues/4194)


### ♻️ 重构

* **backends:** 分离内置端点清单与模型名称预填 ([b50e936](https://github.com/ArcReel/ArcReel/commit/b50e936252200f11e4e7e46765b4db4e808adc26)), closes [#4007](https://github.com/ArcReel/ArcReel/issues/4007)
* retire isolated draft quarantine workflow and repair machinery ([346bb6b](https://github.com/ArcReel/ArcReel/commit/346bb6b426835d6f23e6d459f4403d572341162c)), closes [#4034](https://github.com/ArcReel/ArcReel/issues/4034)
* **video:** 统一视频读侧求值与能力投影到单次解析快照 ([87daaf1](https://github.com/ArcReel/ArcReel/commit/87daaf1be835e7c215509907a1f465b24da5b2d1)), closes [#4012](https://github.com/ArcReel/ArcReel/issues/4012)
* **video:** 统一端点能力、设置视图与任务桶判定 ([65be7ab](https://github.com/ArcReel/ArcReel/commit/65be7ab02a6e19f0bf430b1fd6a24c7e9d410001)), closes [#4008](https://github.com/ArcReel/ArcReel/issues/4008)
* 清理残余跨层解析入口并收紧 import-linter 分层契约 ([e7a1918](https://github.com/ArcReel/ArcReel/commit/e7a1918086d8b28dad01feed070bb1f41fb8393c)), closes [#4016](https://github.com/ArcReel/ArcReel/issues/4016)


### 📚 文档

* **adr:** 定稿 Agent profile 三方同步、宫格显式切格与自定义端点键命名空间决策 ([0ebabc1](https://github.com/ArcReel/ArcReel/commit/0ebabc1452be85cf54582d324e913d6cff580763))
* **adr:** 定稿剪辑实时预览、项目订阅补读、Agent 会话取消域与入队乐观占用决策 ([c5b3bd9](https://github.com/ArcReel/ArcReel/commit/c5b3bd9182428b8694f0721be1c6524a751c7ef4)), closes [#3960](https://github.com/ArcReel/ArcReel/issues/3960)
* **adr:** 定稿市场源候选索引校验与双 registry 镜像发布决策 ([0d1a0cd](https://github.com/ArcReel/ArcReel/commit/0d1a0cdc31d604f2cc260d7f3507b8313f2c5365))
* **adr:** 明确任务活跃快照与项目资产并发占用边界 ([d52b363](https://github.com/ArcReel/ArcReel/commit/d52b363b36f89f2786c8ec9fe10201ec7b9187ae))
* **adr:** 明确手动上传视频进入统一呈现模型、成品切回与宫格边界 ([8560d8e](https://github.com/ArcReel/ArcReel/commit/8560d8e0100acef9475c4774ae33f25c09a113c6))
* **adr:** 明确无隔离草稿的脚本规划校验与提示词逐单元写回边界 ([b6daf7a](https://github.com/ArcReel/ArcReel/commit/b6daf7a013532cf5011c7d8bbc0b121c1d7efbc1))
* **adr:** 明确能力来源分层、单次解析快照与视频请求事实边界 ([d5f4544](https://github.com/ArcReel/ArcReel/commit/d5f454465967e76fc142ccf9beb38a0f762cd343))
* **adr:** 更新旁白 TTS 整体继承、旁白生成依据与目录后继推荐决策 ([4d579e6](https://github.com/ArcReel/ArcReel/commit/4d579e6feec8f790abe9dcef4bbbe13d31ed69b2))
* **adr:** 更新长文本执行运行时、等待边界与运行态进展决策 ([b925b44](https://github.com/ArcReel/ArcReel/commit/b925b441166b14f84eaa9b89a1e4c8fe5537293c))
* **adr:** 补全演示只读闸门、会话投影与引用解析边界决策并修复契约测试 ([f54a342](https://github.com/ArcReel/ArcReel/commit/f54a342225e02fa8a4745ac47114b871b01bf324))
* **adr:** 记录任务、费用、恢复、存储与迁移的长期决策 ([66afc83](https://github.com/ArcReel/ArcReel/commit/66afc831ef5953cfe1982794ff488baecb6d320e))
* **e2e:** 审校润色像素基线退役 ADR 与双语贡献指南 ([ef1de45](https://github.com/ArcReel/ArcReel/commit/ef1de4537b757f605820a2564c83d040ced87cf7))
* **guide:** 同步英文供应商指南中的模型能力说明 ([54516a0](https://github.com/ArcReel/ArcReel/commit/54516a08ed3dcd55c80d04c715ac6d2ce2a3e5d4)), closes [#3900](https://github.com/ArcReel/ArcReel/issues/3900)
* **guide:** 补充 Agent 协议要求与外部网关接入说明 ([#3995](https://github.com/ArcReel/ArcReel/issues/3995)) ([98deda5](https://github.com/ArcReel/ArcReel/commit/98deda508aac8ed3cbc9acbb1c0835197385ebc2))
* **guide:** 说明未匹配模型条目时的默认输入能力与画质选项 ([a60c0f6](https://github.com/ArcReel/ArcReel/commit/a60c0f6dde05f12129d4a50ba4f9628308b9b7a2)), closes [#3900](https://github.com/ArcReel/ArcReel/issues/3900)
* **ops:** 补充两档规模运行边界、v21 版本库迁移与工作流 v3 说明 ([314d841](https://github.com/ArcReel/ArcReel/commit/314d8418abb8ae73352880c38feadb94f88e0bf4)), closes [#4055](https://github.com/ArcReel/ArcReel/issues/4055)
* **research:** 评估方舟 Agent Plan 使用限制对 ark-agent-plan 的影响 ([#3974](https://github.com/ArcReel/ArcReel/issues/3974)) ([d0e2c68](https://github.com/ArcReel/ArcReel/commit/d0e2c68c238c98b496e2272a2da8e7d9147d8d06))
* **skills:** 发版亮点的升级提示改为列表后单列 ([#3845](https://github.com/ArcReel/ArcReel/issues/3845)) ([60e9842](https://github.com/ArcReel/ArcReel/commit/60e9842ac5529e08e4fe5ea759313378aac75850))
* **skills:** 本地 QA 启动后端时禁用父目录 .env 加载 ([5c7cf4e](https://github.com/ArcReel/ArcReel/commit/5c7cf4eae880843a255c9742a2bc12ce1a656d24))
* 整理创作 Agent 指令并统一产品用词 ([#3902](https://github.com/ArcReel/ArcReel/issues/3902)) ([0cf1442](https://github.com/ArcReel/ArcReel/commit/0cf1442638b5aafaeede0032ca053ee7c318a02c))
* 更新优雅关停、Agent 停机与生成任务所有权文档与 ADR ([0601dc7](https://github.com/ArcReel/ArcReel/commit/0601dc7d78429cf031c2219f9810af7435b430ff))
* 校准 ComfyUI 默认倍率和供应商调用结算说明 ([0399a4a](https://github.com/ArcReel/ArcReel/commit/0399a4a8de1f34e61a245579b278db46208db810))
* 说明方舟 Agent Plan 超额后付费 ([2bb07a3](https://github.com/ArcReel/ArcReel/commit/2bb07a3a2b4ab297e38eb7726341a1a66ad3a78f)), closes [#3814](https://github.com/ArcReel/ArcReel/issues/3814)
* 重整项目文档并同步中英文维护 ([#3903](https://github.com/ArcReel/ArcReel/issues/3903)) ([c59e22c](https://github.com/ArcReel/ArcReel/commit/c59e22cb63be123e69ae34f7fc6eaf190d264bb3))

## [0.37.0](https://github.com/ArcReel/ArcReel/compare/v0.36.0...v0.37.0) (2026-11-16)


### 🌟 版本亮点

* **图片画质单独选择：** GPT Image 2 系列原来用分辨率档位同时决定尺寸和画质，想要 1K 尺寸配高画质做不到，512px 档还会被官方接口以像素低于下限为由拒绝。现在项目设置和创建项目时，这些模型的图片模型下多了「画质」选项，可以和分辨率分开选；不选时为「自动（按分辨率档位）」，与升级前一样。不支持画质参数的模型不出现这个选项。
* **默认模型不再随官方数据变化：** 原来没有设置默认模型时，每次生成都取官方数据里供应商推荐的模型，同步官方数据后下一次生成可能悄悄换了模型，费用和画风随之改变。现在生成只用你自己设置的默认模型。首次配置供应商时，推荐模型会写进对应类型的默认模型；之后推荐发生变化，「全局设置 → 默认模型」会提示新的推荐，由你选择「切换」或「保留当前」。
* **火山方舟 Agent Plan 配音：** 旁白配音可以选择火山方舟 Agent Plan 的「豆包语音合成模型 2.0」，用于旁白和角色试听，直接使用已配置的 Agent Plan API Key。套餐未开通语音合成、额度用尽或音色未授权时会明确报错，不会改用按量付费接口。
* **更多改进：** 待修复草稿的违约说明随界面语言显示，并写明上下限与允许的取值；设置页配置的并发上限在启动时和官方数据同步后立即生效，供应商当前支持的每种媒体类型都能设置并发；调用记录里的失败原因随界面语言显示；Docker 镜像内置 git，Agent 按隔离方式派发子任务时不再失败。

> **升级提示**
>
> * GPT Image 2 系列不再提供 512px 档，自定义供应商的分辨率建议也去掉了 512px。已经选了 512px 的项目不会被自动修改，设置里会提示该档位已失效，生成时仍按 512px 请求、可能被供应商拒绝，点「恢复默认」即可改回。
> * 升级时会把升级前实际使用的模型写进默认模型设置，项目里只选了供应商、没选模型的，也会补成升级前会用的模型，升级前后生成用的模型不变。少数情况还原不了升级前的选择，例如从 0.34 之前的版本直接升级，这时对应类型的默认模型留空，生成时会提示你到「全局设置 → 默认模型」选择，不会擅自改用其他模型。

### ✨ 新功能

* **audio:** 方舟 Agent Plan 支持豆包语音合成配音与试听 ([9911d54](https://github.com/ArcReel/ArcReel/commit/9911d54f8c81d9a45eaa3c3ca2107b2fded8a6fe)), closes [#3747](https://github.com/ArcReel/ArcReel/issues/3747)
* **catalog:** record accepted image quality values on catalog entries ([bb336c4](https://github.com/ArcReel/ArcReel/commit/bb336c42e62e8d123c69d4c5c19c22c0a15c0b0f)), closes [#3767](https://github.com/ArcReel/ArcReel/issues/3767)
* **config:** treat builtin provider defaults as recommendations only ([9242e0e](https://github.com/ArcReel/ArcReel/commit/9242e0e48619e926b2de1e8df1a1f939d01a229d)), closes [#3761](https://github.com/ArcReel/ArcReel/issues/3761)
* **image:** send the project's chosen image quality separately from resolution ([bcc8eb4](https://github.com/ArcReel/ArcReel/commit/bcc8eb42ace069dd56dfa4abf2c39904682431e7)), closes [#3770](https://github.com/ArcReel/ArcReel/issues/3770)
* **settings:** choose image quality per project and flag stale resolution and quality ([ad62ec8](https://github.com/ArcReel/ArcReel/commit/ad62ec8e88697778e56a2128ff834f35d8b4f970)), closes [#3771](https://github.com/ArcReel/ArcReel/issues/3771)


### 🐛 Bug 修复

* **agent:** 安全检查失败时阻止工具执行 ([7322f57](https://github.com/ArcReel/ArcReel/commit/7322f57ee3647d7bea260d80dc32ae1e0f6ea8b9)), closes [#3760](https://github.com/ArcReel/ArcReel/issues/3760)
* **archive:** clean failed export snapshots immediately ([9aaa45c](https://github.com/ArcReel/ArcReel/commit/9aaa45c7dc79301935a99cb5cea1cad601fc4fe7)), closes [#3756](https://github.com/ArcReel/ArcReel/issues/3756)
* **archive:** preserve referenced content during import repair ([793db95](https://github.com/ArcReel/ArcReel/commit/793db959f2da83b5f8aded01b5c813749b4de310)), closes [#3758](https://github.com/ArcReel/ArcReel/issues/3758)
* **catalog:** rebuild cached image backends after official catalog sync ([6f2fffc](https://github.com/ArcReel/ArcReel/commit/6f2fffca7d4aef421cc6ec12809ca049c1e257f6)), closes [#3780](https://github.com/ArcReel/ArcReel/issues/3780)
* **config:** keep each instance's pre-upgrade models when defaults become recommendations ([10ab99d](https://github.com/ArcReel/ArcReel/commit/10ab99d0d18817143471f4ce1c56a6cf66ba0da3))
* **docker:** 镜像内置 git，Agent 要求 worktree 隔离派发子智能体时不再被拒 ([#3798](https://github.com/ArcReel/ArcReel/issues/3798)) ([475ad3c](https://github.com/ArcReel/ArcReel/commit/475ad3c48c6bc6b63cd8eb2fac2cd859e3e402db))
* **generation:** apply saved concurrency limits at startup and after catalog sync ([f9d80ee](https://github.com/ArcReel/ArcReel/commit/f9d80eeb07b1633c667ee6f64265fd2582a9004f)), closes [#3788](https://github.com/ArcReel/ArcReel/issues/3788)
* **generation:** guide missing text models to default model settings ([0382908](https://github.com/ArcReel/ArcReel/commit/038290834f06656569c42e7a2f3d1265290951b3)), closes [#3787](https://github.com/ArcReel/ArcReel/issues/3787)
* **planning:** constrain speakers by reference audio limit ([afa75a7](https://github.com/ArcReel/ArcReel/commit/afa75a70c318aac58372c57d44026bbe6e28d8fe)), closes [#3754](https://github.com/ArcReel/ArcReel/issues/3754)
* **planning:** gate speaker limit on the native voice tier ([2f7a833](https://github.com/ArcReel/ArcReel/commit/2f7a833fd92690a0cc37df4cca66d13b0d5ba4cc)), closes [#3754](https://github.com/ArcReel/ArcReel/issues/3754)
* **providers:** show concurrency settings for every media type a provider currently supports ([971f58a](https://github.com/ArcReel/ArcReel/commit/971f58ad72e6a068aaf3021aabcf7a5f427064c6)), closes [#3785](https://github.com/ArcReel/ArcReel/issues/3785)
* **script:** 按单元参考图状态约束说话人数 ([cc26124](https://github.com/ArcReel/ArcReel/commit/cc26124be432dc7851e11b659d8e1def1098bcd3)), closes [#3783](https://github.com/ArcReel/ArcReel/issues/3783)
* **script:** 草稿结构不符时网页写明上下限与允许的取值 ([b1a514f](https://github.com/ArcReel/ArcReel/commit/b1a514fafcdf6a4e2ac581608bab303700931fdf)), closes [#3808](https://github.com/ArcReel/ArcReel/issues/3808)
* **script:** 草稿违约说明随界面语言显示 ([e8e915e](https://github.com/ArcReel/ArcReel/commit/e8e915ecb70ba04f878c711d9584fc6aa8bcc51e)), closes [#3784](https://github.com/ArcReel/ArcReel/issues/3784)
* **settings:** 自定义供应商的图片分辨率建议去掉 512px ([7b82a1d](https://github.com/ArcReel/ArcReel/commit/7b82a1de4ad8bbdf65f446dc1ce07bed257e3123)), closes [#3786](https://github.com/ArcReel/ArcReel/issues/3786)
* **usage:** allow PostgreSQL voice sample usage records without exposing SQL ([0efa439](https://github.com/ArcReel/ArcReel/commit/0efa43944438a28fea2caf0a0dc5a4f473975b5e)), closes [#3793](https://github.com/ArcReel/ArcReel/issues/3793)
* **usage:** localize recorded domain failures with bounded parameters ([9da1bd4](https://github.com/ArcReel/ArcReel/commit/9da1bd48f8e2bac8c9d8097587eb686ab7fb36c5)), closes [#3782](https://github.com/ArcReel/ArcReel/issues/3782)
* **usage:** match failure detail wording with task reasons ([55b2017](https://github.com/ArcReel/ArcReel/commit/55b20174df35a1d637910826ee3cccbe2004e74d)), closes [#3755](https://github.com/ArcReel/ArcReel/issues/3755) [#3748](https://github.com/ArcReel/ArcReel/issues/3748)
* **usage:** preserve and localize media failure details ([a2e7a02](https://github.com/ArcReel/ArcReel/commit/a2e7a02a33e16796c6a546bbb796f901b41de0a5)), closes [#3748](https://github.com/ArcReel/ArcReel/issues/3748)
* **versions:** protect rollback targets during video finalization ([34f21b3](https://github.com/ArcReel/ArcReel/commit/34f21b3120c3b2cb9d5dde42461f308da181db6e)), closes [#3755](https://github.com/ArcReel/ArcReel/issues/3755)


### ♻️ 重构

* **audio:** 方舟 Agent Plan 语音合成的失败隔离与连接失败说明 ([a375af2](https://github.com/ArcReel/ArcReel/commit/a375af22ef71e2019ab0e145073c9f0328dcdf2f))
* **script:** 违约文案登记在独立前缀下并补全显示细节 ([de13a07](https://github.com/ArcReel/ArcReel/commit/de13a0763466fffddba8ed8e818ac0543a6155d3)), closes [#3784](https://github.com/ArcReel/ArcReel/issues/3784)
* **usage:** share failure detail trimming and expected file types with tasks ([816c345](https://github.com/ArcReel/ArcReel/commit/816c345883f9326e6a798209ec91a7c52916c655)), closes [#3782](https://github.com/ArcReel/ArcReel/issues/3782)

## [0.36.0](https://github.com/ArcReel/ArcReel/compare/v0.35.0...v0.36.0) (2026-11-10)


### 🌟 版本亮点

* **供应商素材库：** 写实角色图交给 Seedance 时可能因隐私信息被拒。现在可以把资产图和角色衍生图上传到火山方舟或 BytePlus 素材库，审核入库后，生成时直接引用素材；也可以从素材库选择已经通过审核的图片，保存为资产图的新版本。上传需要先在全局设置的「素材库与存储」中配置对象存储作为中转，从素材库选择图片不需要。为密钥绑定素材库账号后，参考生视频自动使用已入库的素材，入库未完成或失败时会明确报错。Agent 同样可以上传、选择素材和解除关联。
* **图片保存到对象存储：** 在「新增图片保存位置」中选择「对象存储」（目前支持 TOS）后，新生成、上传和导入的图片保存到自己的存储桶，本机不必长期保留全部图片。默认仍为本地，已有图片不会迁移。远端图片可以照常预览、编辑和用于分镜与视频生成；清理本地缓存后，ArcReel 会按需取回。删除的远端图片版本可以从项目回收站恢复。
* **模型下线提醒：** 供应商的模型列表会标出「即将下线」和「已下线」。设置或项目中选中的模型即将下线或已下线时，会在原处提示下线日期和官方建议的替代模型，替代模型可用时可以一键切换。已下线的模型不再出现在候选中，也不会被设为默认。
* **新模型：** 视频新增可灵 4.0、可灵 4.0 Flash、可灵 3.0 Turbo，AI Studio 的 Gemini Omni 1.1 Flash 与 1.2 Flash，以及 Vidu Q4 Preview；Vidu Q2 首尾帧支持 9–10 秒，MiniMax H3 支持 480P。图片新增可灵单参考图生图。配音新增 Grok TTS 和阿里百炼的 Qwen Audio。这些模型随最新的官方数据提供，实例需要能联网获取官方数据。
* **模型设置：** 每个模型的「模型信息」显示它实际支持的输入和参考图上限；自定义供应商和自己添加的模型可以修改参考图上限。在内置供应商下添加模型时可以选择调用端点。参考图超出上限时，提交前就会提示，不再在生成时被截掉。需要更高 ArcReel 版本的模型会在设置中置灰，并标出所需版本。
* **俄语：** 新增俄语界面语言，项目源语言也支持俄语。
* **更多改进：** 已有剧本的集可以在集页查看本集原文；历史版本可以从版本浮层移入项目回收站；ComfyUI 支持参考音频与画幅节点绑定。

### ✨ 新功能

* **agent:** 内嵌与外部 Agent 可以查询、上传、选择供应商素材库素材并解除关联 ([374a140](https://github.com/ArcReel/ArcReel/commit/374a1402a3a13651a1d3908db170f9252ab863c9)), closes [#3565](https://github.com/ArcReel/ArcReel/issues/3565)
* **archive:** 归档带远端图片的真实内容，另一实例导入时按自己的全局设置保存到本地或对象存储 ([f10674f](https://github.com/ArcReel/ArcReel/commit/f10674f175dd9b57c1379d2202bee321f4442db9)), closes [#3569](https://github.com/ArcReel/ArcReel/issues/3569)
* **archive:** 项目归档带上图片的可用供应商素材关联，导入到同一云账号的实例后生成可以直接使用这些素材 ([a23735f](https://github.com/ArcReel/ArcReel/commit/a23735f0f89a082b01dbd65161135527cd777747)), closes [#3649](https://github.com/ArcReel/ArcReel/issues/3649)
* **asset-library:** 上传资产图到火山或 BytePlus 素材库，按图片版本管理关联与入库状态 ([4005b27](https://github.com/ArcReel/ArcReel/commit/4005b2746bca2eda5c877e1497f6d74452bb2233)), closes [#3562](https://github.com/ArcReel/ArcReel/issues/3562)
* **asset-library:** 从火山或 BytePlus 素材库选择已有图片，取回原图保存为资产图新版本并建立关联 ([12ee371](https://github.com/ArcReel/ArcReel/commit/12ee37134ab392581800bae0b2600184ae822039)), closes [#3564](https://github.com/ArcReel/ArcReel/issues/3564)
* **asset-library:** 全局资产库的图片按存储选择保存到远端并随图片带上供应商素材关联，删除来源后库与已应用的项目照常可用 ([9f81637](https://github.com/ArcReel/ArcReel/commit/9f81637eaafc39ffb2b9d8fe54dc2c365a72b26d)), closes [#3570](https://github.com/ArcReel/ArcReel/issues/3570)
* **asset-library:** 参考生视频按实际推理凭证使用供应商素材，入库未完成或失败时明确报错 ([91a1759](https://github.com/ArcReel/ArcReel/commit/91a17599f927bc5c348e9c0575f02def39e3a30c)), closes [#3563](https://github.com/ArcReel/ArcReel/issues/3563)
* **asset-library:** 角色衍生图可以上传到供应商素材库、查看与解除关联，并从素材库选择已有图片 ([8576540](https://github.com/ArcReel/ArcReel/commit/85765409bf846505be8bbd75c58bf8c7943f4792)), closes [#3564](https://github.com/ArcReel/ArcReel/issues/3564)
* **asset-library:** 设置页配置对象存储与素材库账号并浏览供应商素材 ([5fbc57e](https://github.com/ArcReel/ArcReel/commit/5fbc57eacb6286b979e9f33d835e49bf6f0c6160)), closes [#3561](https://github.com/ArcReel/ArcReel/issues/3561)
* **billing:** GPT Image 2.5 也能预估输出 token，图片 token 估算按模型条目上的估算基数 ([f3a21ee](https://github.com/ArcReel/ArcReel/commit/f3a21eea4f768a5591f541003e9e546f833334c6)), closes [#3640](https://github.com/ArcReel/ArcReel/issues/3640)
* **catalog:** release official model data after each ArcReel release ([7e6da8e](https://github.com/ArcReel/ArcReel/commit/7e6da8eb8e6f7e2e067a6d7caf009a90220d4dde)), closes [#3705](https://github.com/ArcReel/ArcReel/issues/3705)
* **catalog:** show official models that need a newer ArcReel version in settings instead of hiding them ([59c8b1a](https://github.com/ArcReel/ArcReel/commit/59c8b1acfd4cba2bf84c07f05663469a88b62efd)), closes [#3706](https://github.com/ArcReel/ArcReel/issues/3706)
* **catalog:** 供应商模型列表显示「即将下线」「已下线」，已下线的内置模型不再作候选、默认或被调用 ([6c51896](https://github.com/ArcReel/ArcReel/commit/6c51896a9bd6f0bcdcfae255ec18ea00023db472)), closes [#3621](https://github.com/ArcReel/ArcReel/issues/3621)
* **catalog:** 官方模型按数据声明的调用端点装配 ([4adcaec](https://github.com/ArcReel/ArcReel/commit/4adcaeccebe521d857c7dc5c4f90a9af05774c8c)), closes [#3647](https://github.com/ArcReel/ArcReel/issues/3647)
* **catalog:** 模型条目可以记录上线日期、关停日期与官方后继，目录校验拦下带关停日期的默认模型与无效后继 ([a9ecbb6](https://github.com/ArcReel/ArcReel/commit/a9ecbb64f34ed3a2aa48f94f06190b9030eed71b)), closes [#3619](https://github.com/ArcReel/ArcReel/issues/3619)
* **catalog:** 模型条目可以记录参考图上限、视频输入方式与图片 token 估算基数 ([6d43a64](https://github.com/ArcReel/ArcReel/commit/6d43a6437f6b9572e7569f61a4abc3d54df8a9c3)), closes [#3634](https://github.com/ArcReel/ArcReel/issues/3634)
* **catalog:** 用户改过的模型条目升级后保留原有的参考图上限、输入方式与 token 估算 ([39d9da4](https://github.com/ArcReel/ArcReel/commit/39d9da4f3a40bedc3bc5d8163bfbb93d3b4982c2)), closes [#3637](https://github.com/ArcReel/ArcReel/issues/3637)
* **catalog:** 目录数据的供应商模型可以声明调用端点，格式包附带内置调用端点清单 ([1711ddb](https://github.com/ArcReel/ArcReel/commit/1711ddb3e2e3bf4f4173d358931e98ef2a4841eb)), closes [#3645](https://github.com/ArcReel/ArcReel/issues/3645)
* **comfyui:** 支持参考音频与画幅节点绑定 ([a4aaba5](https://github.com/ArcReel/ArcReel/commit/a4aaba51049076899cd9f04c528511884aaf3bb0)), closes [#3528](https://github.com/ArcReel/ArcReel/issues/3528)
* **custom-provider:** MiniMax H3 视频端点支持 480P 分辨率 ([fc1ab3a](https://github.com/ArcReel/ArcReel/commit/fc1ab3ad5a71aed33f3f598248b83ecaa16b300b)), closes [#3704](https://github.com/ArcReel/ArcReel/issues/3704)
* **custom-provider:** 自定义供应商的模型对应条目下线后不再作候选或默认，调用直接报下线，不回退默认模型 ([fe52644](https://github.com/ArcReel/ArcReel/commit/fe52644d8818277278b9720ef060c15b0a003a66)), closes [#3622](https://github.com/ArcReel/ArcReel/issues/3622)
* **episode:** 已有剧本的集可在集页查看本集原文 ([883504d](https://github.com/ArcReel/ArcReel/commit/883504dbc239f5e075f102562b20e5c61b8a20f8)), closes [#3724](https://github.com/ArcReel/ArcReel/issues/3724)
* **i18n:** add Russian interface language ([bc725e0](https://github.com/ArcReel/ArcReel/commit/bc725e0450809be0017a41470b4db010d11a0c82))
* **i18n:** support Russian as a project source language ([2cf2186](https://github.com/ArcReel/ArcReel/commit/2cf2186dcb6cb3ba9c955f6800e8be0b5896c7dc))
* **i18n:** translate model-lifecycle keys into Russian ([a791589](https://github.com/ArcReel/ArcReel/commit/a791589de2be53aaae85e27206b62eaffa451262))
* **i18n:** translate upstream storage and asset-library keys into Russian ([c9009a9](https://github.com/ArcReel/ArcReel/commit/c9009a97ff8e499334af1117d5d42b06088b6f8e))
* **image:** 图片参考图上限按模型条目与调用通道取较小值，超出时提交前报错，不再被后端按型号名静默截断 ([756921b](https://github.com/ArcReel/ArcReel/commit/756921b87611ee2a95ae21c0d9cee6e3988ec801)), closes [#3638](https://github.com/ArcReel/ArcReel/issues/3638)
* **image:** 图片模型按所选调用端点确定尺寸与计量 ([000ff6b](https://github.com/ArcReel/ArcReel/commit/000ff6bbcef313da5c3d6b1aac3637da29e6d075)), closes [#3642](https://github.com/ArcReel/ArcReel/issues/3642)
* **providers:** add a DashScope SpeechSynthesizer TTS endpoint for qwen-audio models ([37eda99](https://github.com/ArcReel/ArcReel/commit/37eda991627962f8d584b497842bb70d7f95dfb1)), closes [#3698](https://github.com/ArcReel/ArcReel/issues/3698)
* **providers:** add a Kling video endpoint for the new model-path API ([048cf3e](https://github.com/ArcReel/ArcReel/commit/048cf3e0ae6bc7bcc88adfae18edd0aca5acf9b9)), closes [#3697](https://github.com/ArcReel/ArcReel/issues/3697)
* **providers:** support Kling single-reference image generation ([aa7a365](https://github.com/ArcReel/ArcReel/commit/aa7a36550cbd9deb5df30a578b0af2393407ab1e)), closes [#3702](https://github.com/ArcReel/ArcReel/issues/3702)
* **providers:** 为 Grok、Vidu 和可灵视频提供明确的调用端点 ([ba49b0d](https://github.com/ArcReel/ArcReel/commit/ba49b0d1385a8f5126cf645054be4347cb826b0f)), closes [#3644](https://github.com/ArcReel/ArcReel/issues/3644)
* **providers:** 内置 Grok 供应商支持 TTS 配音 ([0ee6253](https://github.com/ArcReel/ArcReel/commit/0ee62530b00862d98c507ef4f044c729e59c4367)), closes [#3701](https://github.com/ArcReel/ArcReel/issues/3701)
* **server:** /health 返回镜像构建 commit，供部署实例确认运行版本 ([4cb91e1](https://github.com/ArcReel/ArcReel/commit/4cb91e12b285819f57c0ade6aed43c1fd014bd4d))
* **settings:** allow image reference limit overrides ([f32312d](https://github.com/ArcReel/ArcReel/commit/f32312d9e8113ab57ead248666d2060d8dbff0b8)), closes [#3694](https://github.com/ArcReel/ArcReel/issues/3694)
* **settings:** 内置供应商下添加的模型可以选择调用端点，添加时按名字预填，已添加的模型保持原有通道 ([71377c1](https://github.com/ArcReel/ArcReel/commit/71377c1feb7e1990cfc589dec96ede2612d071f6)), closes [#3633](https://github.com/ArcReel/ArcReel/issues/3633)
* **settings:** 启动时不再按写死的映射改写设置里的旧型号，引用处改为提示下线或不可用 ([0e3b7a2](https://github.com/ArcReel/ArcReel/commit/0e3b7a216922c00ef58a02fc4752a3fed53c956a)), closes [#3626](https://github.com/ArcReel/ArcReel/issues/3626)
* **settings:** 按用途指定模型的下拉列出不能用于这一处的模型并写明原因 ([4b377a7](https://github.com/ArcReel/ArcReel/commit/4b377a76cf56c0c763eac6076a3c03eeb870fb2a)), closes [#3635](https://github.com/ArcReel/ArcReel/issues/3635)
* **settings:** 设置页对所有供应商模型展示生效能力，官方收录的只读，图片模型显示参考图上限，未声明的数值显示「未收录」 ([1a2d6f2](https://github.com/ArcReel/ArcReel/commit/1a2d6f2ff77cc7e313d13cfd1f3164d4c0bbd733)), closes [#3648](https://github.com/ArcReel/ArcReel/issues/3648)
* **settings:** 选中的模型即将下线或已下线时，设置与项目里就地提示下线日期与官方后继，后继可用时一键切换 ([239b907](https://github.com/ArcReel/ArcReel/commit/239b907f56aae4bcc719143a519f4bb3e5043a33)), closes [#3623](https://github.com/ArcReel/ArcReel/issues/3623)
* **storage:** 手动上传分镜图、角色衍生图与宫格图，以及从供应商素材库导入的图片，按存储选择保存到本地或对象存储 ([6e378e4](https://github.com/ArcReel/ArcReel/commit/6e378e44eb91f719bdcf79f3fc6b106fde43550b)), closes [#3650](https://github.com/ArcReel/ArcReel/issues/3650)
* **storage:** 设置页可以把新增图片的保存位置切到对象存储，默认本地，切回本地只影响之后的新图片 ([5e63173](https://github.com/ArcReel/ArcReel/commit/5e6317380f01ffa5898cf1a4c84d7a0ac673a667)), closes [#3571](https://github.com/ArcReel/ArcReel/issues/3571)
* **storage:** 资产图可经正式提交保存到对象存储，清理本地工作文件后预览、缩略图与版本切换从远端取回 ([15dbf1d](https://github.com/ArcReel/ArcReel/commit/15dbf1ddd60b3b52cd74e113b74f8d4c847324cc)), closes [#3566](https://github.com/ArcReel/ArcReel/issues/3566)
* **storage:** 远端图片可用于图片编辑、分镜与视频生成，新生成的图片按存储选择保存到远端，清理缓存不改变时效与规划 ([d945dea](https://github.com/ArcReel/ArcReel/commit/d945dea70fd39ebe8ddbdc90bf1e26a01988c84e)), closes [#3567](https://github.com/ArcReel/ArcReel/issues/3567)
* **storage:** 远端图片版本可从回收站恢复回原对象，正式对象在仍有版本、回收站或其他引用时保留，彻底删除后统一回收 ([b56e387](https://github.com/ArcReel/ArcReel/commit/b56e3879c31397f8f5a35e725b1d343e05993d16)), closes [#3568](https://github.com/ArcReel/ArcReel/issues/3568)
* **versions:** 每次提交的图片成为有稳定身份与内容摘要的内容版本，恢复前校验快照 ([e0be234](https://github.com/ArcReel/ArcReel/commit/e0be234ed713eb70cd827be955ae6b15c8c9f037)), closes [#3560](https://github.com/ArcReel/ArcReel/issues/3560)
* **versions:** 版本浮层可把历史版本移入项目回收站 ([53b8b62](https://github.com/ArcReel/ArcReel/commit/53b8b623f2a51d18039fe7b9430a85658896173d)), closes [#3527](https://github.com/ArcReel/ArcReel/issues/3527)
* **video:** call Gemini Omni through the Interactions API endpoints ([4221a0c](https://github.com/ArcReel/ArcReel/commit/4221a0cdc49dab860610cea6120f544f4e715e78)), closes [#3699](https://github.com/ArcReel/ArcReel/issues/3699)
* **video:** Seedance 1.x、2.0、2.5 各成一个调用端点，模型按所选端点调用，不再按型号名认定代际 ([d81c258](https://github.com/ArcReel/ArcReel/commit/d81c258d8d82e84b9abdf9592b5a46fd49bcbaa1)), closes [#3641](https://github.com/ArcReel/ArcReel/issues/3641)
* **video:** 视频模型按调用端点确定请求与音轨 ([8e223b9](https://github.com/ArcReel/ArcReel/commit/8e223b93c7b014cf50515a1e8b9ee38da4a23665)), closes [#3643](https://github.com/ArcReel/ArcReel/issues/3643)
* **video:** 视频的首尾帧、参考图与参考音频按模型条目与调用通道两侧求值，后端不再按型号名声明输入能力 ([a36e24f](https://github.com/ArcReel/ArcReel/commit/a36e24f678c8ee1b6ae6e740153b093f55b3636d)), closes [#3639](https://github.com/ArcReel/ArcReel/issues/3639)
* **vidu:** add a Q4 video endpoint and allow 9-10 s start-end frames on Q2 ([486a79a](https://github.com/ArcReel/ArcReel/commit/486a79a19d52cd1e64a785a02147821b34801a73)), closes [#3703](https://github.com/ArcReel/ArcReel/issues/3703)


### 🐛 Bug 修复

* **agent:** 提示词预览按项目生成模式定位参考视频单元 ([7149433](https://github.com/ArcReel/ArcReel/commit/7149433a21b3981da521e35b517a1fbe3356cc87)), closes [#3684](https://github.com/ArcReel/ArcReel/issues/3684)
* **agent:** 支持参考视频单元的最终提示词预览 ([12be80f](https://github.com/ArcReel/ArcReel/commit/12be80fed07396582b70398ff88da2d00f179a2e)), closes [#3684](https://github.com/ArcReel/ArcReel/issues/3684)
* **asset-library:** 修复素材导入保真与界面并发状态 ([bf3b768](https://github.com/ArcReel/ArcReel/commit/bf3b768d8c95a9c341aa53b759106fa7ae3e13ae))
* **asset-library:** 素材库账号换成另一个云账号的 Access Key 后，不再选用或推进原账号的素材关联 ([9c9a63b](https://github.com/ArcReel/ArcReel/commit/9c9a63b749e7aec1166ee78ad4d2d5de26776f9e)), closes [#3562](https://github.com/ArcReel/ArcReel/issues/3562)
* **asset-library:** 素材库集成与审查修复，导入与入库更稳，供应商视频请求按绑定条目构造 ([e8b9393](https://github.com/ArcReel/ArcReel/commit/e8b93930b920f04c4f5636bff0911e86d1c0e4b5))
* **asset-library:** 素材引用按模型条目认定，提交前的检查、批量预览与报价同样指出不可用的关联 ([5ed9cc4](https://github.com/ArcReel/ArcReel/commit/5ed9cc47a31c36e83746647607fe9db7caa45bc9)), closes [#3563](https://github.com/ArcReel/ArcReel/issues/3563)
* **billing:** 绑定条目的视频模型按关联的模型预估、报价与计量，与官方模型一致 ([031ef0b](https://github.com/ArcReel/ArcReel/commit/031ef0b6125f319fb945f19d59ce89f950398d32)), closes [#3652](https://github.com/ArcReel/ArcReel/issues/3652)
* **capabilities:** 测试连接与生产出图共用同一道图片能力校验，设置页按服务端给出的维度顺序展示生效能力，用户文档改写能力取值规则 ([13051ca](https://github.com/ArcReel/ArcReel/commit/13051ca5d310c98c3fcf4daf2bac9a6fa24bcf2c))
* **catalog:** GPT Image 2.6 低、中质量档可按官方系数预估输出 token ([4e862f1](https://github.com/ArcReel/ArcReel/commit/4e862f1cfff78b4644fee6e9057e37fd445555da)), closes [#3708](https://github.com/ArcReel/ArcReel/issues/3708)
* **catalog:** keep version-gated model names keyboard accessible ([d497095](https://github.com/ArcReel/ArcReel/commit/d49709549bf0201c2fe70152ce6e74dfb4cb07e6))
* **catalog:** 测试按刷新后的出厂快照取样，ADR 与端点声明的严格校验对齐 ([07b65c9](https://github.com/ArcReel/ArcReel/commit/07b65c903bc0c9133b45c42a4faf2453ef295b39)), closes [#3647](https://github.com/ArcReel/ArcReel/issues/3647)
* **catalog:** 用户停用了内置供应商的默认模型时，裸供应商覆盖、缺模型的任务与装配都不再补它 ([60ac817](https://github.com/ArcReel/ArcReel/commit/60ac817a31c5fbb15ac3edb6d6c43e6836cd5c81)), closes [#3621](https://github.com/ArcReel/ArcReel/issues/3621)
* **catalog:** 目录数据校验拦下参考音频总时长为负或非有限、质量档为空，以及接受参考音频但数量上限为 0 的条目 ([690fd7f](https://github.com/ArcReel/ArcReel/commit/690fd7f459fb05d09f593fb1781c0741629a1079))
* **comfyui:** 已有工作流不再因画幅候选无法保存 ([cdf2a88](https://github.com/ArcReel/ArcReel/commit/cdf2a8894c7490fe76caf660706098a1395fa5bc)), closes [#3528](https://github.com/ArcReel/ArcReel/issues/3528)
* **custom-provider:** 模型关联模型目录条目后，参考图上限等视频通道能力按关联的模型取得 ([9977454](https://github.com/ArcReel/ArcReel/commit/997745461cee77070054090828f55d299f5d0c45)), closes [#3563](https://github.com/ArcReel/ArcReel/issues/3563)
* **dashscope:** treat the generic video endpoint as always-on audio ([01d40ed](https://github.com/ArcReel/ArcReel/commit/01d40ed308bbc5237aa6a6738bd5f103581799cc)), closes [#3693](https://github.com/ArcReel/ArcReel/issues/3693)
* **e2e:** record fixtures without online catalog sync ([c3858d5](https://github.com/ArcReel/ArcReel/commit/c3858d59373954362a50134fdb61a61ab75a6da9)), closes [#3669](https://github.com/ArcReel/ArcReel/issues/3669)
* explain missing text provider when uploading style images ([a2ca228](https://github.com/ArcReel/ArcReel/commit/a2ca2282d90a07b0ae6e7bba39e6527e2e594428)), closes [#3663](https://github.com/ArcReel/ArcReel/issues/3663)
* **file-view:** 清理缓存后远端历史版本仍可在文件视图列出、预览与删除，Agent 删除同样可用 ([169fd69](https://github.com/ArcReel/ArcReel/commit/169fd69f48992ed2d29ef4b698284ea7148bc484)), closes [#3651](https://github.com/ArcReel/ArcReel/issues/3651)
* **generation:** keep failed tasks attributed to the selected provider ([d4c574b](https://github.com/ArcReel/ArcReel/commit/d4c574b93b910a69dd0e36b265fdc34985204f0e)), closes [#3671](https://github.com/ArcReel/ArcReel/issues/3671)
* **generation:** worker 主循环单轮出错不再让整个 worker 退出 ([#3659](https://github.com/ArcReel/ArcReel/issues/3659)) ([2a88b03](https://github.com/ArcReel/ArcReel/commit/2a88b03a5d9ae2ec53ecc7ea51e527966633aba4))
* **generation:** 关停日期前已提交的视频任务，服务重启后续跑照常取回结果，不再报模型已下线 ([de54d01](https://github.com/ArcReel/ArcReel/commit/de54d0113933774489213c10666f14ee7a839871)), closes [#3668](https://github.com/ArcReel/ArcReel/issues/3668)
* **generation:** 参考图超限提示只按生效上限选文案，不再认 Sora 型号名 ([9239d68](https://github.com/ArcReel/ArcReel/commit/9239d68038baf281053749c415638554d0ca756f)), closes [#3691](https://github.com/ArcReel/ArcReel/issues/3691)
* **generation:** 请求事实沿用后端构造端点 ([6f76210](https://github.com/ArcReel/ArcReel/commit/6f7621083b6e4eb72fbfb49ccd70db946368a604)), closes [#3692](https://github.com/ArcReel/ArcReel/issues/3692)
* **grok:** lowercase image resolution before passing to xai-sdk ([a3f1c0a](https://github.com/ArcReel/ArcReel/commit/a3f1c0a57d4663d2b19e06bfa36298e461d4880d)), closes [#3675](https://github.com/ArcReel/ArcReel/issues/3675)
* **i18n:** align Russian provider descriptions with current English copy ([2b4760e](https://github.com/ArcReel/ArcReel/commit/2b4760e9e3dac4c01be15b18f533f62aaa1108fe))
* **i18n:** clarify Russian wording for retained edits and narration audio ([f61427a](https://github.com/ArcReel/ArcReel/commit/f61427a7e7aa901eae825cce915f7f73c16785e9))
* **i18n:** complete Russian locale for current main ([968a533](https://github.com/ArcReel/ArcReel/commit/968a53392851d0057ae21b86d1792e072d5b6438))
* **migrations:** 升级后读不到文件的引用保持缺失，不再读到别的资产的内容 ([9524340](https://github.com/ArcReel/ArcReel/commit/9524340d476047385124a729fdc5a6d61279bf30)), closes [#3515](https://github.com/ArcReel/ArcReel/issues/3515)
* **migrations:** 升级时共用文件不再替换同资产其他字段的内容 ([8616a5b](https://github.com/ArcReel/ArcReel/commit/8616a5b9874ba4f3c9e76e5512d0a05cbaa1d60c)), closes [#3515](https://github.com/ArcReel/ArcReel/issues/3515)
* **models:** name a discontinued model's successor as Settings does and show its notice once ([4a0eed4](https://github.com/ArcReel/ArcReel/commit/4a0eed4e36471434aba87758e16d739a497227dd)), closes [#3670](https://github.com/ArcReel/ArcReel/issues/3670)
* **object-storage:** 两个管理员同时首次保存对象存储连接时只会建出一条连接，后到的请求按更新那一条处理 ([0a677c3](https://github.com/ArcReel/ArcReel/commit/0a677c3e3ec2ea0c1d2377fb997ac2ffe8bfccf1)), closes [#3653](https://github.com/ArcReel/ArcReel/issues/3653)
* **project:** 导入诊断忽略迁移生成的备份 ([123a78e](https://github.com/ArcReel/ArcReel/commit/123a78e69cb842869fcac9f98f63b176c12a3d42)), closes [#3654](https://github.com/ArcReel/ArcReel/issues/3654)
* **providers:** align voice suggestions and stage integration checks ([9c3ba96](https://github.com/ArcReel/ArcReel/commit/9c3ba967da353d0dfef3fa1fc80f9d73cfa42bb6))
* **providers:** allow custom providers to use Gemini Omni video ([b59f933](https://github.com/ArcReel/ArcReel/commit/b59f93382892f0307d176c31dab627e7438bb1f3)), closes [#3715](https://github.com/ArcReel/ArcReel/issues/3715)
* **providers:** preserve accepted reference images without truncation ([c1346cb](https://github.com/ArcReel/ArcReel/commit/c1346cbe29a71d3464b362472d3b927f45de409b)), closes [#3712](https://github.com/ArcReel/ArcReel/issues/3712)
* **providers:** tighten stage integration of Omni limits, Vidu Q4 audio and endpoint docs ([d822a2d](https://github.com/ArcReel/ArcReel/commit/d822a2d28375ccdebdecbc981e518c84f701d402))
* **providers:** tighten stage integration of reference limits, audio and lifecycle errors ([498ba8e](https://github.com/ArcReel/ArcReel/commit/498ba8e371c2587ec5054e1b2151f05396950ae4)), closes [#3694](https://github.com/ArcReel/ArcReel/issues/3694) [#3671](https://github.com/ArcReel/ArcReel/issues/3671) [#3693](https://github.com/ArcReel/ArcReel/issues/3693) [#3670](https://github.com/ArcReel/ArcReel/issues/3670)
* **providers:** 供应商简介只写平台是什么，取自有来源的描述，去掉会过时的模型版本 ([#3609](https://github.com/ArcReel/ArcReel/issues/3609)) ([b81c969](https://github.com/ArcReel/ArcReel/commit/b81c969960981afb2968fdbf34272206a35d5f4e))
* **providers:** 升级保留别名识别的 Seedance 端点，续跑守卫与缓存按构造时的端点，端点文档与截图随拆分更新 ([dc36d4f](https://github.com/ArcReel/ArcReel/commit/dc36d4f7d0856dafbbe685654d9da2b67b653be8))
* **providers:** 可灵图片按所选清晰度生成 ([77baab9](https://github.com/ArcReel/ArcReel/commit/77baab9743dee5f6a81a0bef8147e48da0114e2f)), closes [#3721](https://github.com/ArcReel/ArcReel/issues/3721)
* **providers:** 设置页的图生图与参考图上限读同一个求值结果，ComfyUI 图片模型也展示文生图与图生图 ([de988d5](https://github.com/ArcReel/ArcReel/commit/de988d59f684035067a2e7af9520ec5e3789cada)), closes [#3690](https://github.com/ArcReel/ArcReel/issues/3690)
* **review-loop:** keep waiting when code scanning is forbidden ([68e9d85](https://github.com/ArcReel/ArcReel/commit/68e9d8564491bac0a07b431e3457dcdda51176dc)), closes [#3658](https://github.com/ArcReel/ArcReel/issues/3658)
* **skills:** pr-ai-review-loop 改用 REST，只放行 REST 的云端会话也能运行审查循环 ([2eab0c1](https://github.com/ArcReel/ArcReel/commit/2eab0c14c88c3e51c40402d15de26a44886e0c2d)), closes [#3575](https://github.com/ArcReel/ArcReel/issues/3575)
* **source:** EPUB 解析改用标准库实现，移除 AGPL 依赖 ebooklib ([#3631](https://github.com/ArcReel/ArcReel/issues/3631)) ([2b50e8c](https://github.com/ArcReel/ArcReel/commit/2b50e8c02f667379099e60116d2af5016c4ffd3c))
* **storage:** 更换或删除连接时处置待删除对象 ([b0222b4](https://github.com/ArcReel/ArcReel/commit/b0222b4c36abb063bf5119e84feb1eb7450ada54)), closes [#3709](https://github.com/ArcReel/ArcReel/issues/3709)
* **storage:** 远端图片在缓存清理、提交结算、项目删除与覆盖导入、全局库并发换图与删除、同字节并发保存的交错中不再被误删、留存或锁住连接 ([4deb0b0](https://github.com/ArcReel/ArcReel/commit/4deb0b096b9bf05470f71f11eba6f6311ada1b58)), closes [#3559](https://github.com/ArcReel/ArcReel/issues/3559)
* **storage:** 限制连接处置占锁时长并在清理旧桶文件前确认 ([9e6d22e](https://github.com/ArcReel/ArcReel/commit/9e6d22e58995afe109894a19167767366fccad25)), closes [#3709](https://github.com/ArcReel/ArcReel/issues/3709)
* **trash:** keep asset deletion working when a source file name contains a backslash ([4f74f22](https://github.com/ArcReel/ArcReel/commit/4f74f220949812390b3eb30616a9c054c66d7214)), closes [#3662](https://github.com/ArcReel/ArcReel/issues/3662)
* **trash:** preserve asset sheet status after restoration ([426f32a](https://github.com/ArcReel/ArcReel/commit/426f32aca158179b223331eb02d6da247186679d)), closes [#3662](https://github.com/ArcReel/ArcReel/issues/3662)
* **tts:** 避免 Grok 语种误判并补齐音色 ([039cfca](https://github.com/ArcReel/ArcReel/commit/039cfca3f2e63e0f20d453eed97586422e2357a8)), closes [#3701](https://github.com/ArcReel/ArcReel/issues/3701)
* **versions:** 删除历史版本期间禁用同资源写入 ([a352944](https://github.com/ArcReel/ArcReel/commit/a352944daa637c728fc954bd503aa77b0a95bf68)), closes [#3527](https://github.com/ArcReel/ArcReel/issues/3527)
* **video:** 绑定条目的视频模型按关联的模型构造实际请求，不再与声明的能力不一致 ([2abb3f5](https://github.com/ArcReel/ArcReel/commit/2abb3f5d0984000e2af2841e2845caa7d3cc97cc)), closes [#3563](https://github.com/ArcReel/ArcReel/issues/3563)


### 📚 文档

* **catalog:** 条目说明里 discontinued 的置真时机改为关停当天生效，与 ADR 和 README 一致 ([da48c1e](https://github.com/ArcReel/ArcReel/commit/da48c1ed0f562d42bd295fb838128115a03dd577))
* **glossary:** list Russian among words-per-second speech-rate languages ([8b71cc3](https://github.com/ArcReel/ArcReel/commit/8b71cc3d89a599c0cce2728c759569e7f4689238))
* **glossary:** 调用端点适用于所有供应商模型，下线时间不同的变体各自是一个条目 ([#3630](https://github.com/ArcReel/ArcReel/issues/3630)) ([b39ac42](https://github.com/ArcReel/ArcReel/commit/b39ac421952f82e2ac798100fcb40afb6cc094eb))
* **project-migrations:** v1→v2 供应商归一化迁移改为长期保留，撤销删除时限 ([0869388](https://github.com/ArcReel/ArcReel/commit/0869388ca1750969c4e94453302a84dcd4c40864)), closes [#1977](https://github.com/ArcReel/ArcReel/issues/1977)
* **triage:** 按状态重写无人值守 triage，外部 PR 的方向改由维护者在 PR 上判断 ([#3682](https://github.com/ArcReel/ArcReel/issues/3682)) ([ac90e09](https://github.com/ArcReel/ArcReel/commit/ac90e091857f58f87b6da239f07d10363d13c07c))
* **triage:** 状态标签按下一步由谁行动来定，等作者修改的外部 PR 不再进维护者队列 ([#3683](https://github.com/ArcReel/ArcReel/issues/3683)) ([2a5d603](https://github.com/ArcReel/ArcReel/commit/2a5d603f5933abef79537986306225324b499e5a))
* 明确素材存储与供应商关联的设计边界 ([#3581](https://github.com/ArcReel/ArcReel/issues/3581)) ([edbfbac](https://github.com/ArcReel/ArcReel/commit/edbfbac50aa064f94da4af381ca603bc5f17ba93))

## [0.35.0](https://github.com/ArcReel/ArcReel/compare/v0.34.0...v0.35.0) (2026-11-01)


### 🌟 版本亮点

* **项目回收站：** 在项目中删除的内容不再直接清除，会在项目回收站中保留 30 天，期间可以恢复；Agent 删除的内容同样如此。删除的整个项目会出现在项目列表页的「已删除项目」中，也保留 30 天。需要立即释放磁盘空间时，可以彻底删除。
* **文件视图：** 新增文件视图，可以按目录查看项目中的全部文件和占用空间，并把不再使用的旧媒体移入项目回收站。
* **Agent 审图：** Agent 可以查看生成的资产图和分镜图，发现问题时建议重新生成。
* **稳定性：** 大项目批量出片时，服务不再因卡顿崩溃重启。Docker 部署重启后，登录密码不再改变，已登录用户也不会掉线。

### ✨ 新功能

* **agent:** Agent 删除文件只进项目回收站，可列出与恢复删除记录，不能直写媒体与版本历史 ([7aae22b](https://github.com/ArcReel/ArcReel/commit/7aae22b9e442c33e8d105a231bbb3c67c4e82223)), closes [#3390](https://github.com/ArcReel/ArcReel/issues/3390)
* **agent:** Agent 能看资产图与分镜图，生成后由审图子智能体给出重新生成建议 ([d31ad9b](https://github.com/ArcReel/ArcReel/commit/d31ad9bde19edd6f64b46fca05d2fbec97c05d0a)), closes [#2774](https://github.com/ArcReel/ArcReel/issues/2774)
* **assets:** 删除资产、衍生与合并移入项目回收站，恢复时原名被占用则加后缀并走改名级联 ([3d31a84](https://github.com/ArcReel/ArcReel/commit/3d31a849192676dac43acc89d57d3ec7e084edde)), closes [#3385](https://github.com/ArcReel/ArcReel/issues/3385)
* **assets:** 角色衍生可以上传本地图片替换衍生资产图 ([597276c](https://github.com/ArcReel/ArcReel/commit/597276c4cc86b6603f3d65cdbfb55d23cc102aaf)), closes [#3526](https://github.com/ArcReel/ArcReel/issues/3526)
* **episodes:** 删除的集进入项目回收站，恢复为自带原文的集排在播出顺序末尾 ([df3664e](https://github.com/ArcReel/ArcReel/commit/df3664e8e116785cdef36f0fe4e3679034e37970)), closes [#3384](https://github.com/ArcReel/ArcReel/issues/3384)
* **files:** 文件视图可以把未引用文件移入项目回收站，并在回收站分区恢复、彻底删除或清空 ([fc6f422](https://github.com/ArcReel/ArcReel/commit/fc6f42267ad20f8d1383c9402323c76d34d5cbd2)), closes [#3380](https://github.com/ArcReel/ArcReel/issues/3380)
* **files:** 新增只读的项目文件视图，按引用关系标出每个文件的角色 ([89e4a0d](https://github.com/ArcReel/ArcReel/commit/89e4a0d787af4602ff277b13eef70bfcbe08ea50)), closes [#3379](https://github.com/ArcReel/ArcReel/issues/3379)
* **frontend:** 分镜与视频单元按本集当前位置显示，不再显示内部编号 ([1c531f1](https://github.com/ArcReel/ArcReel/commit/1c531f13bbbc28c6a036c540a8b0047c2acc1713)), closes [#3434](https://github.com/ArcReel/ArcReel/issues/3434)
* **generation:** 生成完成时目标已删除的结果进入项目回收站，不再写回或复活被删内容 ([0feaeca](https://github.com/ArcReel/ArcReel/commit/0feaecaaee8ae7a63d7c2754afed2f133c4d3dd6)), closes [#3391](https://github.com/ArcReel/ArcReel/issues/3391)
* **lobby:** 已删除项目列表显示每个项目的占用空间 ([95cda9b](https://github.com/ArcReel/ArcReel/commit/95cda9be9d5caa7a8df5e855cdabfdb1eeee6059)), closes [#3446](https://github.com/ArcReel/ArcReel/issues/3446)
* **model-settings:** 模型设置全空时显示自动选中的实际模型，能力选项按它查询 ([45af2f6](https://github.com/ArcReel/ArcReel/commit/45af2f65878870cf6db7f4d9125994f513721c3d)), closes [#3453](https://github.com/ArcReel/ArcReel/issues/3453)
* **projects:** 删除的项目进入「已删除项目」，保留 30 天，可以整体恢复或彻底删除 ([367c05c](https://github.com/ArcReel/ArcReel/commit/367c05c65de1b6af460561875f6524aa4173ac8d)), closes [#3389](https://github.com/ArcReel/ArcReel/issues/3389)
* **reference:** 参考模式「补齐视频」提交前确认名单、跳过项与预估费用，时长档位并入同一次确认 ([4c9433a](https://github.com/ArcReel/ArcReel/commit/4c9433a94c23e9b1bfc8d7e62643c3c45bb9ca84)), closes [#3503](https://github.com/ArcReel/ArcReel/issues/3503)
* **script:** 移除分镜与视频单元时媒体与版本历史移入项目回收站，恢复时插回原前驱之后 ([0dbda26](https://github.com/ArcReel/ArcReel/commit/0dbda26a5e4d57d2472c42003b1b474361d616d1)), closes [#3386](https://github.com/ArcReel/ArcReel/issues/3386)
* **skills:** setup skill 写入明文 key 后提醒把配置文件排除在版本控制之外 ([55e4445](https://github.com/ArcReel/ArcReel/commit/55e44458535b1fbf0cd0015ebd19c90e0903e905)), closes [#3485](https://github.com/ArcReel/ArcReel/issues/3485)
* **trash:** 删除剪辑时间线移入项目回收站，可连同成片与剪映草稿恢复 ([0345af2](https://github.com/ArcReel/ArcReel/commit/0345af29c9cdd66ae874cb6b52dec5f7b46697b8)), closes [#3382](https://github.com/ArcReel/ArcReel/issues/3382)
* **trash:** 删除源文件与规划草稿移入项目回收站，替换上传时旧文件同样可以找回 ([2507530](https://github.com/ArcReel/ArcReel/commit/2507530824a627ed5bc4e37cdd5c317da638470c)), closes [#3387](https://github.com/ArcReel/ArcReel/issues/3387)
* **trash:** 升级前的删除记录可以恢复，无法按原结构恢复时找回其中的文件、结构文件可下载 ([049f265](https://github.com/ArcReel/ArcReel/commit/049f265cc37db62016743f3f4e646d16f661af6c)), closes [#3383](https://github.com/ArcReel/ArcReel/issues/3383)
* **trash:** 历史版本、项目记忆与 Agent 配置重置的删除移入项目回收站 ([5d84982](https://github.com/ArcReel/ArcReel/commit/5d84982f823286640a1592f73d27808558d1fdec)), closes [#3381](https://github.com/ArcReel/ArcReel/issues/3381)
* **trash:** 宫格、尾帧与角色参考音频的删除进入项目回收站，恢复时回原位或换新名 ([2c152cd](https://github.com/ArcReel/ArcReel/commit/2c152cd8a0d381927f1216466c358fc8e425d3f7)), closes [#3388](https://github.com/ArcReel/ArcReel/issues/3388)


### 🐛 Bug 修复

* **a11y:** 表单控件描边对比度提到 3:1 以上，浅色与深色一致 ([fce30a4](https://github.com/ArcReel/ArcReel/commit/fce30a4bec3b2896cb084a4ecde56e2c8de30154)), closes [#3373](https://github.com/ArcReel/ArcReel/issues/3373)
* **agent:** Linux 部署中 Agent 的 Bash 不再能读写当前用户的记忆目录，与 macOS 和系统提示一致 ([c4b3c6e](https://github.com/ArcReel/ArcReel/commit/c4b3c6e1a80f95fba691a6186ce59af04d718db3)), closes [#3481](https://github.com/ArcReel/ArcReel/issues/3481)
* **agent:** Windows 上用 --reload 启动导致 Agent 拉不起 Claude Code 时说明原因与处理办法，python -m server.app 可正常启动 ([a385538](https://github.com/ArcReel/ArcReel/commit/a38553873a5e7981e83e0017cfa7fe5c1874dea9)), closes [#3525](https://github.com/ArcReel/ArcReel/issues/3525)
* **agent:** 改图工具遇到格式错误的衍生 ID 只把这一条报为不存在，同批其他编辑照常提交 ([448f71c](https://github.com/ArcReel/ArcReel/commit/448f71cb69790cfea20fb8f6d03da056285bee54)), closes [#3488](https://github.com/ArcReel/ArcReel/issues/3488)
* **agent:** 数据根换了绝对路径后启动，已有 Agent 会话照常续聊 ([247db45](https://github.com/ArcReel/ArcReel/commit/247db45563ca6c5fa66a8dfd132c8edacd299080)), closes [#3436](https://github.com/ArcReel/ArcReel/issues/3436)
* **agent:** 看图工具能审阅只有当前图的导入项目，格式错误的衍生 ID 报为不存在 ([3e6f5b2](https://github.com/ArcReel/ArcReel/commit/3e6f5b220cc9754ed89bfbdb110984df9ea2eb05)), closes [#2774](https://github.com/ArcReel/ArcReel/issues/2774)
* **agent:** 补齐远程修订兼容、错误与生成回执的相对路径，setup skill 区分已跟踪的配置文件 ([10965b8](https://github.com/ArcReel/ArcReel/commit/10965b85d7d768b8ea383b120bef8b6c7172b3ae)), closes [#3484](https://github.com/ArcReel/ArcReel/issues/3484) [#3485](https://github.com/ArcReel/ArcReel/issues/3485)
* **archive:** 单元换了选中视频后，整包导出与剪映草稿下载不再报 500 ([f3e54ef](https://github.com/ArcReel/ArcReel/commit/f3e54ef45a21e447f7f962be9e7bf232ee4ceddc)), closes [#3521](https://github.com/ArcReel/ArcReel/issues/3521)
* **ark:** 方舟 Seedream 5.0 pro/flash 的参考图按 10 张截断与计量 ([f499bb7](https://github.com/ArcReel/ArcReel/commit/f499bb7cbb680d01df05dc976348d56bdb5ea26e)), closes [#3553](https://github.com/ArcReel/ArcReel/issues/3553)
* **asset-merge:** 合并预览不再把选中手动上传的视频计为过期 ([487ca11](https://github.com/ArcReel/ArcReel/commit/487ca11106ef510e4b44de59180ec2de19c3393d)), closes [#3550](https://github.com/ArcReel/ArcReel/issues/3550)
* **assets,endpoints:** 补齐资产图迁移回滚与交叉登记，晚到取消恢复轮询且不改写新开的测试连接 ([11ab19a](https://github.com/ArcReel/ArcReel/commit/11ab19aac7606bcf1d4c58005fa9e3941e371a7c)), closes [#3498](https://github.com/ArcReel/ArcReel/issues/3498) [#3499](https://github.com/ArcReel/ArcReel/issues/3499)
* **assets:** 参考图与参考音频只属于本资产，换名恢复后不再指向不存在的文件 ([a9e285c](https://github.com/ArcReel/ArcReel/commit/a9e285ce462c67c3d78748e8d0d5bd3a5dd992e2)), closes [#3428](https://github.com/ArcReel/ArcReel/issues/3428)
* **assets:** 合并预览按实际时效计数，旧版归档导入后分镜图与宫格保持现行 ([4158196](https://github.com/ArcReel/ArcReel/commit/41581966ae15d85d9f0fa46a958d0a4ffdd09176)), closes [#3432](https://github.com/ArcReel/ArcReel/issues/3432) [#3431](https://github.com/ArcReel/ArcReel/issues/3431)
* **assets:** 商品 Cup 与 Cup_1 同时存在时，改名、删除、恢复 Cup_1 不再带走 Cup 的原图 ([914ee4f](https://github.com/ArcReel/ArcReel/commit/914ee4f11c269a7e019846cc29d84d76cadd1c79)), closes [#3431](https://github.com/ArcReel/ArcReel/issues/3431)
* **assets:** 资产只改名不再让引用它的分镜图与宫格判为过期 ([626664e](https://github.com/ArcReel/ArcReel/commit/626664e0fb06d6a4e72fcddafab797a210891f55)), closes [#3432](https://github.com/ArcReel/ArcReel/issues/3432)
* **assets:** 资产合并后，图片没变的衍生被宫格引用时，宫格与切格分镜保持现行 ([6f3fdb7](https://github.com/ArcReel/ArcReel/commit/6f3fdb79b23ff2d6a4356c04ec5ea235d8a89fb8)), closes [#3480](https://github.com/ArcReel/ArcReel/issues/3480)
* **assets:** 资产合并预览的过期分镜数与合并后的实际结果一致 ([c29a3dc](https://github.com/ArcReel/ArcReel/commit/c29a3dc28493930da13cdea198a1d752359f1ed5))
* **assets:** 资产图只能指向本资产名下的图，删除被共用的一方后另一方不再悬空 ([12c9f3c](https://github.com/ArcReel/ArcReel/commit/12c9f3ca30728d3d33a0535dac80fbc021593dc7)), closes [#3499](https://github.com/ArcReel/ArcReel/issues/3499)
* **assistant:** 切换项目、新建会话或删光会话后不再残留上一会话的错误提示 ([e0e3b0d](https://github.com/ArcReel/ArcReel/commit/e0e3b0dc0bae01dfd23f58d07b0720232e7624dc)), closes [#3441](https://github.com/ArcReel/ArcReel/issues/3441)
* **auth:** Docker 重启不再重新生成登录密码，未设置签名密钥时重启后已登录用户不再掉线 ([249b7e6](https://github.com/ArcReel/ArcReel/commit/249b7e622413a7adcced565a003cca532560b0b4)), closes [#3524](https://github.com/ArcReel/ArcReel/issues/3524)
* **auth:** 保留环境插值优先级并补齐配置不一致告警 ([13fb352](https://github.com/ArcReel/ArcReel/commit/13fb35256937fc7d9578ebdca4ab618db7d9668f))
* **backends:** 供应商返回之后的落盘写入不被取消打断，复用公共落盘助手即满足规则 ([e02bc50](https://github.com/ArcReel/ArcReel/commit/e02bc50b80120fada42b4a491fe87aedf6887a6c)), closes [#3413](https://github.com/ArcReel/ArcReel/issues/3413)
* **backend:** 参考单元编辑、剪辑时间线管理与迁移重试在 Web 端操作时不再弹外部改动通知 ([b892e62](https://github.com/ArcReel/ArcReel/commit/b892e625bc5cb12ff4fba146a9fffd0fb9c8f2e5)), closes [#3554](https://github.com/ArcReel/ArcReel/issues/3554)
* **ci:** xdist worker 崩溃即失败，不再补 worker 卡死在 99%，并记录崩溃 worker 的死法与调用栈 ([#3533](https://github.com/ArcReel/ArcReel/issues/3533)) ([74d4058](https://github.com/ArcReel/ArcReel/commit/74d405878a66f8b4fd566858d5dad6bdf01498fd))
* **custom-provider:** 只改 base 路径后在途视频续跑仍命中路径覆盖，文档写明覆盖 query 整体替换 ([c45b2aa](https://github.com/ArcReel/ArcReel/commit/c45b2aa952b3b95ab47a9549e53d96b14b8b6d15)), closes [#3443](https://github.com/ArcReel/ArcReel/issues/3443)
* **custom-provider:** 自定义供应商接方舟 Seedream 时带参考图的分镜图不再 404 ([2d60a24](https://github.com/ArcReel/ArcReel/commit/2d60a2485e49b4ccd592331cf5c424a0c57b39d9)), closes [#3522](https://github.com/ArcReel/ArcReel/issues/3522)
* **drafts:** 草稿晋升被正式脚本单元挡下时按视频单元位置说明原因 ([ae82d9e](https://github.com/ArcReel/ArcReel/commit/ae82d9e89c8118bf8faff8737ff724b6cc1710aa)), closes [#3509](https://github.com/ArcReel/ArcReel/issues/3509)
* **endpoint-test:** 供应商已成功返回后才到的取消不再删除测试连接结果 ([e546d67](https://github.com/ArcReel/ArcReel/commit/e546d674a6c66816cab13d1468d46ef106b4219d)), closes [#3442](https://github.com/ArcReel/ArcReel/issues/3442)
* **endpoints:** 测试连接晚到的取消改为展示服务端保留的结果 ([d251541](https://github.com/ArcReel/ArcReel/commit/d251541dd13ca6f5b0358249a0ea05d1d7b4d67c)), closes [#3498](https://github.com/ArcReel/ArcReel/issues/3498)
* **export:** 重新生成旁白配音后仍可导出项目与下载剪映草稿 ([7614bbe](https://github.com/ArcReel/ArcReel/commit/7614bbe9c9e3e6c242959bd3d18f0736f9b3460d)), closes [#3552](https://github.com/ArcReel/ArcReel/issues/3552)
* **file-view:** 当前版本快照不再提供删除，生成完成时目标已删除给出提示，回收站按对象名显示源文件与规划草稿 ([0c6af24](https://github.com/ArcReel/ArcReel/commit/0c6af24ca5d00f5091151d19b899179f3cb3abb4)), closes [#3424](https://github.com/ArcReel/ArcReel/issues/3424)
* **files:** 补齐多选删除并保护在用文件、工作流草稿与排队中的宫格记录 ([61f63de](https://github.com/ArcReel/ArcReel/commit/61f63de53f9dae622e7d09389a40c5efba37a922)), closes [#3378](https://github.com/ArcReel/ArcReel/issues/3378) [#3379](https://github.com/ArcReel/ArcReel/issues/3379) [#3380](https://github.com/ArcReel/ArcReel/issues/3380)
* **frontend:** 参考生视频单元的提示词编辑框里，光标与选区对准着色文字 ([#3516](https://github.com/ArcReel/ArcReel/issues/3516)) ([740cd89](https://github.com/ArcReel/ArcReel/commit/740cd892c3052000d4b2900464be8643c1927ea0))
* **frontend:** 按 React Doctor 全量诊断修正前端竞态、key、可访问性与模块边界 ([#3412](https://github.com/ArcReel/ArcReel/issues/3412)) ([4ababbe](https://github.com/ArcReel/ArcReel/commit/4ababbe120d4e4259132902a8ae097b026a0e715))
* **frontend:** 防止使用记录刷新串游标与旧会话错误残留 ([2700f4a](https://github.com/ArcReel/ArcReel/commit/2700f4a3159001b5b5090a7cb2283162d1794c9f))
* **grok:** lite 不再作为参考生视频候选，gRPC 拒绝在任务失败原因里显示为本地化文案 ([0017df8](https://github.com/ArcReel/ArcReel/commit/0017df8f3682491714bc9a48b9a03956e1ac84aa)), closes [#3495](https://github.com/ArcReel/ArcReel/issues/3495)
* **grok:** 内置 Grok 的文本、图片、视频生成恢复可用 ([ce46d4f](https://github.com/ArcReel/ArcReel/commit/ce46d4f44c4681d5a9059226f95cc27b8d210701)), closes [#3482](https://github.com/ArcReel/ArcReel/issues/3482)
* **integration:** 修复重新确认的编号复用、恢复位置提示与序号过百的分镜规划校验，同步失败时不再把新增条目通知成已删除 ([c54fc16](https://github.com/ArcReel/ArcReel/commit/c54fc1698944cf1c3d2011c08a8e86be10b7d832))
* **integration:** 内容确认在切换视频模型后仍提示越档单元 ([288b407](https://github.com/ArcReel/ArcReel/commit/288b407e9a808a38baea8b8b317e76611e53cec3))
* **integration:** 衍生图上传用例保留真实的项目刷新 ([8d208f5](https://github.com/ArcReel/ArcReel/commit/8d208f506ebe519bbf76f87741981c02aa8b8855))
* **integration:** 补齐 stage 3 端点回放与失败提示验证，Seedream 与 grok 桶归属用例改用真实对象并归入 unit 档 ([dadfa01](https://github.com/ArcReel/ArcReel/commit/dadfa01a18a3ae23942cb7d8472dffcd6cc681eb))
* **integration:** 防止取消期间丢失已生成的视频产物 ([0ba6b47](https://github.com/ArcReel/ArcReel/commit/0ba6b4785a8dd3eba27fd31ca35e1b70c0ef67a0))
* **lobby:** 导入项目完成时用户已离开大厅，不再拉回新项目，结果改以提示告知 ([57b1fbc](https://github.com/ArcReel/ArcReel/commit/57b1fbc47956a5cd3adb2777371142ff6430860a)), closes [#3408](https://github.com/ArcReel/ArcReel/issues/3408)
* **market-core:** 声明式端点定义的参考图上限写成 1.0 时不再被误拒 ([0ea7b29](https://github.com/ArcReel/ArcReel/commit/0ea7b2976dd2e575f63060c78cb9e6734463c717)), closes [#3447](https://github.com/ArcReel/ArcReel/issues/3447)
* **mcp:** 远程读取面的 revision 统一带 sha256-v1 前缀，patch_draft 回执不再带过期违约，错误消息只用项目内相对路径 ([757d948](https://github.com/ArcReel/ArcReel/commit/757d94853a0e8cf7309ecdc9261b41079a24420a)), closes [#3484](https://github.com/ArcReel/ArcReel/issues/3484)
* **migration:** stage 8 集成修正，远程迁移失败原因覆盖 Windows 与转义路径写法，补强写入来源回归 ([69e34f9](https://github.com/ArcReel/ArcReel/commit/69e34f99d84eac1932855072c239f4b6f3d85385)), closes [#3507](https://github.com/ArcReel/ArcReel/issues/3507) [#3510](https://github.com/ArcReel/ArcReel/issues/3510)
* **migration:** 远程 MCP 读到的迁移失败原因只带项目内相对路径 ([fa0e58c](https://github.com/ArcReel/ArcReel/commit/fa0e58c79b5de7a06eabc0a3fa7e62e0508c745c)), closes [#3507](https://github.com/ArcReel/ArcReel/issues/3507)
* **project-events:** Web 端保存与删除源文、草稿不再被当成外部改动而弹通知或自动跳转 ([287bfd9](https://github.com/ArcReel/ArcReel/commit/287bfd9b641a89cedbb3123a8dad9cb849d08f5c)), closes [#3510](https://github.com/ArcReel/ArcReel/issues/3510)
* **projects:** 已删除项目换名恢复后，Agent 会话可以照常续聊，旧会话的界面历史也能读到 ([f9016f6](https://github.com/ArcReel/ArcReel/commit/f9016f61d87f609be9d84e1e08ed0454176846fa)), closes [#3435](https://github.com/ArcReel/ArcReel/issues/3435)
* **prompt-authoring:** 参考单元时长不在生效档位时归为修改输入，按视频单元位置列出当前时长与可选档位 ([4b11617](https://github.com/ArcReel/ArcReel/commit/4b11617bec618a7076ae9d321b94b594363ce195)), closes [#3508](https://github.com/ArcReel/ArcReel/issues/3508)
* **prompt-authoring:** 预检失败按视频单元位置说明原因并归为修改输入，空操作提示勾选覆盖重写 ([93bb56e](https://github.com/ArcReel/ArcReel/commit/93bb56e073e06963ae2ff7b59187af850eec933c)), closes [#3497](https://github.com/ArcReel/ArcReel/issues/3497)
* **providers:** 自定义供应商模型改 ID 或删除时，同步项目与全局的模型引用 ([9ff0369](https://github.com/ArcReel/ArcReel/commit/9ff0369068e422e7dfd0e4afda402238f0e47295)), closes [#3433](https://github.com/ArcReel/ArcReel/issues/3433)
* **providers:** 补齐试跑取消保护、续跑路径还原与整数能力解析 ([ef29215](https://github.com/ArcReel/ArcReel/commit/ef29215c0c4789f1686798fb97234764eff69ab9))
* **reference-script-plan:** 参考脚本确认页可以编辑原文，与剧情演绎内容确认页一致 ([3308325](https://github.com/ArcReel/ArcReel/commit/3308325ea356d3e227c41fd1fc2307fce61507a0)), closes [#3448](https://github.com/ArcReel/ArcReel/issues/3448)
* **reference-video:** 新增视频单元先填写正文再提交，空白开始的集可以建出第一个单元 ([4c50d24](https://github.com/ArcReel/ArcReel/commit/4c50d24ae38f949d95e2b8f22cd5a7f1507dd382)), closes [#3437](https://github.com/ArcReel/ArcReel/issues/3437)
* **reference:** 确认拆分后停在集页，不再自动展开 Agent 面板与跳到角色集 ([dfae750](https://github.com/ArcReel/ArcReel/commit/dfae750b65e0a1a9e431f2cb70dcbebb5421e124)), closes [#3496](https://github.com/ArcReel/ArcReel/issues/3496)
* **reference:** 补齐视频预览保持只读，Web 操作来源补标，空操作提示随离开项目停止跟踪 ([c047167](https://github.com/ArcReel/ArcReel/commit/c047167504f206847e2defab8ea6db8f21a0fbfc)), closes [#3496](https://github.com/ArcReel/ArcReel/issues/3496) [#3497](https://github.com/ArcReel/ArcReel/issues/3497) [#3503](https://github.com/ArcReel/ArcReel/issues/3503)
* **script-review:** 内容确认遇到参考单元时长越档时，按视频单元位置说明当前时长与可选档位 ([8b418ab](https://github.com/ArcReel/ArcReel/commit/8b418ab5fd20e79509e9a72bc48a42530ad352ab)), closes [#3551](https://github.com/ArcReel/ArcReel/issues/3551)
* **script:** 分镜与视频单元编号只分配不复用，旧剪辑片段不再接到新内容上 ([b50f34c](https://github.com/ArcReel/ArcReel/commit/b50f34c1a2abf2fd4d8694c3ef5bd77253224768)), closes [#3430](https://github.com/ArcReel/ArcReel/issues/3430)
* **server:** stage 1 集成修正——卡顿日志的停滞时长从下一次心跳该到时算起，规划准入与卡顿探针补强回归验证 ([985c4bf](https://github.com/ArcReel/ArcReel/commit/985c4bf5f5989eac7899bfb46db8abe7bba82096)), closes [#3520](https://github.com/ArcReel/ArcReel/issues/3520)
* **server:** 关停时官方同步的取消被 anyio 吞掉后由任务内检查点恢复，应用关停不再挂起 ([187e1a5](https://github.com/ArcReel/ArcReel/commit/187e1a5a849ed990ee5c1121368b436f14a84c00)), closes [#3420](https://github.com/ArcReel/ArcReel/issues/3420)
* **server:** 卡顿时只写诊断日志不再让进程段错误退出，工作区规划、视频检查与费用估算不再占住事件循环 ([e0c4887](https://github.com/ArcReel/ArcReel/commit/e0c4887b8992d2d3cd108de7fe5af530665b7cd6)), closes [#3520](https://github.com/ArcReel/ArcReel/issues/3520)
* **server:** 补齐 [#3420](https://github.com/ArcReel/ArcReel/issues/3420) 检查点与回归的防挂起，声明测试直接依赖 anyio ([113d868](https://github.com/ArcReel/ArcReel/commit/113d8688de95e2115d9fe102f01092e7960f80ad))
* **text-generation:** 文本任务的意外异常改报任务失败并给出重试，供应商拒绝仍提示修改输入 ([eb8d5bd](https://github.com/ArcReel/ArcReel/commit/eb8d5bda17a8180cd8255c4cb23042c196ea59fb)), closes [#3483](https://github.com/ArcReel/ArcReel/issues/3483)
* **timeline:** 本集只剩一个分镜时也可以移除，与后端和 Spec 口径一致 ([bfd1a69](https://github.com/ArcReel/ArcReel/commit/bfd1a695c8a56ae7e16ab0bead0a8ae3900dcd10)), closes [#3438](https://github.com/ArcReel/ArcReel/issues/3438)
* **trash:** 修复生成结果、项目记忆、恢复与已删除项目的集成边界 ([829e07d](https://github.com/ArcReel/ArcReel/commit/829e07d02ffc6cfef16f24bc649f6e416652e2f1))
* **trash:** 回收站按删除时的位置与正文称呼分镜、视频单元和尾帧，用量筛选标签区分视频单元 ([3d848ed](https://github.com/ArcReel/ArcReel/commit/3d848edd11467d5d4d736e72f0c142e296afd2d1)), closes [#3478](https://github.com/ArcReel/ArcReel/issues/3478)
* **trash:** 完整显示长集名记录的删除位置与正文，剧本缺少 episode 时尾帧记录按文件名取集号 ([cb738c7](https://github.com/ArcReel/ArcReel/commit/cb738c77aad17dfaab4689c8188f6be256851651)), closes [#3478](https://github.com/ArcReel/ArcReel/issues/3478)
* **trash:** 并发恢复同一条记录只生效一次，换编号的分镜回到产物规划，恢复失败文案说明记录已保留 ([6b99301](https://github.com/ArcReel/ArcReel/commit/6b993016a936d1d04e4233c47642101224a4d2df)), closes [#3423](https://github.com/ArcReel/ArcReel/issues/3423)
* **trash:** 所属集或本体仍在回收站时宫格与衍生不再降级恢复，读写故障不再消耗删除记录 ([d172f28](https://github.com/ArcReel/ArcReel/commit/d172f28e6d878e6d3fe9395c5cf9f6aae058cd91)), closes [#3427](https://github.com/ArcReel/ArcReel/issues/3427)
* **trash:** 补齐参考文件迁移与冲突恢复边界 ([2497ed3](https://github.com/ArcReel/ArcReel/commit/2497ed391b2cad8873c8a76b78598915ef646830))
* **trash:** 补齐无文件对象的删除记录，恢复与删除的失败路径都保留可重试的状态 ([ba1e82f](https://github.com/ArcReel/ArcReel/commit/ba1e82f7f06837ad4d4f04e2ebc0c783f632b242))
* **usage:** 使用记录的宫格筛选芯片不再带「分镜」前缀 ([c8a2ae9](https://github.com/ArcReel/ArcReel/commit/c8a2ae950130fea33b48d6726608ef18d8dff9b8)), closes [#3491](https://github.com/ArcReel/ArcReel/issues/3491)
* **usage:** 切换使用记录视图后，旧视图晚到的请求不再改写总数与翻页游标 ([77b54be](https://github.com/ArcReel/ArcReel/commit/77b54be96863ded2e88796763cfbfcecae831169)), closes [#3439](https://github.com/ArcReel/ArcReel/issues/3439)
* **usage:** 按模型筛选使用记录时，运行中且模型匹配的任务照常列在进行中区 ([5ea614c](https://github.com/ArcReel/ArcReel/commit/5ea614c5a6f6650c0051eaa919131989d773040a)), closes [#3444](https://github.com/ArcReel/ArcReel/issues/3444)
* **workflow:** 生成高峰期判视频时效时，文件被删或换成符号链接仍判为缺失或受阻 ([b8f9f85](https://github.com/ArcReel/ArcReel/commit/b8f9f85f40cd84a920a6a4a927eda2b52aa4b9f9)), closes [#3322](https://github.com/ArcReel/ArcReel/issues/3322)
* **市场:** ComfyUI 条目可以安装与更新，市场指南与当前界面一致 ([0de8c34](https://github.com/ArcReel/ArcReel/commit/0de8c34f9799c274fcf0287fbd0cd2b5e99ad60a)), closes [#3440](https://github.com/ArcReel/ArcReel/issues/3440)
* **市场:** ComfyUI 端点详情页显示市场来源与更新入口 ([5b145ef](https://github.com/ArcReel/ArcReel/commit/5b145ef5617aa6d0da1e232ddc8653d0b4f12f24)), closes [#3514](https://github.com/ArcReel/ArcReel/issues/3514)
* **市场:** 更新端点时保护草稿并同步新版详情 ([83732d8](https://github.com/ArcReel/ArcReel/commit/83732d80287eae35041fe157a75b0c44adcab7ae))


### ⚡ 性能优化

* **workflow:** 生成高峰期项目详情与费用估算更快，同一产物一次请求只检查一次 ([29fc1a5](https://github.com/ArcReel/ArcReel/commit/29fc1a505748b7044bcba2c0a21f57f8cff2a7fe)), closes [#3322](https://github.com/ArcReel/ArcReel/issues/3322)


### 📚 文档

* **contributing:** 带 ready-for-agent 的 issue 不接受外部 PR，范围外条目补录 [#3419](https://github.com/ArcReel/ArcReel/issues/3419) ([#3422](https://github.com/ArcReel/ArcReel/issues/3422)) ([a655d8f](https://github.com/ArcReel/ArcReel/commit/a655d8f20dce67b3f1383be801fb120c496a4b29))
* **i18n:** 补齐 5 篇落后于中文正本的英文文档并刷新翻译锁 ([3646dc7](https://github.com/ArcReel/ArcReel/commit/3646dc75b6e853c25266e845179dfa35def322be)), closes [#3513](https://github.com/ArcReel/ArcReel/issues/3513)
* **standards:** 整理中文文案规范，统一界面文案的标点写法 ([#3417](https://github.com/ArcReel/ArcReel/issues/3417)) ([a64ec21](https://github.com/ArcReel/ArcReel/commit/a64ec21969895bc6d5b1b0449de6003d21f95f77))
* **testing:** unit 档允许只读访问仓库内已提交的文件 ([2a7fc5f](https://github.com/ArcReel/ArcReel/commit/2a7fc5f2eb5a1df2bdd10333284bb2082212dbb8)), closes [#3531](https://github.com/ArcReel/ArcReel/issues/3531)
* **trash:** 文件视图与项目回收站用户指南，恢复摘要说明换名换编号，Agent 指引补充结构删除与恢复 ([1145a62](https://github.com/ArcReel/ArcReel/commit/1145a62f5876ebdfab5418198485e72e671778ab)), closes [#3425](https://github.com/ArcReel/ArcReel/issues/3425)
* **website:** add OfoxAI to navbar sponsors ([#3519](https://github.com/ArcReel/ArcReel/issues/3519)) ([1e6f1e7](https://github.com/ArcReel/ArcReel/commit/1e6f1e76f7b969c9694496229bcfb55ad8f1286a))

## [0.34.0](https://github.com/ArcReel/ArcReel/compare/v0.33.0...v0.34.0) (2026-10-24)


### 🌟 版本亮点

* **模型目录：** 新增统一的模型目录。内置供应商、自定义供应商和 Agent 都从这里读取模型的能力和价格，并自动同步官方最新数据。所有模型集中在「供应商」页面管理，支持获取、添加、启用和停用，也可以自行修改模型信息和价格。如果原来的默认模型已经下架，升级后会自动换成当前在售的模型。
* **计费：** 生成调用和 Agent 会话的参考费用改为按模型目录中的价格计算。查不到价格的调用会标为「未定价」，不再套用其他模型的价格。使用记录新增「生成调用」和「Agent 会话」两个视图。
  * **升级提示：** 自定义供应商模型之前手动填写的价格，升级后会被清除。如果实际价格与官方价格不同，可以通过倍率调整。
* **协议与端点：** 新增 Anthropic Messages、OpenAI Responses、Gemini 视频等调用端点，以及百炼、Gemini 和 MiniMax 的语音合成。自定义供应商可以为每个模型单独修改请求地址，使用非标准路径的服务也能接入。
* **Agent 会话：** Agent 回复时也能继续发消息。消息会先排队，可以随时立即发送、修改或删除。使用第三方网关时，没有单独配置的模型档位默认使用主模型。Agent 凭证支持设置倍率。
* **浅色主题：** 设置中可以选择浅色、深色或跟随系统。
* **性能和稳定性优化：** 大项目批量出片期间，打开项目、预览视频和查看费用估算都不再卡顿。取消任务不会再损坏文件，已付费的生成结果也不会丢失。视频请求里的首帧或参考图如果无法发送，会在扣费前直接报错。资产名称不再区分大小写，旧项目中只有大小写不同的同名资产会在升级时自动合并。

### ✨ 新功能

* **agent:** Agent 供应商的未定价档位可手动选择目录里的模型，随时解除绑定回到按名字对应 ([a3516d8](https://github.com/ArcReel/ArcReel/commit/a3516d8366061ed6249d03e7730f7874d3acfc01)), closes [#3237](https://github.com/ArcReel/ArcReel/issues/3237)
* **agent:** Agent 凭证可设置倍率（订阅制网关填 0 不计费用），设置页显示每个档位的模型与是否已定价 ([abd7097](https://github.com/ArcReel/ArcReel/commit/abd70979a716f82ef67fb1d92ce657cda901986a)), closes [#3236](https://github.com/ArcReel/ArcReel/issues/3236)
* **agent:** 非官方网关的 Agent 凭证，留空的 haiku、sonnet、opus、子智能体档位自动用主模型 ([205ed62](https://github.com/ArcReel/ArcReel/commit/205ed62173e2baf8e90c45eb0ce79a538d406ffd)), closes [#3235](https://github.com/ArcReel/ArcReel/issues/3235)
* **artifacts:** 视频与音频产物登记时把文件自身的内容指纹、字节数与修改时间记进产物清单 ([8b1f0a4](https://github.com/ArcReel/ArcReel/commit/8b1f0a4e3431f0958d0d57b800c1416b267c529d)), closes [#3290](https://github.com/ArcReel/ArcReel/issues/3290)
* **assets:** 同一角色下衍生名只差大小写即视为重名 ([ccfefc1](https://github.com/ArcReel/ArcReel/commit/ccfefc1f023b4e2c4ce93397b22ec52012a8bdcc)), closes [#3193](https://github.com/ArcReel/ArcReel/issues/3193)
* **assets:** 旧版本项目升级时，只差大小写的重名资产连同引用与衍生并入保留名 ([61d32bd](https://github.com/ArcReel/ArcReel/commit/61d32bd53968dba0db5808bccaec5ff6eca836cc)), closes [#3196](https://github.com/ArcReel/ArcReel/issues/3196)
* **assets:** 资产库覆盖导入与角色合并时，只差大小写的衍生并入已有条目 ([9f34173](https://github.com/ArcReel/ArcReel/commit/9f3417344677905d70848192c07437e2e983f06a)), closes [#3194](https://github.com/ArcReel/ArcReel/issues/3194)
* **assets:** 项目内资产名只差大小写即视为重名 ([816809a](https://github.com/ArcReel/ArcReel/commit/816809a0d9a0e17aa986aa37396556790a122f1f)), closes [#3174](https://github.com/ArcReel/ArcReel/issues/3174)
* **assistant:** Agent 进程退出时排队消息转为「未发送」，可重新发送、编辑或删除 ([b6e2017](https://github.com/ArcReel/ArcReel/commit/b6e2017eec383622fcdf8489f46a58bede1595ea)), closes [#3109](https://github.com/ArcReel/ArcReel/issues/3109)
* **assistant:** 会话状态以 CLI 报告的空闲为准，轮次之间不再闪烁为完成 ([6669ebf](https://github.com/ArcReel/ArcReel/commit/6669ebfbf0f4f67dcc2ab27e2d103f55bf923d37)), closes [#3105](https://github.com/ArcReel/ArcReel/issues/3105)
* **assistant:** 会话面板保持一条常驻消息流，轮次结束不再断流 ([f12c524](https://github.com/ArcReel/ArcReel/commit/f12c5245bdc2cf4f3a66e44ecb283dab128d180f)), closes [#3104](https://github.com/ArcReel/ArcReel/issues/3104)
* **assistant:** 回复进行中也能发送消息，发出的消息在输入框上方排队 ([506e561](https://github.com/ArcReel/ArcReel/commit/506e561c300e530c991a6c09e9aa911b12175275)), closes [#3106](https://github.com/ArcReel/ArcReel/issues/3106)
* **assistant:** 排队消息可以立即发送，Agent 打断当前轮先处理它 ([56ab5fc](https://github.com/ArcReel/ArcReel/commit/56ab5fc139af3cd795fae76f1502634bfcfc9e53)), closes [#3108](https://github.com/ArcReel/ArcReel/issues/3108)
* **assistant:** 排队消息可以编辑或删除 ([7d63295](https://github.com/ArcReel/ArcReel/commit/7d632952d856c88e65870af6e7792437bfbb7aee)), closes [#3107](https://github.com/ArcReel/ArcReel/issues/3107)
* **audit:** audit_conventions 新增 PRIVATE-IMPORT 检查，跨模块使用的私有符号改为公开名 ([8ac3c8f](https://github.com/ArcReel/ArcReel/commit/8ac3c8f856a3fcaa10f570ca7c0b911c42e008db)), closes [#3305](https://github.com/ArcReel/ArcReel/issues/3305)
* **billing:** Agent 会话按请求从 token 与模型目录自算参考费用，每轮每个模型一条记录，Claude 等 Agent 常用模型补齐目录价格 ([f8c3641](https://github.com/ArcReel/ArcReel/commit/f8c36414cf6522bf2f44b5b97843cb3fded34486)), closes [#3234](https://github.com/ArcReel/ArcReel/issues/3234)
* **billing:** 内置供应商的图片费用改按模型目录的价目表结算，单价按实际发给供应商的分辨率与质量档落档 ([19ae087](https://github.com/ArcReel/ArcReel/commit/19ae087f309535dde939ff3c4426e3f6f1d1d3e9)), closes [#3216](https://github.com/ArcReel/ArcReel/issues/3216)
* **billing:** 内置供应商的视频费用改按模型目录的价目表结算，方舟按官方公式预估视频 token，Vidu 参考生视频单独计价 ([978aacd](https://github.com/ArcReel/ArcReel/commit/978aacd8849ba30f876c8179fa4c6aa13059e6c5)), closes [#3217](https://github.com/ArcReel/ArcReel/issues/3217)
* **billing:** 批量预估合计已定价的部分并列出未定价项数，Agent 视频报价如实返回未定价 ([9e6565a](https://github.com/ArcReel/ArcReel/commit/9e6565a8484397667663fcb1a551a3f20a38af5c)), closes [#3219](https://github.com/ArcReel/ArcReel/issues/3219)
* **billing:** 文本与配音费用改按模型目录的价目表结算，缓存读写分开计价，中文配音汉字计 2，可为供应商设置倍率 ([bb685f0](https://github.com/ArcReel/ArcReel/commit/bb685f0a7f0721808e3a033e0c4c52cf4ad51739)), closes [#3215](https://github.com/ArcReel/ArcReel/issues/3215)
* **billing:** 自定义供应商模型按模型目录条目计价，升级时丢弃旧价格，可为模型设置倍率 ([9ae0eb8](https://github.com/ArcReel/ArcReel/commit/9ae0eb8ed5c4e7cb2927be0694078b89815fad52)), closes [#3222](https://github.com/ArcReel/ArcReel/issues/3222)
* **capabilities:** 图片任务类型桶只列条目与调用通道都支持的组合，调用通道认不出的视频模型统一回落为文生视频与首帧 ([f062552](https://github.com/ArcReel/ArcReel/commit/f06255245a7a6502b9d86c43de7ce3bb81abd1cf)), closes [#3220](https://github.com/ArcReel/ArcReel/issues/3220)
* **capabilities:** 自定义供应商模型可覆盖模型事实与通道事实，对应不上条目的视频模型按名字预设回落时长 ([c298423](https://github.com/ArcReel/ArcReel/commit/c2984234e8ac59de80f5e303cbc503cf2c8b6f45)), closes [#3221](https://github.com/ArcReel/ArcReel/issues/3221)
* **catalog:** Seedance 2.0 可选 4K、Seedance 2.5 可选 1080p ([661a0e4](https://github.com/ArcReel/ArcReel/commit/661a0e4644e18f7da2546c349ae4cc6e98b2ef06)), closes [#3262](https://github.com/ArcReel/ArcReel/issues/3262)
* **catalog:** 只有模型名时可按名字对应到模型条目，大小写、命名空间前缀与点号写法不同也能对上 ([65e2e89](https://github.com/ArcReel/ArcReel/commit/65e2e893bfab0b54ed5c21f99b7260abf0ff59bd)), closes [#3213](https://github.com/ArcReel/ArcReel/issues/3213)
* **catalog:** 新增模型目录搜索接口与可复用的目录选择面板 ([5d9a30b](https://github.com/ArcReel/ArcReel/commit/5d9a30b0a0d3507362a5e406aba8928f5505e7fb)), closes [#3223](https://github.com/ArcReel/ArcReel/issues/3223)
* **catalog:** 新增目录数据格式与校验器子包 arcreel-catalog-core ([f10f451](https://github.com/ArcReel/ArcReel/commit/f10f4510cdfd2d873ab12e39e6ed71c26633143e)), closes [#3210](https://github.com/ArcReel/ArcReel/issues/3210)
* **catalog:** 模型清单与能力改读随版打包的出厂快照，模型显示名不再随界面语言翻译 ([762f7e3](https://github.com/ArcReel/ArcReel/commit/762f7e3d14531f2c802cba37bbe117d6df29d48c)), closes [#3211](https://github.com/ArcReel/ArcReel/issues/3211)
* **catalog:** 模型目录自动从目录数据仓库同步更新的价格、能力与新模型 ([5297412](https://github.com/ArcReel/ArcReel/commit/5297412c6235f21062f97dcc683042d46e7a9d64)), closes [#3233](https://github.com/ArcReel/ArcReel/issues/3233)
* **custom-provider:** Gemini 系调用端点（文本、图片、语音、视频）可修改请求地址 ([a03701c](https://github.com/ArcReel/ArcReel/commit/a03701cdf19b8fdd0ce117cf0ea7195c071fa347)), closes [#3207](https://github.com/ArcReel/ArcReel/issues/3207)
* **custom-provider:** OpenAI 家族与 anthropic-messages 端点的模型可修改请求地址 ([65d3088](https://github.com/ArcReel/ArcReel/commit/65d3088c29e55a6d7c217c13d680df41bf88f268)), closes [#3206](https://github.com/ArcReel/ArcReel/issues/3206)
* **custom-provider:** 新增 minimax-tts 语音端点，内置 MiniMax 供应商开放语音合成 ([a8cc020](https://github.com/ArcReel/ArcReel/commit/a8cc020adf3bf4a197a365396de29f55a78c0dfb)), closes [#3202](https://github.com/ArcReel/ArcReel/issues/3202)
* **custom-provider:** 方舟、Vidu、可灵、百炼、MiniMax 端点的模型可修改请求地址 ([093be68](https://github.com/ArcReel/ArcReel/commit/093be68fc5600c1615329b5ea701de180ae23b28)), closes [#3208](https://github.com/ArcReel/ArcReel/issues/3208)
* **custom-provider:** 自定义供应商可挂接 dashscope-tts 与 gemini-video，获取模型时 qwen-tts 与 Veo 按新规则推断 ([31b2573](https://github.com/ArcReel/ArcReel/commit/31b257303455b4826cf61833830348a48ea156a0)), closes [#3199](https://github.com/ArcReel/ArcReel/issues/3199)
* **custom-provider:** 自定义供应商图片模型可挂接 openai-chat-image，经 Chat Completions 出图 ([c19b21e](https://github.com/ArcReel/ArcReel/commit/c19b21e192b98c44783d51c8d8721ba0d3c6f233)), closes [#3201](https://github.com/ArcReel/ArcReel/issues/3201)
* **custom-provider:** 自定义供应商模型可修改请求地址，先对声明式调用端点生效 ([cb757eb](https://github.com/ArcReel/ArcReel/commit/cb757ebe7822e6ea6b2c85d43ec27434b26c2166)), closes [#3205](https://github.com/ArcReel/ArcReel/issues/3205)
* **custom-provider:** 自定义供应商的文本模型可挂接 anthropic-messages，经 Anthropic 协议入口调用 ([5805b5f](https://github.com/ArcReel/ArcReel/commit/5805b5ff3ef0d2587b99673e7f84e97ebdfe867a)), closes [#3198](https://github.com/ArcReel/ArcReel/issues/3198)
* **endpoints:** 随版提供 openrouter-video 与 xai-video 两份声明式调用端点 ([1a72f0b](https://github.com/ArcReel/ArcReel/commit/1a72f0bd3b75090cfa44961320b4b8af685deea1)), closes [#3204](https://github.com/ArcReel/ArcReel/issues/3204)
* **frontend:** 浅色主题，设置里可选浅色、深色或跟随系统 ([#3374](https://github.com/ArcReel/ArcReel/issues/3374)) ([0fe3be2](https://github.com/ArcReel/ArcReel/commit/0fe3be2e08589fcb5c17abadfd8c463a20efdbf3))
* **images:** 内置 openrouter-images 端点（接手 [#2615](https://github.com/ArcReel/ArcReel/issues/2615)） ([#3361](https://github.com/ArcReel/ArcReel/issues/3361)) ([c14f4c4](https://github.com/ArcReel/ArcReel/commit/c14f4c479e0f6b05641a4dc65e2026518929b99a))
* **migration:** 升级到 schema 18 时为存量视频与旁白配音补录内容指纹，无需重新生成 ([b1628c7](https://github.com/ArcReel/ArcReel/commit/b1628c775585b134c71ff80a7b1aa35747a87f12)), closes [#3291](https://github.com/ArcReel/ArcReel/issues/3291)
* **migration:** 旧形态自动规整、单件损坏不再阻断整个项目，升级报告在项目页与导入前告知用户 ([4a1de6c](https://github.com/ArcReel/ArcReel/commit/4a1de6c7e666da2f8c3495408eeef89e2068e262)), closes [#3143](https://github.com/ArcReel/ArcReel/issues/3143)
* **providers:** 中转站改名的模型可「关联其他模型」，目录里没有的模型可手动填写模型信息 ([9309fbf](https://github.com/ArcReel/ArcReel/commit/9309fbf8230e2b9e29cadc698779be3b7bc78a3f)), closes [#3227](https://github.com/ArcReel/ArcReel/issues/3227)
* **providers:** 内置供应商的模型可逐个启用、停用，详情页改为分组模型列表并可设置倍率 ([adf5a76](https://github.com/ArcReel/ArcReel/commit/adf5a7600e20c35dcbb6937b7aafccb99661d718)), closes [#3224](https://github.com/ArcReel/ArcReel/issues/3224)
* **providers:** 新增 gemini-tts 调用端点，内置 Gemini（AI Studio、Vertex）开放 TTS ([1ccfca9](https://github.com/ArcReel/ArcReel/commit/1ccfca91b905e95945591a2704ac309f9858cb89)), closes [#3203](https://github.com/ArcReel/ArcReel/issues/3203)
* **providers:** 新增 openai-responses 文本调用端点，内置 OpenAI 文本改走 Responses ([bcdee40](https://github.com/ArcReel/ArcReel/commit/bcdee40ec38f95747183e08f64f1d5a2e6129c34)), closes [#3200](https://github.com/ArcReel/ArcReel/issues/3200)
* **providers:** 模型 Sheet 的「模型信息」可以修改，改过的模型不再随官方更新，可随时恢复官方数据 ([1146408](https://github.com/ArcReel/ArcReel/commit/1146408a272dfb9160fecc22677ad9536b3fb9f9)), closes [#3226](https://github.com/ArcReel/ArcReel/issues/3226)
* **providers:** 模型信息里可以按计费项编辑价格，不填价格时调用费用记为未定价 ([a245dc4](https://github.com/ArcReel/ArcReel/commit/a245dc40b3e5ede7526d55e29a35741ef17ab795)), closes [#3228](https://github.com/ArcReel/ArcReel/issues/3228)
* **providers:** 点开模型行打开模型设置 Sheet，用户负责的模型可改模型 ID、倍率与这个供应商支持的参数 ([baa89c9](https://github.com/ArcReel/ArcReel/commit/baa89c910b0b8874da69cedbd53c22ab964fd228)), closes [#3225](https://github.com/ArcReel/ArcReel/issues/3225)
* **providers:** 自定义与 7 家内置供应商可获取模型并选对应模型，所有供应商可从「添加模型」按 ID 或模型目录添加 ([d18969d](https://github.com/ArcReel/ArcReel/commit/d18969d9c5ef601baaeafa5e56accbeaddd00cbc)), closes [#3229](https://github.com/ArcReel/ArcReel/issues/3229)
* **server:** 事件循环卡住超过 2 秒时把调用栈转储到 stderr ([e9afa7d](https://github.com/ArcReel/ArcReel/commit/e9afa7d8520529b160f25c8cf7051e9d45b44f38)), closes [#3153](https://github.com/ArcReel/ArcReel/issues/3153)
* **timeline:** 旁白/解说片段详情面板不再提供台词编辑，存量台词可一键清除 ([4551eb5](https://github.com/ArcReel/ArcReel/commit/4551eb51f4909ceb26ac6d2e71acc89111782bb0)), closes [#3173](https://github.com/ArcReel/ArcReel/issues/3173)
* **usage:** 使用记录分为「生成调用」与「Agent 会话」两个视图，Agent 记录按会话聚合展示 ([8a3f272](https://github.com/ArcReel/ArcReel/commit/8a3f272c6c703e3082ea9cd7920b42982b29041b)), closes [#3238](https://github.com/ArcReel/ArcReel/issues/3238)
* **usage:** 使用记录区分「未定价」与 0 元，详情列出输入、缓存命中、缓存写入、输出四项 token，汇总另计未定价调用数 ([6808ec7](https://github.com/ArcReel/ArcReel/commit/6808ec706dc236ee909005db4365aa5cdb85a7d4)), closes [#3218](https://github.com/ArcReel/ArcReel/issues/3218)
* **usage:** 供应商调用记录的费用可为空，新增未定价原因与缓存读写列 ([a32c9f3](https://github.com/ArcReel/ArcReel/commit/a32c9f316dffe1a532bcc39e776996abbb8882b7)), closes [#3214](https://github.com/ArcReel/ArcReel/issues/3214)


### 🐛 Bug 修复

* **agent-tools:** Agent 调用媒体工具时不再冻结整个服务 ([789df76](https://github.com/ArcReel/ArcReel/commit/789df76b6f48021680cd0bdcfaf79c193fc9845a)), closes [#3157](https://github.com/ArcReel/ArcReel/issues/3157)
* **artifacts:** 生成缺口只拦生成，依据照常投影，v17→v18 补录此前跳过的存量产物 ([ce058c7](https://github.com/ArcReel/ArcReel/commit/ce058c74ae3bf668cacbf6dff7ca6d3f0f7a6d68)), closes [#3142](https://github.com/ArcReel/ArcReel/issues/3142)
* **assets:** stage 2 集成修正——只差大小写的重名在旧条目更新、锁内登记与旧项目升级中各处收口 ([e867f17](https://github.com/ArcReel/ArcReel/commit/e867f177eb5718b7458c506847e488b628f1954f)), closes [#3174](https://github.com/ArcReel/ArcReel/issues/3174) [#3193](https://github.com/ArcReel/ArcReel/issues/3193) [#3196](https://github.com/ArcReel/ArcReel/issues/3196)
* **assistant:** Agent 轮次失败的摘要优先显示最后一条 assistant 文本 ([ae02fe3](https://github.com/ArcReel/ArcReel/commit/ae02fe39f3cb54e13005d9297b9d06fc96798546)), closes [#3119](https://github.com/ArcReel/ArcReel/issues/3119)
* **assistant:** Agent 进程退出后、会话被清理前，直接发送新消息也能重建会话连接 ([de71105](https://github.com/ArcReel/ArcReel/commit/de711055afc32894b7d87a2827b9ef3a9a5e6d09)), closes [#3121](https://github.com/ArcReel/ArcReel/issues/3121)
* **assistant:** Spec [#3101](https://github.com/ArcReel/ArcReel/issues/3101) 复盘后续——actor 命令收口、托盘删除确认与置顶、偶发用例与 Agent 文档 ([#3139](https://github.com/ArcReel/ArcReel/issues/3139)) ([ebfde50](https://github.com/ArcReel/ArcReel/commit/ebfde509a0ab1c539b4463594994eeeb335aa643))
* **assistant:** 修复常驻消息流与会话状态切换的竞态 ([bf7bcd9](https://github.com/ArcReel/ArcReel/commit/bf7bcd90358ac1d0023b5769a210db074d3abba9)), closes [#3103](https://github.com/ArcReel/ArcReel/issues/3103) [#3104](https://github.com/ArcReel/ArcReel/issues/3104) [#3105](https://github.com/ArcReel/ArcReel/issues/3105)
* **assistant:** 修复排队消息的幂等、改写并发与状态同步 ([036e7cd](https://github.com/ArcReel/ArcReel/commit/036e7cd4eaf60eec68978cd4b5433e89ce28d67b)), closes [#3106](https://github.com/ArcReel/ArcReel/issues/3106)
* **assistant:** 排队消息操作保留共享草稿、与重建连接串行并隔离迟到反馈 ([08ab3b3](https://github.com/ArcReel/ArcReel/commit/08ab3b32328bd24de9d5793296df32ed8dd6cb9f))
* **billing:** stage 2 集成修正——旧计价算不出时记未定价，自定义模型按覆盖的音轨形态判开关，ComfyUI 供应商新建时写入倍率 ([c72c00e](https://github.com/ArcReel/ArcReel/commit/c72c00e613646f6b0b44f77573737d8b19a58181)), closes [#3215](https://github.com/ArcReel/ArcReel/issues/3215) [#3216](https://github.com/ArcReel/ArcReel/issues/3216) [#3217](https://github.com/ArcReel/ArcReel/issues/3217) [#3218](https://github.com/ArcReel/ArcReel/issues/3218) [#3219](https://github.com/ArcReel/ArcReel/issues/3219) [#3221](https://github.com/ArcReel/ArcReel/issues/3221) [#3222](https://github.com/ArcReel/ArcReel/issues/3222)
* **catalog:** stage 1 集成修正——改名模型的设置随升级迁移，已下架或缺默认模型报可重选错误，价目表分辨率不再错写大小写 ([b8f77d9](https://github.com/ArcReel/ArcReel/commit/b8f77d9b91959d041b6466446a9ccedbd0ef9c2f)), closes [#3211](https://github.com/ArcReel/ArcReel/issues/3211) [#3212](https://github.com/ArcReel/ArcReel/issues/3212) [#3223](https://github.com/ArcReel/ArcReel/issues/3223)
* **catalog:** 出厂快照按官方价修正已确认缺陷，已下架模型移出内置清单，改名模型随升级改写 ([3d16866](https://github.com/ArcReel/ArcReel/commit/3d168667962073071031c11c619a1df16e423031)), closes [#3212](https://github.com/ArcReel/ArcReel/issues/3212)
* **catalog:** 官方同步的意外失败也写进诊断信息，发版工作流的快照体积上限与实例同步一致 ([a6f14a8](https://github.com/ArcReel/ArcReel/commit/a6f14a813565066368e0533f63fbcd6d0cee1ea7))
* **catalog:** 方舟与 xAI 的文本默认模型改为在役的 doubao-seed-2-1-lite-260915 与 grok-4.3，设置和项目里存着的旧型号升级后自动改写为后继模型 ([bc55541](https://github.com/ArcReel/ArcReel/commit/bc5554197e8780e1cb72c47886eb6b1a1a92a129)), closes [#3297](https://github.com/ArcReel/ArcReel/issues/3297)
* **custom-provider:** anthropic-messages 的请求地址按实际请求显示，不重复 /v1/messages ([2edf55e](https://github.com/ArcReel/ArcReel/commit/2edf55edd91e8587c13390a34da5b1e7935c88aa)), closes [#3253](https://github.com/ArcReel/ArcReel/issues/3253)
* **custom-provider:** stage 1 集成修正——Chat 出图落盘不可中断且取件只在下载层重试，声明式视频端点基址修正，Responses 遇 failed 报错 ([62e2912](https://github.com/ArcReel/ArcReel/commit/62e291239c224dfd9c21556a5510bc251b4866e9))
* **custom-provider:** stage 3 集成修正——归一化端点上与默认同文本的请求地址保留为修改，覆盖路径拒绝 #、按未解码路径匹配，用例显式断言 ([050d82d](https://github.com/ArcReel/ArcReel/commit/050d82db4b6275095a23e6a55c1726b826e3ba09))
* **dashscope:** 认不得的型号关音频不报错，只拒绝恒有声型号的静音请求 ([39fe208](https://github.com/ArcReel/ArcReel/commit/39fe20833d2ec3381c07ba08762297ec42b7bbd4))
* **db:** 删除的自定义供应商 ID 不再被新供应商复用 ([936420b](https://github.com/ArcReel/ArcReel/commit/936420b7c7a7d7ab6d286f2c01decb0c4087555e)), closes [#3099](https://github.com/ArcReel/ArcReel/issues/3099)
* **drafts:** AI 修复遇到已下架的模型时提示重新选择模型，不再报修复失败 ([c0c67e6](https://github.com/ArcReel/ArcReel/commit/c0c67e64263d121848850d6014aadd93a14c156b)), closes [#3260](https://github.com/ArcReel/ArcReel/issues/3260)
* **errors:** 模型不在目录时，Agent 工具、草稿晋升、上传概览、图生图检查都给出「重新选择模型」指引 ([c6040ab](https://github.com/ArcReel/ArcReel/commit/c6040abfa07396e8c672f2baca03494ba4dcbba0)), closes [#3300](https://github.com/ArcReel/ArcReel/issues/3300)
* **frontend:** 参考生视频规划预览的档位未知提示不再显示问题码 ([7194fbf](https://github.com/ArcReel/ArcReel/commit/7194fbf21c377504f2466b25fbb6cb118e13ab22)), closes [#3097](https://github.com/ArcReel/ArcReel/issues/3097)
* **frontend:** 资产图批量提交经入队 action 层，补忙碌标记与去重提示 ([093b33a](https://github.com/ArcReel/ArcReel/commit/093b33ae829d66585ca2bc46efd4fc8963099ba8)), closes [#3357](https://github.com/ArcReel/ArcReel/issues/3357)
* **gemini:** Veo 关音频时 Vertex 用户添加的型号按无声计费，AI Studio 在提交前报错不再静默出有声成片 ([4f53cf0](https://github.com/ArcReel/ArcReel/commit/4f53cf0b4c4418c9f25d9344b248b1e50e5d819f)), closes [#3324](https://github.com/ArcReel/ArcReel/issues/3324)
* **gemini:** 结构化输出不再下发 additionalProperties，直连 Gemini API 的剧本流水线恢复可用 ([74cf528](https://github.com/ArcReel/ArcReel/commit/74cf528a452750d2db097b0e0c890a12fdb1e605)), closes [#2929](https://github.com/ArcReel/ArcReel/issues/2929)
* **generation:** stage 2 集成修正——线程里写正式文件与临时产物统一走 run_sync_transaction，视频执行器复用供应商核对 ([2579069](https://github.com/ArcReel/ArcReel/commit/2579069733db12a64cf70dc1c934051c48de59ef))
* **generation:** stage 3 集成修正——取消不再丢掉已到手的付费结果，宫格冻结参考图的取消窗口不再遗留快照 ([5adccf9](https://github.com/ArcReel/ArcReel/commit/5adccf9abdc4fc187ed77b85d79612ae8f83af3d))
* **generation:** 排队期间改了图片或音频供应商，任务不再越过新供应商的并发上限 ([0ffd721](https://github.com/ArcReel/ArcReel/commit/0ffd721d4a8e2aa2626e6d72f3974045ab26de02)), closes [#3150](https://github.com/ArcReel/ArcReel/issues/3150)
* **generation:** 生成执行期间不再在事件循环上读写版本记录、判定参考图可用性与绑定摘要 ([59d0b2f](https://github.com/ArcReel/ArcReel/commit/59d0b2f875ec775df09a641f3f3e13b4aad3906c)), closes [#3155](https://github.com/ArcReel/ArcReel/issues/3155)
* **generation:** 用户放宽或收窄的视频能力在执行期生效，后端发不出的输入改为报错 ([eff0796](https://github.com/ArcReel/ArcReel/commit/eff07964f4ac9663582e3fdb8c8221232eeeda29)), closes [#3302](https://github.com/ArcReel/ArcReel/issues/3302)
* **generation:** 视频池满时认领周期不再随排队任务数变慢 ([326893c](https://github.com/ArcReel/ArcReel/commit/326893c9533e13665ab4fb3549d6340bce0d9629)), closes [#3149](https://github.com/ArcReel/ArcReel/issues/3149)
* **grid:** 宫格保底档不在模型目录档位内时不下发分辨率，执行与估价同源 ([04d2b07](https://github.com/ArcReel/ArcReel/commit/04d2b0776e3ec9ac15bfb37dc4dfdf20f0ccf5dd))
* **kling:** 选 1080p 时按 pro 档请求，出片 1080p 且有声、首尾帧可用 ([422e080](https://github.com/ArcReel/ArcReel/commit/422e080ef2d18d7f3db929cd4c60b29d2e454d49)), closes [#3298](https://github.com/ArcReel/ArcReel/issues/3298)
* **migration:** stage 集成修正——旧形态规整可续跑且报告完整，读不出的单件进报告，升级报告确认绑定展示的那一份 ([2837fb0](https://github.com/ArcReel/ArcReel/commit/2837fb0022673f01df2d43c0958cc20caac4e7fd)), closes [#3141](https://github.com/ArcReel/ArcReel/issues/3141) [#3142](https://github.com/ArcReel/ArcReel/issues/3142) [#3143](https://github.com/ArcReel/ArcReel/issues/3143)
* **narration:** 新建配音项目预填的默认音色按所选语音模型选取，不再沿用只属于 DashScope 的 Cherry ([#3283](https://github.com/ArcReel/ArcReel/issues/3283)) ([1b5cf7b](https://github.com/ArcReel/ArcReel/commit/1b5cf7b174b67b3aaf4d84cc09b2a060dc632452))
* **presentation:** 预览手动上传视频时跳过剧本尚未生成的集数 ([9470ec4](https://github.com/ArcReel/ArcReel/commit/9470ec419a49324cd553a28beb5bc7abdb643ea2)), closes [#3123](https://github.com/ArcReel/ArcReel/issues/3123)
* **project-events:** 草稿目录旁出现同名普通文件不再让项目快照报错，episode_007 的草稿变化可被检测 ([1dd4581](https://github.com/ArcReel/ArcReel/commit/1dd45816fd54f88f47168b29f870fb80cd9eaeb1)), closes [#3180](https://github.com/ArcReel/ArcReel/issues/3180)
* **prompts:** 角色设计图的一致性要求不再假定人形，动物等非人形角色也能保持毛色与花纹一致 ([#3341](https://github.com/ArcReel/ArcReel/issues/3341)) ([236789e](https://github.com/ArcReel/ArcReel/commit/236789e32def20f389b2d98a8d8b0d6873ae7f47))
* **providers:** stage 2 集成修正——语音落盘不可中断、Gemini 视频续跑回放提交域名、Gemini 语音拒绝非 PCM 格式，补齐语音能力文档 ([5611b53](https://github.com/ArcReel/ArcReel/commit/5611b53dfaa302562206afb72c0b2c7855018e93))
* **providers:** stage 4 集成修正——从模型目录添加时启用已收录的模型，已下架的文本模型提示重新选择 ([cf05189](https://github.com/ArcReel/ArcReel/commit/cf051893d9d17ad74ed9600caaea4fc97b3e853d)), closes [#3188](https://github.com/ArcReel/ArcReel/issues/3188)
* **providers:** 模型 ID 含 . / .. 段时拒绝添加与改名，获取模型不再列出这类 ID ([7095518](https://github.com/ArcReel/ArcReel/commit/7095518b76372e96b909b2020bfde2bd798d2602)), closes [#3299](https://github.com/ArcReel/ArcReel/issues/3299)
* **providers:** 获取模型时，名字能对应到目录的内置模型不再误标为未定价 ([985fe9c](https://github.com/ArcReel/ArcReel/commit/985fe9c780b8c2aca64620b58134bb336071d79a)), closes [#3259](https://github.com/ArcReel/ArcReel/issues/3259)
* **script:** 旁白/解说片段的提示词编写不再产出台词 ([3fa10af](https://github.com/ArcReel/ArcReel/commit/3fa10af00904814bb02b9d3ca789fee7f2ac2cda)), closes [#3141](https://github.com/ArcReel/ArcReel/issues/3141)
* **server:** 生成高峰期客户端放弃请求时，费用估算与项目详情出错不再在日志里留下未处理异常 ([2b887a1](https://github.com/ArcReel/ArcReel/commit/2b887a16cdeb09ff2dd0b53e3970dc9218cf76a6)), closes [#3320](https://github.com/ArcReel/ArcReel/issues/3320)
* **settings:** 手动填写模型时媒体类型只列供应商支持的类型 ([9f0a77e](https://github.com/ArcReel/ArcReel/commit/9f0a77e40ab8031554bc9cb81f5b6391115cff26)), closes [#3301](https://github.com/ArcReel/ArcReel/issues/3301)
* **storage:** stage 2 集成修正——视频交付收尾被取消时照常写完剧本并交回结果，不再把付费视频补偿掉 ([4bbc098](https://github.com/ArcReel/ArcReel/commit/4bbc0986ba66ad0347881975f8aeeeb39501caa3)), closes [#3192](https://github.com/ArcReel/ArcReel/issues/3192)
* **storage:** 上传、源文、草稿、分集重新规划与宫格上传的写盘在请求取消时等写完再结束，宫格上传不再遗留暂存文件 ([16e249e](https://github.com/ArcReel/ArcReel/commit/16e249e6ed314d04221614da1c952bdc88ccc182)), closes [#3178](https://github.com/ArcReel/ArcReel/issues/3178)
* **storage:** 请求或任务被取消时，线程里的写盘与剧本迁移回写等写完再结束，项目导出、分镜图上传与改图不再遗留临时产物 ([0764853](https://github.com/ArcReel/ArcReel/commit/07648533e49221d753f4cfcc34ea7f9a285664d5)), closes [#3192](https://github.com/ArcReel/ArcReel/issues/3192)
* **storage:** 项目文件、剧本与版本记录替换前先落盘，断电不再写出空文件或半截文件 ([85d84d8](https://github.com/ArcReel/ArcReel/commit/85d84d846cc24f380e82fc5abfcb2503b22b880d))
* **test:** CI 的 unit job 也检查阻塞护栏的豁免是否过期 ([70b4a4a](https://github.com/ArcReel/ArcReel/commit/70b4a4ad4c23e6b54a432e449caf7944760a5de6)), closes [#3177](https://github.com/ArcReel/ArcReel/issues/3177)
* **test:** 阻塞护栏不再把 coverage 等待自身数据锁记成被测协程的违规，集成测试不再随机失败 ([37af30f](https://github.com/ArcReel/ArcReel/commit/37af30faed27f0987263bba877a99a2bd1ca5c8f)), closes [#3186](https://github.com/ArcReel/ArcReel/issues/3186)
* **text:** 结构化输出请求不再把模型类的实现说明发给文本模型 ([7959e10](https://github.com/ArcReel/ArcReel/commit/7959e107901935ecf30b322d87705913f1f8367c)), closes [#3175](https://github.com/ArcReel/ArcReel/issues/3175)
* **text:** 结构化输出降级通道与 Grok 也不再把模型类的实现说明发给文本模型 ([321769d](https://github.com/ArcReel/ArcReel/commit/321769d0f5a8aae5b6cd73a9123a4345785b8213)), closes [#3175](https://github.com/ArcReel/ArcReel/issues/3175)
* **timeline:** stage 3 集成修正——旁白分镜切到文本提示词时不再误报台词已清除 ([6753d48](https://github.com/ArcReel/ArcReel/commit/6753d4840c0d350fb387be1e0cd8a9e7b319a697)), closes [#3173](https://github.com/ArcReel/ArcReel/issues/3173)
* **timeline:** 提示词切到文本形态的请求返回前锁定编辑，不再静默覆盖期间的修改 ([f6f2caa](https://github.com/ArcReel/ArcReel/commit/f6f2caa656dd4d6d5cd1ae8bd8b61338cb24f183)), closes [#3242](https://github.com/ArcReel/ArcReel/issues/3242)
* **translate-docs:** stage 2 集成修正——单页 record 同时移除源已删除的锁条目 ([532c2dc](https://github.com/ArcReel/ArcReel/commit/532c2dc662e7949a81874259999c15d3aeefe3e2))
* **usage:** PostgreSQL 下启动收口长期悬停的 pending 调用行不再整批回滚 ([b0ad2cc](https://github.com/ArcReel/ArcReel/commit/b0ad2ccb322cc2684aa33eed9790b2734e4c2820)), closes [#2958](https://github.com/ArcReel/ArcReel/issues/2958)
* **usage:** stage 1 集成修正——duration_ms 降级置空 int32 两端越界值，Gemini 请求体与迁移用例收紧 ([f4b5bf3](https://github.com/ArcReel/ArcReel/commit/f4b5bf330e51ba547104cb4dc4d0529d037ce81c))
* **usage:** stage 3 集成修正——Agent 会话按连接时的倍率与绑定计价，存量 Agent 记录的供应商显示为 Anthropic ([75999ad](https://github.com/ArcReel/ArcReel/commit/75999ad43c8356db4c9fecf9300badfda2340b20)), closes [#3234](https://github.com/ArcReel/ArcReel/issues/3234) [#3236](https://github.com/ArcReel/ArcReel/issues/3236) [#3237](https://github.com/ArcReel/ArcReel/issues/3237) [#3238](https://github.com/ArcReel/ArcReel/issues/3238)
* **usage:** 供应商已删除或是 Agent 凭证时，用量记录详情里的模型名不再链接到供应商设置 ([a61fda3](https://github.com/ArcReel/ArcReel/commit/a61fda3b796d9fd71aae0ad4c0f3d498fab6bfc0)), closes [#3261](https://github.com/ArcReel/ArcReel/issues/3261)
* **versions:** 恢复版本不再留下半个正式文件，版本快照损坏时恢复与出成片直接报错并指明版本 ([640b243](https://github.com/ArcReel/ArcReel/commit/640b2435cf8e5bbff06bc1acb7d44b81a526a600)), closes [#3289](https://github.com/ArcReel/ArcReel/issues/3289)
* **versions:** 版本文件损坏时，恢复版本与出成片的报错说明是哪一版并给出下一步，部署文档写明只在文件字节数和修改时间不变时跳过读取 ([77c035e](https://github.com/ArcReel/ArcReel/commit/77c035eb590b7b373f4f14c0ee945c581d9fc47d)), closes [#3289](https://github.com/ArcReel/ArcReel/issues/3289) [#3291](https://github.com/ArcReel/ArcReel/issues/3291)
* **video:** OpenAI、Grok、DashScope 首帧或参考图无法发出时在提交前报错，不再静默丢弃、跳过或超发 ([8b76c37](https://github.com/ArcReel/ArcReel/commit/8b76c37a5fcbbffde0fba2f46074f620542b6e13)), closes [#3313](https://github.com/ArcReel/ArcReel/issues/3313)
* **video:** 测试连接对内置供应商下用户添加的模型叠加能力覆盖，与生产执行闸门同一口径 ([c23a208](https://github.com/ArcReel/ArcReel/commit/c23a20814717fe29113e6db29176645b58729743)), closes [#3326](https://github.com/ArcReel/ArcReel/issues/3326)
* **video:** 用户放宽的 DashScope、可灵视频能力真实发出，关掉首帧在付费前拦下 ([7048361](https://github.com/ArcReel/ArcReel/commit/7048361933e2c8f2c05466179cbbd8fbd047ffd7)), closes [#3323](https://github.com/ArcReel/ArcReel/issues/3323)
* **video:** 视频请求按叠加用户覆盖后的能力下发、计量与预估，发不出的要求在付费前报错 ([c16990e](https://github.com/ArcReel/ArcReel/commit/c16990ecbafc21011f3fb50344760dbe3ac07d9f))
* **vidu:** 视频与图片通道不再静默改写分辨率档位，越界档位交上游拒绝 ([2937b04](https://github.com/ArcReel/ArcReel/commit/2937b04c2681e386735e4de061acef79df03eebc)), closes [#3309](https://github.com/ArcReel/ArcReel/issues/3309)
* 卡顿探针收尾与阈值更稳，阻塞护栏收紧放行与写出判定，轮询不再漏掉同时到达的变更提示 ([5dd2c37](https://github.com/ArcReel/ArcReel/commit/5dd2c377c12a1086ea5218e6fae2b4d153f24d9f))
* 失败提示的显示名目录加载失败时保留原响应，删除的自定义供应商 ID 升级后也不复用 ([e2fa98f](https://github.com/ArcReel/ArcReel/commit/e2fa98fe62ad9201960e03162a59f7d1ba094373))
* 失败提示里的供应商与模型显示为设置中的名称，已删除的供应商显示泛称 ([76df13b](https://github.com/ArcReel/ArcReel/commit/76df13b579fb0c9e4072621a24a6e1e8947ba431)), closes [#3098](https://github.com/ArcReel/ArcReel/issues/3098)
* 待修复草稿与 Web 端保存草稿因视频模型配置失败时说清原因 ([6586535](https://github.com/ArcReel/ArcReel/commit/65865358c470f0f79284d5ecb61b158691ed040a)), closes [#3100](https://github.com/ArcReel/ArcReel/issues/3100)
* 文本任务因视频模型配置失败时说清真实原因，集页失败条带可展开详情 ([6cf14e3](https://github.com/ArcReel/ArcReel/commit/6cf14e331a4cfa73ae3b72bd857302cf71536c26)), closes [#3096](https://github.com/ArcReel/ArcReel/issues/3096)
* 生成项目概述不再在事件循环上检查项目目录，阻塞护栏不再放过经测试替身触发的阻塞 ([02b20c6](https://github.com/ArcReel/ArcReel/commit/02b20c6ad13fa3805002d84b26fcb2d260ccc317)), closes [#3171](https://github.com/ArcReel/ArcReel/issues/3171)
* 生成高峰期参考单元列表与编辑、费用估算、发起生成不再卡住事件循环 ([d86a2e2](https://github.com/ArcReel/ArcReel/commit/d86a2e245d943ef0d8df32fc5f9cc5e18734d3d1)), closes [#3156](https://github.com/ArcReel/ArcReel/issues/3156)
* 音频开关冲突与参考图截取提示显示供应商与模型名称 ([7928c1f](https://github.com/ArcReel/ArcReel/commit/7928c1f8cad5291d9435076f49daf67819002373)), closes [#3110](https://github.com/ArcReel/ArcReel/issues/3110)
* 项目、剧本、宫格、导出、端点试跑与 Agent 会话等路径不再在事件循环上读写文件 ([4aae99f](https://github.com/ArcReel/ArcReel/commit/4aae99f2e89e000d0e7fb0cdd942328679929e8f)), closes [#3158](https://github.com/ArcReel/ArcReel/issues/3158)


### ⚡ 性能优化

* **admission:** 参考生视频整批准入与工作流规划里，一批单元只读一份产物清单、在同一份快照上判定 ([22f796f](https://github.com/ArcReel/ArcReel/commit/22f796f65d0030168104d0635f80b16272533bf1))
* **artifacts:** 产物状态查询不再随产物件数平方变慢 ([#3111](https://github.com/ArcReel/ArcReel/issues/3111)) ([ec74120](https://github.com/ArcReel/ArcReel/commit/ec741200941f25f86a1a116980b413dc872ed331))
* **artifacts:** 内容摘要按文件标识缓存，同一文件未变时不再重复哈希 ([f7e343d](https://github.com/ArcReel/ArcReel/commit/f7e343d25bd80e8e61dd14dfa30c7ddcf3983164)), closes [#3151](https://github.com/ArcReel/ArcReel/issues/3151)
* **artifacts:** 写入方登记产物时，项目详情与制作状态不再等清单锁，也不会因锁超时失败 ([3dd7980](https://github.com/ArcReel/ArcReel/commit/3dd7980f58f2fa34659ae9538ada5585019970df)), closes [#3288](https://github.com/ArcReel/ArcReel/issues/3288)
* **artifacts:** 同一次比对内按集建的规划共享 versions.json 解析结果 ([#3115](https://github.com/ArcReel/ArcReel/issues/3115)) ([d76988b](https://github.com/ArcReel/ArcReel/commit/d76988bb526b3902904a0c373eacde1bfdcba0c7))
* **artifacts:** 打开项目判定视频与配音是否最新时，文件没变就不再读视频与版本快照，重启后首开也一样 ([d3b41db](https://github.com/ArcReel/ArcReel/commit/d3b41db4277b1df43391a04e12bdb4ac7c605c2d)), closes [#3292](https://github.com/ArcReel/ArcReel/issues/3292)
* **cost-estimate:** 参考生视频项目的费用估算快约 9 倍，每张设计图一次请求只判定一次可用性 ([4a8ce6b](https://github.com/ArcReel/ArcReel/commit/4a8ce6ba9294d7655dd8f637b39dc3565266869f)), closes [#3287](https://github.com/ArcReel/ArcReel/issues/3287)
* **frontend:** 只含任务终态的变更批次不再全量重拉项目详情 ([f8b4d92](https://github.com/ArcReel/ArcReel/commit/f8b4d920ff1f55bdc5d7ae224f8b338d7a7d36fa)), closes [#3294](https://github.com/ArcReel/ArcReel/issues/3294)
* **infra:** 内容指纹缓存容量调到 65536，可装下 90 集分镜项目 ([74fe25a](https://github.com/ArcReel/ArcReel/commit/74fe25afb7292fd9cb2d405d1675c83b554c8638)), closes [#3293](https://github.com/ArcReel/ArcReel/issues/3293)
* **project-events:** 输入文件未变时，快照轮询不再重新解析和重建 ([52943ec](https://github.com/ArcReel/ArcReel/commit/52943ec983aed5041efd190238c7e822eb94e526)), closes [#3152](https://github.com/ArcReel/ArcReel/issues/3152)
* **reference-video:** 参考单元推算与配置解析的文件读取不再占用事件循环 ([3c2a79e](https://github.com/ArcReel/ArcReel/commit/3c2a79ec6cbf037f90a83b909b52808cf887a414)), closes [#3154](https://github.com/ArcReel/ArcReel/issues/3154)
* **server:** 同一项目的费用估算与项目详情并发请求合流，同时最多 1 份在算、1 份等待 ([155663c](https://github.com/ArcReel/ArcReel/commit/155663c8bcf43241ce8870ea8cc44cae66c56f35)), closes [#3286](https://github.com/ArcReel/ArcReel/issues/3286)


### ♻️ 重构

* **agent-runtime:** 会话 actor 改读 CLI 原始帧流，接住 command_lifecycle 帧 ([f464d14](https://github.com/ArcReel/ArcReel/commit/f464d14570ced3302f7b0ab970745f8a259c8b1b)), closes [#3102](https://github.com/ArcReel/ArcReel/issues/3102)
* **billing:** 计费只按模型目录的价目表计算，不再按注册表的定价声明或 Gemini 默认费率估价 ([798599a](https://github.com/ArcReel/ArcReel/commit/798599a7b9d5bb288c9a57b950e55279590dd7f8)), closes [#3239](https://github.com/ArcReel/ArcReel/issues/3239)
* **catalog:** 模型级信息改经目录查询读取，不再直接读注册表的模型字典 ([00e7856](https://github.com/ArcReel/ArcReel/commit/00e78563012e4f9f1b46dd975b2d8f43ed077258)), closes [#3209](https://github.com/ArcReel/ArcReel/issues/3209)
* **cost-estimate:** 费用估算接口不再接受单元参数，带上它的请求被拒绝 ([4ef31b2](https://github.com/ArcReel/ArcReel/commit/4ef31b2ae43f1054e750ab5dd2f339d594edf010)), closes [#3285](https://github.com/ArcReel/ArcReel/issues/3285)
* **edit-timeline:** 剪辑时间线修订不再记录 Agent 轮次 ([8dcb9e9](https://github.com/ArcReel/ArcReel/commit/8dcb9e9ed3b5add6177191ee8d4b8eb7643f7d15)), closes [#3103](https://github.com/ArcReel/ArcReel/issues/3103)
* **frontend:** 入队类 API 方法以 [@enqueue](https://github.com/enqueue) 标记识别，测试校验 ENQUEUE_METHODS 没有遗漏 ([da92530](https://github.com/ArcReel/ArcReel/commit/da92530ebccd4097f92cbf06c3f945efec093350)), closes [#3308](https://github.com/ArcReel/ArcReel/issues/3308)
* **migration:** 项目结构迁移的目录交换被强杀后不再自动恢复，部署文档改为说明人工恢复方式 ([7f2f71c](https://github.com/ArcReel/ArcReel/commit/7f2f71c8d46ea358ead06a4084bc7220a202bfb4)), closes [#3183](https://github.com/ArcReel/ArcReel/issues/3183)
* **project-events:** stage 2 集成修正——草稿文件名取自 quarantine_filename，不再拼完整路径后取 name ([ab23ec0](https://github.com/ArcReel/ArcReel/commit/ab23ec026b76589342a6a32cb85b8312b4121ee1)), closes [#3180](https://github.com/ArcReel/ArcReel/issues/3180)
* **providers:** 调用通道可注入 HTTP transport 层，为路径覆盖预留接缝 ([554e228](https://github.com/ArcReel/ArcReel/commit/554e228e33633268e906da34855ba52d14cb9bd9)), closes [#3197](https://github.com/ArcReel/ArcReel/issues/3197)
* **video:** Sora 首帧与参考图共用的单槽位上限只在一处声明 ([f6df196](https://github.com/ArcReel/ArcReel/commit/f6df1963ddd888cb5c5dc113769dac20f86e3387))


### 📚 文档

* **adr:** 删除可恢复，恢复只新增，删除记录借迁移链跨版本恢复 ([#3376](https://github.com/ArcReel/ArcReel/issues/3376)) ([d5e0229](https://github.com/ArcReel/ArcReel/commit/d5e0229e141cbd1c6e4d16ecf2c7e86ae20d419c))
* **adr:** 迁移与导入保持原样，生成缺口只拦生成；旁白/解说片段不带台词 ([#3140](https://github.com/ArcReel/ArcReel/issues/3140)) ([d5f8bc6](https://github.com/ArcReel/ArcReel/commit/d5f8bc61fb4742ecae9a4678824d384b61a2d55c))
* **api-docs:** refresh vidu and agnes provider index links ([#3124](https://github.com/ArcReel/ArcReel/issues/3124)) ([23782b8](https://github.com/ArcReel/ArcReel/commit/23782b8e1af1c5132aa5dd6a4c2da4cdaf553d76)), closes [#3095](https://github.com/ArcReel/ArcReel/issues/3095)
* **billing:** 计费规则文档与记账入口跟上按价目表结算的现行实现 ([72ccefd](https://github.com/ArcReel/ArcReel/commit/72ccefd2f2111f455ef8425fa828fc92661de985)), closes [#3263](https://github.com/ArcReel/ArcReel/issues/3263)
* **config:** 退役模型映射的说明补上停服后继，注释只陈述当前映射 ([e8dd4c2](https://github.com/ArcReel/ArcReel/commit/e8dd4c2178649032ec9d8153219f71d10b60cc62)), closes [#3297](https://github.com/ArcReel/ArcReel/issues/3297)
* **domain:** 新增模型目录、价目表与 Agent 按模型计费的领域模型与 ADR ([#3162](https://github.com/ArcReel/ArcReel/issues/3162)) ([bd625cc](https://github.com/ArcReel/ArcReel/commit/bd625ccb07081f0032c3e1b08692daf4ae7e30d0))
* **glossary:** Agent 记忆的两类文件定名为记忆索引与记忆文件 ([#3375](https://github.com/ArcReel/ArcReel/issues/3375)) ([e310e78](https://github.com/ArcReel/ArcReel/commit/e310e7817177be28e87d1180d7856a073b28fec5))
* **i18n:** 补齐滞后的英文页并让 translation-lock 支持单页记录 ([d37b986](https://github.com/ArcReel/ArcReel/commit/d37b986d20940695f5a64c3f2bdfd0ba688cd974)), closes [#3354](https://github.com/ArcReel/ArcReel/issues/3354)
* **lessons-sweep:** 巡检频率只由定时任务决定，只推进标记的 PR 直接开启 auto-merge ([#3325](https://github.com/ArcReel/ArcReel/issues/3325)) ([6a10887](https://github.com/ArcReel/ArcReel/commit/6a1088733683833d053ef0b9ce38ef5be6073881))
* **lessons:** 教训只记有代价或值得改环境的错，过期与退出窗口缩到 30 天，统一术语 ([#3336](https://github.com/ArcReel/ArcReel/issues/3336)) ([a47237a](https://github.com/ArcReel/ArcReel/commit/a47237af8a977939940088da0095f964e7a799d8))
* **readme:** add APIMart to sponsors ([#3333](https://github.com/ArcReel/ArcReel/issues/3333)) ([0af78cb](https://github.com/ArcReel/ArcReel/commit/0af78cb0e680232234f2271a91535b27605ea2e5))
* **readme:** remove Sidrune AI from sponsors ([5d71fe0](https://github.com/ArcReel/ArcReel/commit/5d71fe0a637b36da2f344f3ccd57ba4ebaafb0ec))
* **standards:** 写明取消的真实来源与供应商返回后的落账段不可中断 ([#3181](https://github.com/ArcReel/ArcReel/issues/3181)) ([8bd7dc6](https://github.com/ArcReel/ArcReel/commit/8bd7dc6824e77cf67a79406abe13dcb00add237e))
* **standards:** 新增教训台账与找用户判据，规范收窄为审查期使用 ([#3296](https://github.com/ArcReel/ArcReel/issues/3296)) ([55f2578](https://github.com/ArcReel/ArcReel/commit/55f2578e88624b95f73f7ee2082674c7fceb3c04))
* **standards:** 逐条审计规范，按载体重新安置规则 ([#3310](https://github.com/ArcReel/ArcReel/issues/3310)) ([5e6492a](https://github.com/ArcReel/ArcReel/commit/5e6492af9ccdc67a37c32e24f4e30410c6f77563))
* **standards:** 防御只针对常规可达的场景，审查循环第 3 轮起提示回到收敛规则 ([b276e64](https://github.com/ArcReel/ArcReel/commit/b276e64c91099d68cbbaddca0364f25bb1165981))
* **triage:** license/cla 状态缺失时先触发 CLA Assistant 重新检查 ([#3404](https://github.com/ArcReel/ArcReel/issues/3404)) ([a378c01](https://github.com/ArcReel/ArcReel/commit/a378c017d04856fc2ef3f5e1d85b0406ab7383a7))
* **triage:** 接手由 subagent 执行并可在本地运行外部 PR 代码，补录逐条字幕计时的 out-of-scope 条目 ([#3345](https://github.com/ArcReel/ArcReel/issues/3345)) ([75784a2](https://github.com/ArcReel/ArcReel/commit/75784a29574442e5229dc8f9b2853ce7e1707aaf))
* **triage:** 每日无人值守 triage 的分流规则，外部 PR 纳入 triage，CONTRIBUTING 写明新功能与大改动先开 issue ([#3342](https://github.com/ArcReel/ArcReel/issues/3342)) ([b991781](https://github.com/ArcReel/ArcReel/commit/b991781391531e86f0517b8efc1786860a54ccf9))
* **triage:** 重查后 license/cla 仍缺失时列入摘要，不按未签署处理 ([#3406](https://github.com/ArcReel/ArcReel/issues/3406)) ([c2877f7](https://github.com/ArcReel/ArcReel/commit/c2877f7863fe0eeb90105ea51f29253ff904f168))

## [0.33.0](https://github.com/ArcReel/ArcReel/compare/v0.32.0...v0.33.0) (2026-10-08)


### 🌟 版本亮点

* **界面整体改版：** 全部页面基于 shadcn/ui 重做，布局、视觉和操作方式统一。窗口较小时，弹窗的标题和按钮也始终可见。
  * **保存与离开提示：** 编辑内容统一为先修改、再保存。离开页面或切换选中项时，如有未保存的修改会先提示，不再静默丢弃。
  * **工作区与 Agent 面板：** Agent 悬浮球改为顶栏开关，项目菜单改为可搜索的项目切换器。Agent 的工具调用等过程收为单行显示，提问时问题显示在输入框位置。
  * **项目页面：** 项目大厅改为海报卡片，最近有改动的项目排在最前；概览改为单列的故事设定页；分集视图改为分集目录与原文并排；剧集页头精简为两行。
  * **分镜与资产：** 分镜编辑与设定集重新排版，各类资产使用同一个详情面板编辑。项目资产新增删除入口，删除前会列出仍在引用该资产的集。
  * **设置位置调整：** 外部 Agent 接入改为设置页，原「API 密钥」改称「访问令牌」。GitHub 访问代理和官方服务开关移到市场的「设置」标签页。项目设置改为侧栏分页。
* **模型更新：** Agnes 新增 3.0/2.5 文本、图片和视频模型，并设为 Agnes 的默认模型。新增 Grok Imagine Video 1.5 和 1.5 Lite，支持 1080p 输出。Gemini 3.1 Flash Lite 改用正式模型 ID，已保存的选择会自动迁移。
* **加载与稳定性：** 列表改为加载缩略图，重新生成后不再显示旧图，视频可以边下载边播放。外部 Agent 可以直接通过 `/mcp` 连接。

### ✨ 新功能

* **agent-memory:** rebuild the memory editor with a file rail, one edit unit per file and leave protection ([d4e07dd](https://github.com/ArcReel/ArcReel/commit/d4e07dd8b54f5fa071de7647832add1b51873da1)), closes [#3009](https://github.com/ArcReel/ArcReel/issues/3009)
* **agent:** answer agent questions in place of the composer, track todos in one row and browse session history from the panel header ([a4a0e41](https://github.com/ArcReel/ArcReel/commit/a4a0e4183a68ef1f8050948e2f959c0ebfbae567)), closes [#3016](https://github.com/ArcReel/ArcReel/issues/3016)
* **agent:** rework the agent panel message flow with follow-to-bottom scrolling, bubble user messages and an inline editor ([1540105](https://github.com/ArcReel/ArcReel/commit/154010548ea0eaf81ec347074addaf24ac712349)), closes [#3014](https://github.com/ArcReel/ArcReel/issues/3014)
* **agent:** show compacted context as a divider, infer orphaned subagent outcomes and give agent failures a one-line conclusion ([8e3bf9c](https://github.com/ArcReel/ArcReel/commit/8e3bf9c3bd80235e843434e68a25501344633e2f)), closes [#3017](https://github.com/ArcReel/ArcReel/issues/3017)
* **agent:** show tool calls, subagents, skills and background tasks as single-line work rows with localized names and summaries ([3da3f3c](https://github.com/ArcReel/ArcReel/commit/3da3f3c2fa9ea395487556e06060e2a6897ed48e)), closes [#3015](https://github.com/ArcReel/ArcReel/issues/3015)
* **agnes:** add Agnes 3.0/2.5 text, image and video models as the new defaults ([#2901](https://github.com/ArcReel/ArcReel/issues/2901)) ([b3a1270](https://github.com/ArcReel/ArcReel/commit/b3a1270c7a71c61ca8fbe12ff9a93c88312d0711))
* **assets:** rebuild the asset library with a detail sheet, live counts and infinite scroll, and turn add-to-library into a read-only preview ([9276054](https://github.com/ArcReel/ArcReel/commit/92760544b335072d610dae942bb4920b7eea21fa)), closes [#3011](https://github.com/ArcReel/ArcReel/issues/3011)
* **comfyui:** let inference rules register autogrow inputs by name prefix ([12e085c](https://github.com/ArcReel/ArcReel/commit/12e085c0c395e69f1faf4d74224cd59bb9dea519)), closes [#2665](https://github.com/ArcReel/ArcReel/issues/2665)
* **edit-view:** keep the player, clip details and full-width tracks on one screen, and move the render dialog to the new primitives ([398ba2f](https://github.com/ArcReel/ArcReel/commit/398ba2f459375b2e7e29510a174e63df66a2a93f)), closes [#3024](https://github.com/ArcReel/ArcReel/issues/3024)
* **episode-page:** two-row episode header with view tabs, gap-counted batch fill and a progress popover ([0f376dd](https://github.com/ArcReel/ArcReel/commit/0f376dd35bbf8726c77ad8d7cd379a9e620bd7fe)), closes [#3020](https://github.com/ArcReel/ArcReel/issues/3020)
* **episode:** start an episode's first script plan from the plan tab — instructions, hand-off and source in one place ([404a7a4](https://github.com/ArcReel/ArcReel/commit/404a7a4edc590d1c9feccd82acf56f3bd34ec5a9)), closes [#3028](https://github.com/ArcReel/ArcReel/issues/3028)
* **episodes:** turn the episodes view into an episode outline beside the source manuscript ([e26ef8a](https://github.com/ArcReel/ArcReel/commit/e26ef8ad2b6c56cb79b8d2194e280a54f2f0db29)), closes [#3027](https://github.com/ArcReel/ArcReel/issues/3027)
* **frontend:** add a shared page shell and regroup global settings navigation ([7c53e29](https://github.com/ArcReel/ArcReel/commit/7c53e29272a8219d7030b7b4a9ce532a8c74846c)), closes [#2998](https://github.com/ArcReel/ArcReel/issues/2998)
* **frontend:** adopt shadcn semantic tokens with a single brand purple, red destructive and Nova radius scale ([9525d92](https://github.com/ArcReel/ArcReel/commit/9525d920d9c5d7e10bde45d6a089f30bd93baa86)), closes [#2994](https://github.com/ArcReel/ArcReel/issues/2994)
* **frontend:** ask before leaving unsaved changes and pin a save bar to settings forms ([c3d83a8](https://github.com/ArcReel/ArcReel/commit/c3d83a8f06334087d6dc3980bace3c321f53d41e)), closes [#2997](https://github.com/ArcReel/ArcReel/issues/2997)
* **frontend:** browse providers in a preset/custom rail and manage keys in dialogs ([88b735c](https://github.com/ArcReel/ArcReel/commit/88b735ce2640119286b14e574a3aa9332031f775)), closes [#3002](https://github.com/ArcReel/ArcReel/issues/3002)
* **frontend:** edit custom provider models in an expandable table ([d940b1c](https://github.com/ArcReel/ArcReel/commit/d940b1c1693d091f716013a9ca892056ea5f4de6)), closes [#3004](https://github.com/ArcReel/ArcReel/issues/3004)
* **frontend:** grow multi-line inputs with their content and scroll past a height cap ([08d7d7e](https://github.com/ArcReel/ArcReel/commit/08d7d7e900037ef12b0953834a279b6d3a97a08b)), closes [#2996](https://github.com/ArcReel/ArcReel/issues/2996)
* **frontend:** initialize shadcn/ui on Base UI, self-host fonts and move business components out of components/ui ([f795c54](https://github.com/ArcReel/ArcReel/commit/f795c5434db46764bda15e6591be6c4045470a4f)), closes [#2993](https://github.com/ArcReel/ArcReel/issues/2993)
* **frontend:** keep dialog titles and actions in view, add undo to toasts and show scrollbars at rest ([d6c3080](https://github.com/ArcReel/ArcReel/commit/d6c308019523a4a7122909ec5fcaf2bf85cf1e9c)), closes [#2995](https://github.com/ArcReel/ArcReel/issues/2995)
* **frontend:** rebuild login, 404 and export scope dialog on shared primitives, retire /lorebook and /clues ([84e6a93](https://github.com/ArcReel/ArcReel/commit/84e6a93ac30023181a83dcf6972da27cc6714111)), closes [#3036](https://github.com/ArcReel/ArcReel/issues/3036)
* **frontend:** rebuild the ArcReel Agent settings section around Agent providers ([07c4f0a](https://github.com/ArcReel/ArcReel/commit/07c4f0af5ec11a3f9bc1e7f0309e50bc4e0dce2f)), closes [#3000](https://github.com/ArcReel/ArcReel/issues/3000)
* **frontend:** rebuild the endpoints section with a bottom save bar and the models using each endpoint ([676af0b](https://github.com/ArcReel/ArcReel/commit/676af0bc8d3253b0f622ddb7b181912424c88b84)), closes [#3003](https://github.com/ArcReel/ArcReel/issues/3003)
* **frontend:** rebuild the new-project wizard as a fixed-height three-step dialog with a shared duration tier picker ([2c8a2b7](https://github.com/ArcReel/ArcReel/commit/2c8a2b7aed46fc657b02fee96f2e36024af34c70)), closes [#3007](https://github.com/ArcReel/ArcReel/issues/3007)
* **frontend:** set code, model ID, token and request path fields in a monospace font, keep URL fields proportional ([7ca80c3](https://github.com/ArcReel/ArcReel/commit/7ca80c3ac34b3237c720e519809ad69bcacd23b8)), closes [#3064](https://github.com/ArcReel/ArcReel/issues/3064)
* **frontend:** turn external Agent access into a settings page and rename API keys to access tokens ([a704fba](https://github.com/ArcReel/ArcReel/commit/a704fbad7b43d34831932eac60147f20d2d6c58a)), closes [#3001](https://github.com/ArcReel/ArcReel/issues/3001)
* **grid:** rebuild the storyboard grid view as group cards with a media-first composite column ([94c8120](https://github.com/ArcReel/ArcReel/commit/94c8120041eda3f660b33c1742d35b2a82a7b661)), closes [#3025](https://github.com/ArcReel/ArcReel/issues/3025)
* **grok:** add Grok Imagine Video 1.5 and 1.5 Lite with 1080p output ([ba57c9a](https://github.com/ArcReel/ArcReel/commit/ba57c9a2e6d97b576bfbdbd0588c87b4e7c42b1d)), closes [#2986](https://github.com/ArcReel/ArcReel/issues/2986)
* **grok:** let Grok video turn its audio track off and bill 720p at the official rate ([6f8231c](https://github.com/ArcReel/ArcReel/commit/6f8231c7ae56361aeef6f3ecd976dc4b25ac07bb)), closes [#2950](https://github.com/ArcReel/ArcReel/issues/2950)
* **lobby:** rebuild the project lobby with poster cards, progress filters and most-recent-first ordering ([d076853](https://github.com/ArcReel/ArcReel/commit/d076853e1e18d9eb78f6728d5cc1ac689e4e7973)), closes [#3010](https://github.com/ArcReel/ArcReel/issues/3010)
* **lorebook:** browse asset images in a gallery viewer with versions and confirmed restore ([cb1d3c3](https://github.com/ArcReel/ArcReel/commit/cb1d3c3d9e9bba32c7d5356107f5eff249516639)), closes [#3032](https://github.com/ArcReel/ArcReel/issues/3032)
* **lorebook:** browse characters, scenes, props and products as one card grid with filters and a single actions menu ([d55cd1a](https://github.com/ArcReel/ArcReel/commit/d55cd1a99ab486e2420333c38340d41facbe24c3)), closes [#3029](https://github.com/ArcReel/ArcReel/issues/3029)
* **lorebook:** delete project assets from the card menu, warning which episodes still reference them ([e498fbb](https://github.com/ArcReel/ArcReel/commit/e498fbb43495bdd8b26c9fa51a997bd383e61ab0)), closes [#3033](https://github.com/ArcReel/ArcReel/issues/3033)
* **lorebook:** edit every asset type in one detail sheet that guards unsaved changes ([fb5d95f](https://github.com/ArcReel/ArcReel/commit/fb5d95f8c97eb3693a31afe0c8ba03cc5c96cb61)), closes [#3030](https://github.com/ArcReel/ArcReel/issues/3030)
* **lorebook:** manage character derivatives in a section of the detail sheet with inline saves ([3b07686](https://github.com/ArcReel/ArcReel/commit/3b076865fc87447cba70e934563b0760a8aa03ee)), closes [#3031](https://github.com/ArcReel/ArcReel/issues/3031)
* **market:** rebuild the market section with browse, my shares and settings tabs and keyboard-sortable sources ([302d63f](https://github.com/ArcReel/ArcReel/commit/302d63f9c8c147a82a3f27be9b1f74d136758c3c)), closes [#3005](https://github.com/ArcReel/ArcReel/issues/3005)
* **onboarding:** restyle the tour and demo workbench, and hand off to the agent in place ([7096dee](https://github.com/ArcReel/ArcReel/commit/7096deef1dcab2467a15c4286584ee46a84b2a63)), closes [#3035](https://github.com/ArcReel/ArcReel/issues/3035)
* **overview:** rebuild the project overview as a single-column story setting page and slim the empty-project welcome ([63e9e3c](https://github.com/ArcReel/ArcReel/commit/63e9e3c83c668a87c337f3db764aa84c742af568)), closes [#3018](https://github.com/ArcReel/ArcReel/issues/3018)
* **overview:** take an ad project's first input on the overview and edit its story setting in a video-page tab ([5e1f962](https://github.com/ArcReel/ArcReel/commit/5e1f9623b9c12f4129ca078b20a2d25d26c6f74b)), closes [#3034](https://github.com/ArcReel/ArcReel/issues/3034)
* **overview:** tell a real zero cost from an unknown one and link unpriced models to their price settings ([177757b](https://github.com/ArcReel/ArcReel/commit/177757b6b7a03172c463cb8f03b4f0c001d11167)), closes [#3019](https://github.com/ArcReel/ArcReel/issues/3019)
* **project-settings:** rebuild project settings with sidebar tabs, one save bar and live model override badges ([5096473](https://github.com/ArcReel/ArcReel/commit/5096473534ac933a063bb5dfd88e19c269a727df)), closes [#3008](https://github.com/ArcReel/ArcReel/issues/3008)
* **reference:** rebuild the reference video workbench with keyboard-sortable units, an inline save bar and a portrait-sized preview ([a6b39fd](https://github.com/ArcReel/ArcReel/commit/a6b39fdcd73be9bc6e0e31741b8f94172173fb15)), closes [#3026](https://github.com/ArcReel/ArcReel/issues/3026)
* **settings:** rebuild default models, prompt templates and about, and show config issues in place ([0538b8c](https://github.com/ArcReel/ArcReel/commit/0538b8c80be8978d6815b68459a473316c51baac)), closes [#2999](https://github.com/ArcReel/ArcReel/issues/2999)
* **timeline:** edit a shot as one unit — fields save together, switching shots asks first, J/K switch and ⌘S saves ([4a70419](https://github.com/ArcReel/ArcReel/commit/4a7041989c4782535fcd2782472c0b7a4a28e71a)), closes [#3023](https://github.com/ArcReel/ArcReel/issues/3023)
* **timeline:** lay out shot details as refs, prompts and lines beside a container-sized media column, with a keyboard-sortable shot list ([8b978d8](https://github.com/ArcReel/ArcReel/commit/8b978d861f104dc406fa5da2ec130b33789ce35a)), closes [#3022](https://github.com/ArcReel/ArcReel/issues/3022)
* **usage:** show project titles in usage records and rebuild the usage section on the new design system ([1f6b701](https://github.com/ArcReel/ArcReel/commit/1f6b701e49de08191a25748481e760cfcab5a076)), closes [#3006](https://github.com/ArcReel/ArcReel/issues/3006)
* **workspace:** resizable sidebar and Agent panel with a header toggle ([3747003](https://github.com/ArcReel/ArcReel/commit/3747003da53cf7bab865f8762cbf3ef0d76eae22)), closes [#3012](https://github.com/ArcReel/ArcReel/issues/3012)
* **workspace:** searchable project switcher, anchored notifications and keyboard-sortable episodes in the workspace header and sidebar ([1853eb3](https://github.com/ArcReel/ArcReel/commit/1853eb34887f13d0a6591392a608f05944ff2660)), closes [#3013](https://github.com/ArcReel/ArcReel/issues/3013)
* 媒体缓存按版本键修正、列表改用按需缩略图、视频 faststart 与路由按需加载 ([#3075](https://github.com/ArcReel/ArcReel/issues/3075)) ([6870ad7](https://github.com/ArcReel/ArcReel/commit/6870ad7c115e1abafbce6a312b9de1672e6f9d02))


### 🐛 Bug 修复

* **agent:** announce only new failures, keep code block names and focus current, and report session deletion results ([7512422](https://github.com/ArcReel/ArcReel/commit/7512422b02ea9316029986352a4302fbc4e527f3)), closes [#3058](https://github.com/ArcReel/ArcReel/issues/3058)
* **agent:** 后台子智能体完成后 agent 自行开启的轮次正常显示，闲置清理不再杀掉运行中的子智能体 ([#3072](https://github.com/ArcReel/ArcReel/issues/3072)) ([17c805b](https://github.com/ArcReel/ArcReel/commit/17c805b48e863729eed08e405518b49aa31a7d08))
* **assets:** keep asset and derivative edits safe across external changes, busy assets and failed refreshes ([5335a2c](https://github.com/ArcReel/ArcReel/commit/5335a2ca76f762fc487c5378d29dd379f673034e))
* **dashscope:** send qwen-long structured output requests straight to the compatible fallback ([#2897](https://github.com/ArcReel/ArcReel/issues/2897)) ([e530d88](https://github.com/ArcReel/ArcReel/commit/e530d88094306f26af240c6bff35fd897b10abf5))
* **edit-unit:** keep unsaved edits until a guarded deletion actually succeeds ([932c4fe](https://github.com/ArcReel/ArcReel/commit/932c4fe3acbb7dd1b267386cf962909f89be4623)), closes [#3055](https://github.com/ArcReel/ArcReel/issues/3055)
* **endpoint-test:** gate test-connection video requests on the same tier-narrowed capabilities as production ([e6ff287](https://github.com/ArcReel/ArcReel/commit/e6ff287e371a0ad89b3f833af76fa68a83258eda)), closes [#2988](https://github.com/ArcReel/ArcReel/issues/2988)
* **episode:** keep unsaved edits safe across switches, deletions and planning, and stabilize the stage ([9aaf441](https://github.com/ArcReel/ArcReel/commit/9aaf44130837120c099b2f774f05670877c91a66))
* **frontend:** keep overview generation running across navigation, localize fallback copy and land notification jumps ([0836f47](https://github.com/ArcReel/ArcReel/commit/0836f47ea4fbe5172d6885480f7a71a2590bbe14)), closes [#3059](https://github.com/ArcReel/ArcReel/issues/3059)
* **frontend:** keep the onboarding bubble beside its card, drop empty gaps in agent replies, and retire legacy UI code behind source-wide lint and screenshot gates ([1fd8d03](https://github.com/ArcReel/ArcReel/commit/1fd8d0376e91ab9fe81b0b84cc4881c44ac49448)), closes [#3039](https://github.com/ArcReel/ArcReel/issues/3039)
* **frontend:** keep the rebuilt lobby, wizard, asset library, settings and memory editor consistent under concurrent edits ([9d48599](https://github.com/ArcReel/ArcReel/commit/9d48599df2ee3a782983db02d4a5f0ef1588d460))
* **frontend:** leave unsaved changes without losing history, in-flight saves or invalid edits ([66d4714](https://github.com/ArcReel/ArcReel/commit/66d47148fbcd35feb17233209d4fc79f51711556))
* **frontend:** let long dialog text scroll by keyboard, keep long names and narrow canvases from scrolling sideways, and harden page-level tests ([759c0f7](https://github.com/ArcReel/ArcReel/commit/759c0f73235f1e0c8496dc11df2ed10602774f7e)), closes [#3062](https://github.com/ArcReel/ArcReel/issues/3062)
* **frontend:** lint every source file for motion variants, unpositioned scroll containers and scrollbar styling ([28bdcc9](https://github.com/ArcReel/ArcReel/commit/28bdcc971f759ad559d891027acdeb3777b9c54b)), closes [#3065](https://github.com/ArcReel/ArcReel/issues/3065)
* **frontend:** show every queued toast, block the browser save dialog in overlays and keep merge and rename confirms in step with asset writes ([7987c37](https://github.com/ArcReel/ArcReel/commit/7987c37a5aa58dd663a93634704c45c7115e728b)), closes [#3057](https://github.com/ArcReel/ArcReel/issues/3057)
* **frontend:** warn when the refresh after a write fails and stop reporting success alongside it ([ab31544](https://github.com/ArcReel/ArcReel/commit/ab315446a6e471ea736878a49b01a0b3ceedffdd)), closes [#3056](https://github.com/ArcReel/ArcReel/issues/3056)
* **gemini-video:** stream AI Studio video downloads to disk to cut peak memory ([9c15180](https://github.com/ArcReel/ArcReel/commit/9c151804ee649e421663b03251741ca30d08f2d7)), closes [#2951](https://github.com/ArcReel/ArcReel/issues/2951)
* **gemini-video:** write Vertex video downloads atomically so failures leave no truncated file ([b0efbf1](https://github.com/ArcReel/ArcReel/commit/b0efbf11571e963f047ef54c245a1184b9e1cf8d)), closes [#2985](https://github.com/ArcReel/ArcReel/issues/2985)
* **gemini:** switch Gemini 3.1 Flash Lite to its formal model ID and migrate saved selections ([#2898](https://github.com/ArcReel/ArcReel/issues/2898)) ([600b605](https://github.com/ArcReel/ArcReel/commit/600b605f74ab5420a3dd622ae7a30704109c243e))
* **grid:** show interrupted grid generations and let them be regenerated, split or uploaded ([#2896](https://github.com/ArcReel/ArcReel/issues/2896)) ([9e7181b](https://github.com/ArcReel/ArcReel/commit/9e7181b89dcc03a867e845e316452bf4323f3b46))
* **image-backends:** reject inline base64 that does not decode to PNG, JPEG or WebP ([#2927](https://github.com/ArcReel/ArcReel/issues/2927)) ([774d2d3](https://github.com/ArcReel/ArcReel/commit/774d2d3df317cc120ce7dfe665a121b033994c4a))
* let external agents connect at /mcp without a redirect and stop advertising an OAuth flow remote MCP cannot complete ([#3069](https://github.com/ArcReel/ArcReel/issues/3069)) ([dcba938](https://github.com/ArcReel/ArcReel/commit/dcba9385dbfb9b2cbdfcb02473142cb0d2896c29))
* match accented names in asset search, count every saved change toward project activity, and keep leave prompts and the handoff tip correct across views ([0ebdebc](https://github.com/ArcReel/ArcReel/commit/0ebdebc5714f5918f567f4e77c0393e0f91b4a49))
* match asset search the same way on SQLite and PostgreSQL and save only changed project settings ([ce7130d](https://github.com/ArcReel/ArcReel/commit/ce7130d0e49b24137ff80a6e12acb686c3e5bd6f)), closes [#3060](https://github.com/ArcReel/ArcReel/issues/3060)
* **projects:** count draft, script plan, edit timeline and memory changes toward a project's last activity ([af3fe7c](https://github.com/ArcReel/ArcReel/commit/af3fe7cdb3d8924c8fd917c16898e3ea67701ea8)), closes [#3061](https://github.com/ArcReel/ArcReel/issues/3061)
* **settings:** keep edits, async loads and dialogs reliable across the rebuilt settings sections ([6a861b4](https://github.com/ArcReel/ArcReel/commit/6a861b4a25164f6d11242941f80aeb28e7975311))
* **settings:** lead built-in endpoints with creating a provider, hold cancel during imports and open the market on the media type in use ([c5d0b66](https://github.com/ArcReel/ArcReel/commit/c5d0b66588e499a24a4fe00ed05161ece2ed31a4)), closes [#3063](https://github.com/ArcReel/ArcReel/issues/3063)
* **video:** settle stage integration fixes for Gemini downloads, Grok frame inputs and trial-run gating ([4df0b1e](https://github.com/ArcReel/ArcReel/commit/4df0b1ec0f479db5859c02cb31000cbd2e555ad0)), closes [#2951](https://github.com/ArcReel/ArcReel/issues/2951) [#2986](https://github.com/ArcReel/ArcReel/issues/2986) [#2988](https://github.com/ArcReel/ArcReel/issues/2988)
* **workflow:** state each production-progress hint once, tagged with its unit, without raw codes or provider handles ([52b241f](https://github.com/ArcReel/ArcReel/commit/52b241f192bac040bb35b05d474ce0cd94cf7837)), closes [#3021](https://github.com/ArcReel/ArcReel/issues/3021)
* **workspace:** keep the Agent panel following new replies and the overview accurate when refreshes fail or spend is unknown ([deb1241](https://github.com/ArcReel/ArcReel/commit/deb12418300cf9d8c5a74c55f7144c4421f6b111))


### ♻️ 重构

* **frontend:** move the header status bar and end-frame picker onto shared popovers and dialogs ([bc025c6](https://github.com/ArcReel/ArcReel/commit/bc025c678822ed63c00dae6de39df5dd4a086ef1)), closes [#3038](https://github.com/ArcReel/ArcReel/issues/3038)
* **frontend:** move the remaining shared dialogs, draft status bars and image preview onto the shadcn primitives ([5bfe359](https://github.com/ArcReel/ArcReel/commit/5bfe359632f5b93f6533347753c0e44338583ab6)), closes [#3037](https://github.com/ArcReel/ArcReel/issues/3037)


### 📚 文档

* **readme:** rebrand sponsor Fluxion AI to Sidrune AI ([#3076](https://github.com/ArcReel/ArcReel/issues/3076)) ([35f0d4e](https://github.com/ArcReel/ArcReel/commit/35f0d4e6615e5a57d79192dd06387a73528ed813))

## [0.32.0](https://github.com/ArcReel/ArcReel/compare/v0.31.0...v0.32.0) (2026-10-02)


### 🌟 版本亮点

* **剪辑视图与成片：** 集页新增剪辑视图，按剪辑时间线拼接播放视频，并配有旁白、字幕和 BGM 轨。可直接在剪辑视图内出片，成片在本地渲染，可带旁白、烧入字幕、BGM 和转场；也可导出剪映草稿。剪辑时间线支持复制、改名、修订历史和回滚。工作流中的「导出」一步改为「剪辑」。
* **Agent 剪辑与看素材：** Agent 可通过 edit-video skill 新建和批量编辑剪辑时间线。Agent 查看视频素材时使用联系表，联系表附带黑屏、卡帧和镜头切换点信号。对话中的「跳到这里看」链接直达剪辑视图或单元预览，并定位到对应时间点。
* **分集视图：** 「分集」视图取代「源文件」页。分集可一键 AI 规划到结尾，也可在原文上手工切分、拆分和合并。集支持新建、插入、删除和调序。重新规划时左栏并排对比新旧分法，再决定采纳或放弃。源文件在 ArcReel 之外改动后，可在「分集」视图查看受影响的集并确认更新。
* **脚本与资产：** 集页可一键 AI 规划脚本，规划时识别本集新增的资产；也可从空白开始手写一集。广告/短片可 AI 生成整份脚本。内容确认页可修改时长、引用和说话人。提示词可一键编写。资产可按集批量生成，同类型资产可合并。时间线可批量生成本集缺失的分镜图和分镜视频。待修复草稿可交给 AI 修复。
* **自定义端点与市场：** 声明式端点支持图片，包括文生图、图生图和 base64 内联返回；测试连接时直接展示生成的图片。市场可按媒体类型筛选，并显示官方条目的安装量和评分。声明式端点和 ComfyUI 端点可分享到官方市场。
* **数据目录统一：** 项目、全局资产库和日志统一放在数据根下，Docker 只需挂载一个数据卷。升级时自动迁移现有项目与会话。
* **费用与可靠性：** 视频报价与实际扣费按同一请求分辨率计价；Veo 未设分辨率时按 720p 计价。删除项目或覆盖导入项目后，同名项目不再沿用旧项目的任务、用量和会话。ffmpeg 改为随包附带，媒体探测不再依赖 ffprobe。

### ✨ 新功能

* **ad-script:** 广告/短片可 AI 生成与重新生成整份脚本，新角色、场景与道具随脚本登记 ([abf2b06](https://github.com/ArcReel/ArcReel/commit/abf2b06c4a27cfb9abc1d339cb86a8a997dca625)), closes [#2861](https://github.com/ArcReel/ArcReel/issues/2861)
* **Agent 工具集:** generate_videos 迁入单源声明，内嵌侧拿到结构化准入明细与逐 ID 结果 ([fcc3803](https://github.com/ArcReel/ArcReel/commit/fcc38031196c2b6bac2eb1e288c126369cbeb978)), closes [#2709](https://github.com/ArcReel/ArcReel/issues/2709)
* **Agent 工具集:** patch_episode_script 迁入单源声明，两宿主拿到同一份 script_patch 结果 ([33cc5c9](https://github.com/ArcReel/ArcReel/commit/33cc5c94b52de7a323eb3b7853f7ecca189d4870)), closes [#2706](https://github.com/ArcReel/ArcReel/issues/2706)
* **Agent 工具集:** 入口、定向与修复通道 12 个工具迁到声明，新增无 scope 声明变体 ([25a4eed](https://github.com/ArcReel/ArcReel/commit/25a4eed496c4621d453d41fc6f67166f7c1001f5)), closes [#2703](https://github.com/ArcReel/ArcReel/issues/2703)
* **Agent 工具集:** 分集规划与待补全 4 个工具迁到声明，外部 Agent 入口补齐迁移阻断 ([9a435c6](https://github.com/ArcReel/ArcReel/commit/9a435c65b43b05486092aec6ff04a91790ae7e16)), closes [#2704](https://github.com/ArcReel/ArcReel/issues/2704)
* **Agent 工具集:** 媒体首批 5 个工具迁入单源声明，内嵌侧拿到结构化终态生成结果 ([87d8f5c](https://github.com/ArcReel/ArcReel/commit/87d8f5ca22c786391a4aa7b8fb7cc7ca2bdb8135)), closes [#2707](https://github.com/ArcReel/ArcReel/issues/2707)
* **Agent 工具集:** 宫格生成与切分工具迁入单源声明，list_only 预览两宿主同 JSON ([1bd385d](https://github.com/ArcReel/ArcReel/commit/1bd385d1ca2cf477d4e5a3586370e9ff425c9b60)), closes [#2708](https://github.com/ArcReel/ArcReel/issues/2708)
* **Agent 工具集:** 文本生成、内容确认与草稿 7 个工具迁入单源声明，远程文本生成退掉进度心跳 ([2806b63](https://github.com/ArcReel/ArcReel/commit/2806b635936b55c4672b1e834434392c9a27b03d)), closes [#2705](https://github.com/ArcReel/ArcReel/issues/2705)
* **Agent 工具集:** 新增单源声明机制，7 个内容读取工具两宿主同源暴露 ([8734ff2](https://github.com/ArcReel/ArcReel/commit/8734ff2eaef5615b5376c7cf1790446cbc39b3cb)), closes [#2702](https://github.com/ArcReel/ArcReel/issues/2702)
* **agent:** 支持选择视频单元版本并同步更新预览 ([71bf849](https://github.com/ArcReel/ArcReel/commit/71bf849a6d8a484134ce4149fc7f0b32dffc5590)), closes [#2800](https://github.com/ArcReel/ArcReel/issues/2800)
* **artifacts:** 上传的分镜图与视频按上传字节登记 ([39cdec1](https://github.com/ArcReel/ArcReel/commit/39cdec12b7ff594a432b6aecb6bde63386c74f5f)), closes [#2866](https://github.com/ArcReel/ArcReel/issues/2866)
* **asset-sheet:** 资产图与衍生资产图改用生成输入，执行、时效判定与预览共用一份装配 ([30ed522](https://github.com/ArcReel/ArcReel/commit/30ed522502a19a8763377c0240fe148b3901e32d)), closes [#2684](https://github.com/ArcReel/ArcReel/issues/2684)
* **assets:** 按集批量生成待生成资产并统一卡片状态 ([721d2bd](https://github.com/ArcReel/ArcReel/commit/721d2bd52b2cff4393482bd91f54c432a4667710)), closes [#2864](https://github.com/ArcReel/ArcReel/issues/2864)
* **assets:** 资产卡片可「并入…」同类型资产，合并前按集预览影响 ([9dac9a1](https://github.com/ArcReel/ArcReel/commit/9dac9a10805d5667a37ff3badf83a82e0d3a26ad)), closes [#2865](https://github.com/ArcReel/ArcReel/issues/2865)
* **BGM:** 剪辑视图可上传 BGM，Agent 可把 BGM 摆进剪辑时间线，成片与剪映草稿混入 BGM ([ff7c62b](https://github.com/ArcReel/ArcReel/commit/ff7c62b112b1b520cba9b2110caf3d6fb6dd5736)), closes [#2817](https://github.com/ArcReel/ArcReel/issues/2817)
* **comfyui:** 节点规则登记海螺 H3 的首尾帧与参考图槽位 ([#2664](https://github.com/ArcReel/ArcReel/issues/2664)) ([ab714d9](https://github.com/ArcReel/ArcReel/commit/ab714d9821dd4f2819466d21977ecf141f194286))
* **custom-endpoint:** 声明式图片端点支持 base64 产物，可接入直接内联返回图片的供应商 ([a78fa2c](https://github.com/ArcReel/ArcReel/commit/a78fa2c515190d88d42a069891e363dcb955be55)), closes [#2884](https://github.com/ArcReel/ArcReel/issues/2884)
* **custom-endpoint:** 声明式图片端点支持图生图，可被图片编辑选用 ([e6709b9](https://github.com/ArcReel/ArcReel/commit/e6709b9ff26f0a5af1f8d765c1da584b435e2147)), closes [#2883](https://github.com/ArcReel/ArcReel/issues/2883)
* **custom-endpoint:** 声明式端点支持图片定义，文生图可按提交 + 轮询取 URL 出图 ([2b0003e](https://github.com/ArcReel/ArcReel/commit/2b0003e89f6d90ff801eea1bb1c5079cf75ebe90)), closes [#2882](https://github.com/ArcReel/ArcReel/issues/2882)
* **data-root:** Agent 读访问对数据根默认拒绝，数据根内不再逐项登记敏感条目 ([03c7688](https://github.com/ArcReel/ArcReel/commit/03c7688172e152cdc55f125466a878891571c93c)), closes [#2725](https://github.com/ArcReel/ArcReel/issues/2725)
* **data-root:** Docker 只挂一个数据卷，诊断信息列出数据根各类数据位置，文档对齐新布局 ([90ad8c8](https://github.com/ArcReel/ArcReel/commit/90ad8c86f8efbde5927000848596352459186d5d)), closes [#2726](https://github.com/ArcReel/ArcReel/issues/2726)
* **data-root:** 全局资产库改名为 global_assets/，升级时迁移目录与资产记录 ([4e83cbd](https://github.com/ArcReel/ArcReel/commit/4e83cbdd8381c5e8993dead5a0370983b001a067)), closes [#2720](https://github.com/ArcReel/ArcReel/issues/2720)
* **data-root:** 文件日志收进数据根，取消 ARCREEL_LOG_DIR ([714f4af](https://github.com/ArcReel/ArcReel/commit/714f4aff7cc7014df5db539dddf65b754c8e25ad)), closes [#2722](https://github.com/ArcReel/ArcReel/issues/2722)
* **data-root:** 项目收进 projects/，升级时自动搬迁项目与会话 ([5948f8a](https://github.com/ArcReel/ArcReel/commit/5948f8a37fc3d6a911ce249cbe75ad81a8393787)), closes [#2724](https://github.com/ArcReel/ArcReel/issues/2724)
* **drafts:** 待修复草稿 AI 修复，只改违约所在的条目，修复在后台排队执行 ([1cc1a0b](https://github.com/ArcReel/ArcReel/commit/1cc1a0b4e048be77af20ded3c959dc240437883b)), closes [#2859](https://github.com/ArcReel/ArcReel/issues/2859)
* **drafts:** 支持就地修复草稿并按条目呈现问题 ([0ebaf27](https://github.com/ArcReel/ArcReel/commit/0ebaf27dc117f144bace92e60b20b30965f9fad9)), closes [#2858](https://github.com/ArcReel/ArcReel/issues/2858)
* **endpoint-test:** 声明式图片定义可测试连接，结果区直接展示生成的图片 ([a763b01](https://github.com/ArcReel/ArcReel/commit/a763b01fa4111543c68457f42173cbb31636bcbc)), closes [#2885](https://github.com/ArcReel/ArcReel/issues/2885)
* **episodes:** 「分集」视图一键 AI 规划到结尾，批次按模型登记的最大输出长度推导 ([b4826bb](https://github.com/ArcReel/ArcReel/commit/b4826bb6e546c1de93edcb30a73965e09f7691f4)), closes [#2843](https://github.com/ArcReel/ArcReel/issues/2843)
* **episodes:** 「分集」视图与上传对话框取代「源文件」页 ([f8bc95f](https://github.com/ArcReel/ArcReel/commit/f8bc95f7d54ce643fbc1d0a3aae20a4fc60036c6)), closes [#2841](https://github.com/ArcReel/ArcReel/issues/2841)
* **episodes:** 从任一切出集重新规划，生成新的分集方案后再采纳或放弃 ([6b87fff](https://github.com/ArcReel/ArcReel/commit/6b87fff120a3ec018d9d75fff990c4df8e8787f4)), closes [#2846](https://github.com/ArcReel/ArcReel/issues/2846)
* **episodes:** 在 ArcReel 之外改过的源文件可在「分集」视图看到受影响集并确认更新，Agent 写源文改走服务命令 ([262421b](https://github.com/ArcReel/ArcReel/commit/262421b6d366af1f90fa01588202a16399442066)), closes [#2849](https://github.com/ArcReel/ArcReel/issues/2849)
* **episodes:** 在「分集」视图的原文上手工切分、拆分、移动分界、合并与清除之后的切分 ([ec9af55](https://github.com/ArcReel/ArcReel/commit/ec9af5562c29f6925e55e2a23cc311f98facf064)), closes [#2845](https://github.com/ArcReel/ArcReel/issues/2845)
* **episodes:** 整本源文的文件可插入、替换、编辑、删除与调序，只影响触及的集 ([ec3138f](https://github.com/ArcReel/ArcReel/commit/ec3138f4638f36bcb38acafaeb12d2a997031eb4)), closes [#2848](https://github.com/ArcReel/ArcReel/issues/2848)
* **episodes:** 空标题的集显示按播出位置派生的「第 N 集」，插集或调序后跟着变，标题可清空 ([76e1b02](https://github.com/ArcReel/ArcReel/commit/76e1b024fca87614f623550f71fe69511a9e00d9)), closes [#2892](https://github.com/ArcReel/ArcReel/issues/2892)
* **episodes:** 重新规划时左栏并排对比新旧分法，中途停止后可继续、采纳已完成的部分或放弃 ([3b9d5f8](https://github.com/ArcReel/ArcReel/commit/3b9d5f8f588d399915a62b0e1459dfadff495f8b)), closes [#2847](https://github.com/ArcReel/ArcReel/issues/2847)
* **episodes:** 集管理：新建、插入、删除、调序与规划未切分的原文 ([3b89b3f](https://github.com/ArcReel/ArcReel/commit/3b89b3f4db1be2b30425cada26f368d782249158)), closes [#2844](https://github.com/ArcReel/ArcReel/issues/2844)
* **episode:** 剧本源按下一集开头分集并展示每集首尾原文 ([88d5ba0](https://github.com/ArcReel/ArcReel/commit/88d5ba0c56aaf4f1f0afef8cc513a931f820ae0e)), closes [#2367](https://github.com/ArcReel/ArcReel/issues/2367)
* **episode:** 集以标题和位置认，集 ID 与播出顺序分离 ([7623b27](https://github.com/ArcReel/ArcReel/commit/7623b27bb167259c35660f7e5853b614dbfc6dd4)), closes [#2839](https://github.com/ArcReel/ArcReel/issues/2839)
* **episode:** 集原文与整本源文文件由项目显式登记 ([da8a7ac](https://github.com/ArcReel/ArcReel/commit/da8a7ac7f4a7595e351e1c114d0ea2cfef4b3c6f)), closes [#2840](https://github.com/ArcReel/ArcReel/issues/2840)
* **grid:** 宫格执行侧参考图集改取生成输入，删除 6 张硬上限 ([5765850](https://github.com/ArcReel/ArcReel/commit/5765850f1f76739f39350b7a000e6f6e758a53dd)), closes [#2685](https://github.com/ArcReel/ArcReel/issues/2685)
* **market:** 市场浏览页按媒体类型筛选，条目卡片显示图片 / 视频标签 ([e308190](https://github.com/ArcReel/ArcReel/commit/e3081904d7af7b08bf00317c91f868241f282810)), closes [#2886](https://github.com/ArcReel/ArcReel/issues/2886)
* **project:** 固定项目旁白交付方式与配音配置 ([8e805f9](https://github.com/ArcReel/ArcReel/commit/8e805f9677f696b6666b49655db400d5e973e467)), closes [#2802](https://github.com/ArcReel/ArcReel/issues/2802)
* **script-plan:** AI 规划脚本时识别本集新增资产，内容确认时登记，资产支持别名 ([c157d60](https://github.com/ArcReel/ArcReel/commit/c157d60464027c724b916b429cd0bdbe2abd4a6d)), closes [#2856](https://github.com/ArcReel/ArcReel/issues/2856)
* **script-plan:** 集页一键 AI 规划脚本，重新规划前说明将替换的内容 ([dc6e27f](https://github.com/ArcReel/ArcReel/commit/dc6e27f1f0e563af79c69556e0bb8f06399595b0)), closes [#2855](https://github.com/ArcReel/ArcReel/issues/2855)
* **script-review:** 内容确认页可改时长、引用、章节切分点与说话人，确认时拒绝落不到资产上的引用 ([52b8b1a](https://github.com/ArcReel/ArcReel/commit/52b8b1ae5c9e7689f50eb202f046430b193dc29f)), closes [#2857](https://github.com/ArcReel/ArcReel/issues/2857)
* **script:** 手写一集——从空白开始与时间线新增，新增条目统一取号且不继承旧产物 ([56d3d61](https://github.com/ArcReel/ArcReel/commit/56d3d612c40c40e69cc5c310b1d28cc91be371b1)), closes [#2854](https://github.com/ArcReel/ArcReel/issues/2854)
* **source-kind:** 源文件类型随源文件记录，剧情演绎按每份原文的类型规划 ([ca8e477](https://github.com/ArcReel/ArcReel/commit/ca8e4773de94162bc19bc82ba02cfa23044b65c4)), closes [#2842](https://github.com/ArcReel/ArcReel/issues/2842)
* **speech:** 字幕按句末标点切条并按阅读单位分配时长 ([31ae7f2](https://github.com/ArcReel/ArcReel/commit/31ae7f286bcc6a6bd000283549efdff7d424bf1e)), closes [#2801](https://github.com/ArcReel/ArcReel/issues/2801)
* **storyboard:** 新增生成输入 module，分镜图的执行、时效判定与预览共用一份参考图装配 ([0f177ca](https://github.com/ArcReel/ArcReel/commit/0f177cafd71b6f1c0caae8dade5984b28310d9c2)), closes [#2683](https://github.com/ArcReel/ArcReel/issues/2683)
* **timeline:** 全模式拖拽改序、章节切分点开关与宫格结构操作 ([faf3ce3](https://github.com/ArcReel/ArcReel/commit/faf3ce3681e94c6c7ce456eeb431a459e3454504)), closes [#2862](https://github.com/ArcReel/ArcReel/issues/2862)
* **timeline:** 批量生成本集缺失的分镜图与分镜视频 ([d13f8d4](https://github.com/ArcReel/ArcReel/commit/d13f8d4084484c2433d126dfa48ef7a78d36e569)), closes [#2863](https://github.com/ArcReel/ArcReel/issues/2863)
* **workflow:** 「剪辑」行就地剪辑，一集完成以剪辑时间线为准 ([d817583](https://github.com/ArcReel/ArcReel/commit/d81758346e5779334958827a2cd70c5335d163d1)), closes [#2853](https://github.com/ArcReel/ArcReel/issues/2853)
* **workflow:** 制作进度面板改为步骤清单，下一步就地可点 ([d18845b](https://github.com/ArcReel/ArcReel/commit/d18845b7f5c746e4185ec8a9ae2fe71d099382cd)), closes [#2852](https://github.com/ArcReel/ArcReel/issues/2852)
* **workflow:** 顶栏状态条取代项目阶段，迁移失败可在顶栏直接重试 ([c110d32](https://github.com/ArcReel/ArcReel/commit/c110d32aaccabe0a9543acf7e14892647fc18434)), closes [#2851](https://github.com/ArcReel/ArcReel/issues/2851)
* 一键编写提示词，默认补缺、显式重写先确认覆盖 ([fcbaac7](https://github.com/ArcReel/ArcReel/commit/fcbaac7bf9bd4d11438a3dab9084cd434637221f)), closes [#2860](https://github.com/ArcReel/ArcReel/issues/2860)
* **出片入口:** 在剪辑视图内出片，顶栏「导出」降级为「导出项目」 ([dcea8ff](https://github.com/ArcReel/ArcReel/commit/dcea8ff54cecad6fa1a9bf55689c3cc3d3946f1e)), closes [#2814](https://github.com/ArcReel/ArcReel/issues/2814)
* **剪映导出:** 支持 pyJianYingDraft 0.3 草稿生成 ([3d25a09](https://github.com/ArcReel/ArcReel/commit/3d25a093238473bc60bc572f0b974565901f8aa6)), closes [#1931](https://github.com/ArcReel/ArcReel/issues/1931)
* **剪映草稿:** 从剪辑时间线导出并登记可重复下载的草稿 ([0d8a452](https://github.com/ArcReel/ArcReel/commit/0d8a4521c23900eaa42f9c8e55d37f5ef08093a2)), closes [#2807](https://github.com/ArcReel/ArcReel/issues/2807)
* **剪辑:** 剪辑时间线管理——复制、改名、修订历史、回滚与删除 ([4388094](https://github.com/ArcReel/ArcReel/commit/4388094bb383b5ef74bef998e4a7cd7f0390ec5e)), closes [#2813](https://github.com/ArcReel/ArcReel/issues/2813)
* **剪辑:** 批量编辑剪辑时间线并支持乐观并发 ([2d5bd86](https://github.com/ArcReel/ArcReel/commit/2d5bd869c40fbff1a0de6e37f6ccad9d082d5993)), closes [#2805](https://github.com/ArcReel/ArcReel/issues/2805)
* **剪辑:** 按脚本机械新建并读取剪辑时间线 ([a78c86f](https://github.com/ArcReel/ArcReel/commit/a78c86f3d704c855a8763513634f751ec90de18b)), closes [#2804](https://github.com/ArcReel/ArcReel/issues/2804)
* **剪辑:** 新增 edit-video skill，删除 compose-video ([52ce098](https://github.com/ArcReel/ArcReel/commit/52ce0985cc97328a48865638227a2ef70accccde)), closes [#2808](https://github.com/ArcReel/ArcReel/issues/2808)
* **剪辑:** 旁白可改挂到指定片段，读取结果报告缺配音、旁白越界与原声相撞 ([08fa70f](https://github.com/ArcReel/ArcReel/commit/08fa70fb03d147f0dbba8ea49405fb61a497a0b7)), closes [#2812](https://github.com/ArcReel/ArcReel/issues/2812)
* **剪辑视图:** 补齐旁白、字幕、BGM 轨，播放按全局时钟同步音频并处理缓冲与自动播放 ([5561823](https://github.com/ArcReel/ArcReel/commit/5561823da8a2aec452eaec52da1a372121a94f91)), closes [#2811](https://github.com/ArcReel/ArcReel/issues/2811)
* **剪辑视图:** 集页新增只读剪辑视图，视频轨按剪辑时间线实时拼接播放 ([f52f9c2](https://github.com/ArcReel/ArcReel/commit/f52f9c2885505d47d897314732594eeb287f6819)), closes [#2810](https://github.com/ArcReel/ArcReel/issues/2810)
* **剪辑:** 首轮由只读审片子智能体全量看素材，一轮结束交付改动总结、跳转链接与勾选清单，视频生成可先预检报价 ([05ad9ab](https://github.com/ArcReel/ArcReel/commit/05ad9abe23ccdd29ac1ca8ba95ec7636bbb259f9)), closes [#2822](https://github.com/ArcReel/ArcReel/issues/2822)
* **参考生视频:** 逐单元定桶以服务端可用参考图为准 ([d92a4db](https://github.com/ArcReel/ArcReel/commit/d92a4dbff972e77ca2a6a615389f42f0d468fe94)), closes [#2697](https://github.com/ArcReel/ArcReel/issues/2697)
* **媒体:** 随包 ffmpeg 与不依赖 ffprobe 的媒体探测 ([7e228fd](https://github.com/ArcReel/ArcReel/commit/7e228fdcf0a4e5bb8e9a20830585565a45c9c0d8)), closes [#2799](https://github.com/ArcReel/ArcReel/issues/2799) [#2666](https://github.com/ArcReel/ArcReel/issues/2666)
* **宫格:** 多宫格分镜改为先审阅再切分落格，Web 与 Agent 生成规则统一 ([#2712](https://github.com/ArcReel/ArcReel/issues/2712)) ([d908fb8](https://github.com/ArcReel/ArcReel/commit/d908fb8497625bb3dd5717358230ce91ff2895af))
* **工作流:** 去掉「旁白交付」一步，「导出」改为「剪辑」 ([349d567](https://github.com/ArcReel/ArcReel/commit/349d56713b05c99413b5cb6da3f0aad1d682c5b1)), closes [#2809](https://github.com/ArcReel/ArcReel/issues/2809)
* **市场:** 展示官方条目安装量和评分并支持关闭官方服务 ([8e92bb4](https://github.com/ArcReel/ArcReel/commit/8e92bb45b20c9baf03e525f7fc6c904275e12cbc))
* **市场:** 支持分享声明式和 ComfyUI 端点到官方市场 ([8285022](https://github.com/ArcReel/ArcReel/commit/828502274997c41f06f02078bc63b6b6f68c1a42))
* **成片:** 在本地 render 车道把剪辑时间线渲染为成片 ([34e076d](https://github.com/ArcReel/ArcReel/commit/34e076d6058f27314f12e68ad66acdc930f066e2)), closes [#2806](https://github.com/ArcReel/ArcReel/issues/2806)
* **旁白与字幕:** 成片可带旁白与烧入字幕，剪映草稿按需增加旁白轨与字幕轨 ([c5efe0d](https://github.com/ArcReel/ArcReel/commit/c5efe0d89256830c2befd11d68a9e5fbcef97d18)), closes [#2816](https://github.com/ArcReel/ArcReel/issues/2816)
* **看素材:** Agent 可用 inspect_video_units 看视频单元的联系表 ([a71711f](https://github.com/ArcReel/ArcReel/commit/a71711f4138d03989a8892e335d4249627faadea)), closes [#2819](https://github.com/ArcReel/ArcReel/issues/2819)
* **看素材:** 联系表附上黑屏、卡帧与镜头切换点信号，抽帧保证每个镜头至少一帧 ([ac3669b](https://github.com/ArcReel/ArcReel/commit/ac3669ba7857cc82322c706f2e8612269c96ac9a)), closes [#2820](https://github.com/ArcReel/ArcReel/issues/2820)
* **视频时长:** 按任务桶判定端点固定并统一画布取数 ([986ad33](https://github.com/ArcReel/ArcReel/commit/986ad3312ea41a0a5d758b0e6f70f5a70a4fc63a)), closes [#2694](https://github.com/ArcReel/ArcReel/issues/2694)
* 补齐脚本覆盖丢失清单并确认概述重新生成 ([4f21cf4](https://github.com/ArcReel/ArcReel/commit/4f21cf40addf2896f68a6c52b297cc2c368e090f)), closes [#2867](https://github.com/ArcReel/ArcReel/issues/2867)
* **跳到这里看:** 对话里的应用内链接直达剪辑视图与单元预览，并定位到时间点 ([a32062a](https://github.com/ArcReel/ArcReel/commit/a32062afd69c6cb83958f30c84cca18138dbcc00)), closes [#2821](https://github.com/ArcReel/ArcReel/issues/2821)
* **转场:** 成片与剪映草稿渲染剪辑时间线上的转场 ([4023df8](https://github.com/ArcReel/ArcReel/commit/4023df854decd617b41fdaabdd348c4ab4641251)), closes [#2815](https://github.com/ArcReel/ArcReel/issues/2815)
* **项目设置:** 按视频用途设置分辨率并提示失效候选模型 ([81e9051](https://github.com/ArcReel/ArcReel/commit/81e905125fcdd30ee923dfbaf7de0019cf217926)), closes [#2696](https://github.com/ArcReel/ArcReel/issues/2696)


### 🐛 Bug 修复

* **afk:** 账本无法解析时拒绝追加，不再当作未关闭放行 ([72b3265](https://github.com/ArcReel/ArcReel/commit/72b3265285880fd3e92baa23ee5eeff507732e1f))
* **Agent 工具集:** stage 集成修复——对齐数据根分层后的测试夹具，两宿主共用缺省工具协作者 ([0d9d30f](https://github.com/ArcReel/ArcReel/commit/0d9d30fc35550e50d7c98a076766b1a99252af6e)), closes [#2702](https://github.com/ArcReel/ArcReel/issues/2702) [#2710](https://github.com/ArcReel/ArcReel/issues/2710)
* **Agent 权限:** Windows 回退下不再允许经 Bash 运行 ffmpeg 与 ffprobe ([10079f0](https://github.com/ArcReel/ArcReel/commit/10079f0e5f43eb0a6d192062744d3c1410715411)), closes [#2908](https://github.com/ArcReel/ArcReel/issues/2908)
* **assistant:** transcode oversized historical attachments on rewrite ([#2900](https://github.com/ArcReel/ArcReel/issues/2900)) ([d6246b3](https://github.com/ArcReel/ArcReel/commit/d6246b313e6a5ef30acd58b334aa9ebb5ddb2158))
* **billing:** 助手会话用量补录中途被取消时，用量记录照常落为终态并保留已报费用 ([1b90415](https://github.com/ArcReel/ArcReel/commit/1b90415f664ff63631e3d2002bfa6c6ff6d5d932))
* **billing:** 模型调用刚发起就被取消时，用量记录立即标为已取消，不再等到下次启动才收口 ([ec2fc54](https://github.com/ArcReel/ArcReel/commit/ec2fc54300dd31dc13bb133d9746204b95d43050)), closes [#2941](https://github.com/ArcReel/ArcReel/issues/2941)
* **config:** 为 Gemini 3.1 Flash Lite 与 Qwen3.6 Plus / Flash 声明图片理解能力 ([#2787](https://github.com/ArcReel/ArcReel/issues/2787)) ([b5fcece](https://github.com/ArcReel/ArcReel/commit/b5fcece9af8fbaea6fb4c33e259ea5fb97b46536))
* **config:** 无参考图单元的时长档位改用 i2v 桶模型解析 ([569fd0e](https://github.com/ArcReel/ArcReel/commit/569fd0e1e539b25c17653a8d351a562f2a0118c4)), closes [#2305](https://github.com/ArcReel/ArcReel/issues/2305)
* **config:** 无参考图档位在未存分辨率时按供应商兜底档位求值 ([3507e59](https://github.com/ArcReel/ArcReel/commit/3507e5940a95d9e4f782caadda6d4d8b8f84a70c))
* **custom-endpoint:** remove rejected duration_seconds variable ([#2928](https://github.com/ArcReel/ArcReel/issues/2928)) ([3825c0a](https://github.com/ArcReel/ArcReel/commit/3825c0ae9bc40d9399911342b6bd225f90fd5903))
* **data-root:** stage 集成修复——合并主线后的测试布局、中断交换项目的会话改键与升级文档 ([44cc47c](https://github.com/ArcReel/ArcReel/commit/44cc47c200368a268cb36f1635e4ac613450d381)), closes [#2720](https://github.com/ArcReel/ArcReel/issues/2720) [#2721](https://github.com/ArcReel/ArcReel/issues/2721) [#2722](https://github.com/ArcReel/ArcReel/issues/2722) [#2723](https://github.com/ArcReel/ArcReel/issues/2723) [#2724](https://github.com/ArcReel/ArcReel/issues/2724) [#2725](https://github.com/ArcReel/ArcReel/issues/2725) [#2726](https://github.com/ArcReel/ArcReel/issues/2726)
* **data-root:** stage 集成修复——守卫取参统一、迁移越界保护与旧项目迁移脚本枚举 ([59b7e13](https://github.com/ArcReel/ArcReel/commit/59b7e138e6f1a729573dc559079d903155563120)), closes [#2716](https://github.com/ArcReel/ArcReel/issues/2716) [#2717](https://github.com/ArcReel/ArcReel/issues/2717) [#2718](https://github.com/ArcReel/ArcReel/issues/2718) [#2719](https://github.com/ArcReel/ArcReel/issues/2719)
* **data-root:** Vertex 凭证收进数据根，升级后已有凭证照常可用 ([cc1fa74](https://github.com/ArcReel/ArcReel/commit/cc1fa742ceae3a466c056520c33d628f1549a364)), closes [#2723](https://github.com/ArcReel/ArcReel/issues/2723)
* **data-root:** 搬移数据目录后任务、费用记录和 Vertex 凭证仍可用 ([82d57d1](https://github.com/ArcReel/ArcReel/commit/82d57d182c5ef54b01cc9ae0f6f9418b7218c96a)), closes [#2719](https://github.com/ArcReel/ArcReel/issues/2719)
* **data-root:** 数据库、用户记忆与运行时状态改用无前缀位置 ([2964330](https://github.com/ArcReel/ArcReel/commit/2964330aad829d2d9f73dd147e9751a00914dc4a)), closes [#2721](https://github.com/ArcReel/ArcReel/issues/2721)
* **data-root:** 项目只由统一判定认定，数据根里的杂目录不再是项目 ([66bd44a](https://github.com/ArcReel/ArcReel/commit/66bd44aca215f658cc1d5e3bdf5c3b4f0f8db19c)), closes [#2717](https://github.com/ArcReel/ArcReel/issues/2717)
* **episodes:** 与下一集合并时确认清单写明将并入的未切分原文 ([069241c](https://github.com/ArcReel/ArcReel/commit/069241c4b14293f0bce36b081a29f2f56664a9dd)), closes [#2894](https://github.com/ArcReel/ArcReel/issues/2894)
* **episodes:** 集原文来源按账本判定，手工切分拦在途任务，路径归一与高水位不误认资产 ([1189226](https://github.com/ArcReel/ArcReel/commit/1189226f78785c62fe51fb8296766cff3d0ee7f5)), closes [#2888](https://github.com/ArcReel/ArcReel/issues/2888)
* **frontend:** 参考生视频画布对尚未生成的视频单元不再空白 ([#2651](https://github.com/ArcReel/ArcReel/issues/2651)) ([990ad5f](https://github.com/ArcReel/ArcReel/commit/990ad5fceefe1e3403534647bc4b1ed5cdf1eea2))
* **generation-input:** 修复资产预览异常并统一引用依据名称 ([c004a7f](https://github.com/ArcReel/ArcReel/commit/c004a7f07f42115e64fe6471420853ddf005fe24)), closes [#2680](https://github.com/ArcReel/ArcReel/issues/2680)
* **grid:** retain prior storyboard when replacement fails ([#2877](https://github.com/ArcReel/ArcReel/issues/2877)) ([8f71049](https://github.com/ArcReel/ArcReel/commit/8f7104956c6c1d507dad981fe5804fc75d3f01fd))
* Grok 结构化生成与概述生成被截断时给出截断出路而不是校验错误或 500 ([e6faca5](https://github.com/ArcReel/ArcReel/commit/e6faca50a5e61c2b474f2015f68becfe2c865cc4)), closes [#2938](https://github.com/ArcReel/ArcReel/issues/2938)
* **integration-fix:** 补齐分镜迁移报告与失败缺口渲染 ([d9cb714](https://github.com/ArcReel/ArcReel/commit/d9cb7143ca36f3922694faff0ef422b00fd9d491)), closes [#2680](https://github.com/ArcReel/ArcReel/issues/2680)
* **routes:** 按项目名寻址的路由统一校验项目名，删除失败提示带出原因 ([e6e60d0](https://github.com/ArcReel/ArcReel/commit/e6e60d0caff7a502d452a4b7219e264fff6a4a1b)), closes [#2718](https://github.com/ArcReel/ArcReel/issues/2718)
* **script-plan:** 从空白开始的集可直接 AI 规划脚本，无确认指纹的规划一律待确认，确认页规划失败有提示 ([45403c3](https://github.com/ArcReel/ArcReel/commit/45403c38fe71ece414d495d40321d4991bbb0ecb)), closes [#2889](https://github.com/ArcReel/ArcReel/issues/2889)
* stage 集成修复——edit-video 补上首轮补齐旁白配音与带旁白版本阻断口径，Agent 工具描述补缺字警告，BGM 缺失的出片拒绝与读取结果同形 ([d28c065](https://github.com/ArcReel/ArcReel/commit/d28c065d889f1c539e86a2d4f37a2ac2ebe67432))
* stage 集成修复——停止分集规划不再落空，手工切分不抢按键，内容确认页容错 Agent 改坏的新增资产 ([b0bc1bb](https://github.com/ArcReel/ArcReel/commit/b0bc1bb7d75945872cad4eea321966a04026d4ed))
* stage 集成修复——剪辑入口与「剪辑」行共用一套行为，剪辑视图按集名与集内 ID 称呼，并处理 PR 审查意见 ([0af5ff6](https://github.com/ArcReel/ArcReel/commit/0af5ff6a8ca047a464b666ec2017a6b60ae7a51e))
* stage 集成修复——复核界面文案与准入拒绝原因，补齐并行 issue 间的接缝与并发边界 ([99e168a](https://github.com/ArcReel/ArcReel/commit/99e168ab11f25d3c6b0566df4e8cc7e6ea705821))
* stage 集成修复——外部改动快照不被覆盖，重新规划留底旧拆分集原文，截断与规划失败给出路，删除缺失源文件不留悬空集 ([04f9e3b](https://github.com/ArcReel/ArcReel/commit/04f9e3bf3596f84fc5aec904edd8490368d3d92a))
* stage 集成修复——源文登记失败可回滚，补齐分集视图、顶栏与集页之间的接缝 ([d108650](https://github.com/ArcReel/ArcReel/commit/d108650fd0e5c178e88686a593ba6446a2ea1d71))
* stage 集成修复——用户文档补上声明式图片端点与市场媒体类型筛选，图片产物没能取回时提示重新生成 ([95d4f41](https://github.com/ArcReel/ArcReel/commit/95d4f413e1fc4b82c0e485cc04e02ed9bceb31ed))
* **stage-1:** 收敛审查循环——参考图读取不阻塞事件循环、缺比例旧项目补迁移链覆盖 ([47d0bc3](https://github.com/ArcReel/ArcReel/commit/47d0bc3d7b4c0c42fe372c81baa16c8fd60e8841)), closes [#2681](https://github.com/ArcReel/ArcReel/issues/2681) [#2682](https://github.com/ArcReel/ArcReel/issues/2682)
* **stage-1:** 收敛审查循环——英文场景标题首句不再截成缩写、版本查询失败用例按现测行为命名 ([9aa1e2c](https://github.com/ArcReel/ArcReel/commit/9aa1e2c63ff9d0b81fe84b9fead4fd947a3f58a6)), closes [#2367](https://github.com/ArcReel/ArcReel/issues/2367) [#2640](https://github.com/ArcReel/ArcReel/issues/2640)
* **task:** 区分进程打断与用户取消的任务记录 ([6676f10](https://github.com/ArcReel/ArcReel/commit/6676f109dd7e2efc7fdc204fa102841f4b51cce5)), closes [#2626](https://github.com/ArcReel/ArcReel/issues/2626)
* **text-tasks:** 脚本规划、提示词编写与 AI 修复的输出被截断时，同样给出登记最大输出长度或换模型的出路 ([d32dc05](https://github.com/ArcReel/ArcReel/commit/d32dc058084ae354d9854cee0eb1dbc4e1b8a764)), closes [#2893](https://github.com/ArcReel/ArcReel/issues/2893)
* **ui:** 对话框打开时焦点立即落入对话框，不再偶发停留在下层页面 ([9d27162](https://github.com/ArcReel/ArcReel/commit/9d2716200da9b06ccbb962729475b2a5bba25133)), closes [#2933](https://github.com/ArcReel/ArcReel/issues/2933)
* **workflow:** 一集完成只看视频齐全与剪辑时间线，顶栏、项目卡与「继续第 N 集」口径一致 ([28a1fa4](https://github.com/ArcReel/ArcReel/commit/28a1fa4bccd62ee12876b799972c8e4c4526507d)), closes [#2891](https://github.com/ArcReel/ArcReel/issues/2891)
* **workspace:** 商品、衍生、台词、集信息与项目设置的改动实时推送到界面 ([#2701](https://github.com/ArcReel/ArcReel/issues/2701)) ([c971f5e](https://github.com/ArcReel/ArcReel/commit/c971f5ec53bc471c8d8a8113e6a98f7cf6413449))
* 内容确认与广告整份生成不再用模型标题覆盖集标题 ([20c7b0e](https://github.com/ArcReel/ArcReel/commit/20c7b0e84c390f2d8355dd9e0c6e135b0eb1fc6a)), closes [#2936](https://github.com/ArcReel/ArcReel/issues/2936)
* 分集规划与 AI 修复的失败提示如实且三语可读，步骤清单视频行不再显示原始码 ([31cea5f](https://github.com/ArcReel/ArcReel/commit/31cea5facba071c941c93dbab3bba603bb3a629d)), closes [#2890](https://github.com/ArcReel/ArcReel/issues/2890)
* 删除项目后，同名新建或导入的项目不再沿用旧项目的任务、用量与会话 ([6ccdccc](https://github.com/ArcReel/ArcReel/commit/6ccdccce7caefb2ddf1ae2f91dbc0d2932400f86)), closes [#2937](https://github.com/ArcReel/ArcReel/issues/2937)
* 删除项目时仍在执行的任务不再把产物写进同名的新项目 ([3eea4ff](https://github.com/ArcReel/ArcReel/commit/3eea4ffc5c2e4f2855faed446850afcc4c47e4ac)), closes [#2943](https://github.com/ArcReel/ArcReel/issues/2943)
* **剧本规划:** 统一无参考图时长档位并阻止无效确认 ([53e80d5](https://github.com/ArcReel/ArcReel/commit/53e80d59205800572d544799324863fb54fa384e)), closes [#2693](https://github.com/ArcReel/ArcReel/issues/2693)
* **剪辑:** stage 集成修复——成片与剪映草稿共用渲染口径，补齐并发、登记与工作流边界 ([7059035](https://github.com/ArcReel/ArcReel/commit/7059035686445706b953cb5d2541a8a2c6ba1c4f)), closes [#2804](https://github.com/ArcReel/ArcReel/issues/2804) [#2805](https://github.com/ArcReel/ArcReel/issues/2805) [#2806](https://github.com/ArcReel/ArcReel/issues/2806) [#2807](https://github.com/ArcReel/ArcReel/issues/2807) [#2808](https://github.com/ArcReel/ArcReel/issues/2808) [#2809](https://github.com/ArcReel/ArcReel/issues/2809)
* **剪辑:** stage 集成修复——旁白配音按项目快照判时效，升级前只读预检 ([75424b2](https://github.com/ArcReel/ArcReel/commit/75424b2197fbad076513b5043f0e90564cfe877f)), closes [#2798](https://github.com/ArcReel/ArcReel/issues/2798) [#2799](https://github.com/ArcReel/ArcReel/issues/2799) [#2801](https://github.com/ArcReel/ArcReel/issues/2801) [#2802](https://github.com/ArcReel/ArcReel/issues/2802)
* **剪辑:** 原声相撞只报给带旁白版本，成片混音限幅不削波，BGM 缺失不再显示无效的定位按钮，取消下载单元素材包时清理临时文件 ([6f3401a](https://github.com/ArcReel/ArcReel/commit/6f3401a4ccb49f12bcaa5afd45321f1c51ba9928)), closes [#2930](https://github.com/ArcReel/ArcReel/issues/2930)
* **剪辑:** 后期配音项目的剪辑视图旁白轨不再按缺配音处理 ([82948bc](https://github.com/ArcReel/ArcReel/commit/82948bc2bf7a5770433b78006e5d893424492119)), closes [#2910](https://github.com/ArcReel/ArcReel/issues/2910)
* **剪辑:** 越南语「剪辑时间线」统一为 dòng thời gian dựng，作者行与出片对话框一分钟内显示「刚刚」 ([8c5a629](https://github.com/ArcReel/ArcReel/commit/8c5a629363c72383161986cc4e113002cb0140c2)), closes [#2909](https://github.com/ArcReel/ArcReel/issues/2909)
* **剪辑:** 预览原声与成片口径一致，生成时关闭原声的单元在剪辑视图里静音 ([a14e014](https://github.com/ArcReel/ArcReel/commit/a14e01492ed48d00e640914e616f5f57785d8069)), closes [#2905](https://github.com/ArcReel/ArcReel/issues/2905)
* **参考生视频:** Web 与 Agent 对同一单元各发一次只排一个任务 ([b5d147c](https://github.com/ArcReel/ArcReel/commit/b5d147ce47d18fa0b467e4b9bee5155782ae71cd)), closes [#2934](https://github.com/ArcReel/ArcReel/issues/2934)
* **参考生视频:** 参考路线改读视频请求事实，未设分辨率不再下发兜底档位 ([088e32d](https://github.com/ArcReel/ArcReel/commit/088e32d5248a85cf4af41d03b104f1e568482c35)), closes [#2691](https://github.com/ArcReel/ArcReel/issues/2691)
* **参考生视频:** 报价、复用摘要与规划闸门按可用参考图定桶 ([6a1c3bd](https://github.com/ArcReel/ArcReel/commit/6a1c3bd7cfff46e0701021f2163be9650a59729a)), closes [#2733](https://github.com/ArcReel/ArcReel/issues/2733)
* **参考生视频:** 新建单元与导入按可用参考图定档，能力查询只读剧本并保留问题码 ([b1ffa1d](https://github.com/ArcReel/ArcReel/commit/b1ffa1d0a350cf51412cadbb0c9b520edfb862cc))
* **大厅:** 「已完成」与项目顶栏同一口径，「需要处理」改为「待修复」，去掉从不显示的「N 项需要更新」 ([c7ffd6b](https://github.com/ArcReel/ArcReel/commit/c7ffd6bc20392473c8ff9df6ab984b81215210d4)), closes [#2939](https://github.com/ArcReel/ArcReel/issues/2939)
* **大厅:** 重建过脚本规划的集做完后算完成，卡片标签统一为「待修复」 ([7745951](https://github.com/ArcReel/ArcReel/commit/77459511516e2ee75b115bc8e206a9f63535de49)), closes [#2944](https://github.com/ArcReel/ArcReel/issues/2944)
* 导入时覆盖现有项目等同于删除后导入，旧任务、用量、会话与记忆不再沿用 ([#2948](https://github.com/ArcReel/ArcReel/issues/2948)) ([32fc066](https://github.com/ArcReel/ArcReel/commit/32fc066783279708826ae015835bacacef4537b4)), closes [#2947](https://github.com/ArcReel/ArcReel/issues/2947)
* **市场:** 子包代码指针改为可导航的仓库路径 ([07d84da](https://github.com/ArcReel/ArcReel/commit/07d84da627d758ff1ca16df5f673669594e8eeb3))
* **市场:** 官方服务接入与分享提交的健壮性修正 ([4b277b4](https://github.com/ArcReel/ArcReel/commit/4b277b4cd1599a1e1b707a1e9780f2c6253f7257))
* **归档:** 仅当前版本导出按全部资源类型裁剪，不再带出孤儿快照或留下悬空版本记录 ([#2749](https://github.com/ArcReel/ArcReel/issues/2749)) ([29c778f](https://github.com/ArcReel/ArcReel/commit/29c778f0b914f5714426e2476317da1c541c5e4c)), closes [#2747](https://github.com/ArcReel/ArcReel/issues/2747)
* 按图片供应商上限裁剪参考图并提示用户 ([e95f37d](https://github.com/ArcReel/ArcReel/commit/e95f37dbd3de6d39ed0f8a992135604c988f2219)), closes [#2681](https://github.com/ArcReel/ArcReel/issues/2681)
* **看素材:** inspect_video_units 如实上报每单元实际帧数，描述说明预算与抬升规则 ([0165b11](https://github.com/ArcReel/ArcReel/commit/0165b113d96c30c51fb3233ff24fea6cbe953ccd)), closes [#2907](https://github.com/ArcReel/ArcReel/issues/2907)
* **视频生成:** 保持请求事实一致并保留配置失败原因 ([d42226d](https://github.com/ArcReel/ArcReel/commit/d42226d5c4fd6f8fef4d9dd312171cc0227220a8))
* **视频生成:** 分镜图生视频按集生成时复用选中的手动上传，不再付费重生 ([#2740](https://github.com/ArcReel/ArcReel/issues/2740)) ([7e994e5](https://github.com/ArcReel/ArcReel/commit/7e994e5f6b67b3ae1c1c6c6d40a24159c3932941)), closes [#2739](https://github.com/ArcReel/ArcReel/issues/2739)
* **视频生成:** 统一音轨报价并阻止无法静音的请求 ([70e1db9](https://github.com/ArcReel/ArcReel/commit/70e1db9280d223a342981daef578aca2f9a700e3)), closes [#2695](https://github.com/ArcReel/ArcReel/issues/2695)
* **视频生成:** 阻断无法解析的请求并逐目标报告问题 ([7f3dfa1](https://github.com/ArcReel/ArcReel/commit/7f3dfa14cc116cc071cdc5cb0fef9fa92697fe1d)), closes [#2698](https://github.com/ArcReel/ArcReel/issues/2698)
* **视频:** 续跑不再误判任务过期，内置供应商请求统一经出站目的地校验 ([#2699](https://github.com/ArcReel/ArcReel/issues/2699)) ([3ff6127](https://github.com/ArcReel/ArcReel/commit/3ff6127ff13ce700fe35f6287e7dc54c6c80575f))
* **视频请求事实:** 对齐分镜预检报价与执行请求 ([1fe8d2f](https://github.com/ArcReel/ArcReel/commit/1fe8d2f69df0feeb21e21329024cc5b737754c82)), closes [#2690](https://github.com/ArcReel/ArcReel/issues/2690)
* **费用:** Veo 未设分辨率时按 720p 计价，费用预估与用量记录不再按 1080p 偏高 ([#2741](https://github.com/ArcReel/ArcReel/issues/2741)) ([39fe761](https://github.com/ArcReel/ArcReel/commit/39fe7611e4f176937024c124213b5b72d7eabcc0)), closes [#2689](https://github.com/ArcReel/ArcReel/issues/2689)
* **费用估算:** 视频报价按请求分辨率与实际扣费同源计价 ([0f8a4e1](https://github.com/ArcReel/ArcReel/commit/0f8a4e1fa8881b44c3c9f332e618b34410a70b8e)), closes [#2692](https://github.com/ArcReel/ArcReel/issues/2692)
* **资产:** 上传的资产图即成品，描述为空也立即认领，改描述与画风不再判旧 ([#2744](https://github.com/ArcReel/ArcReel/issues/2744)) ([5a6152a](https://github.com/ArcReel/ArcReel/commit/5a6152a65b01b5bb8a37e46a7d7f2cd886f10058)), closes [#2743](https://github.com/ArcReel/ArcReel/issues/2743)
* **资产库:** 从资产库应用到项目的资产图与衍生资产图即成品，认领与时效不再依赖描述和画风 ([#2754](https://github.com/ArcReel/ArcReel/issues/2754)) ([39fd2ea](https://github.com/ArcReel/ArcReel/commit/39fd2ead87f211ed46c022c70f1fccc097ecd861)), closes [#2746](https://github.com/ArcReel/ArcReel/issues/2746)
* **资产:** 描述只在生成资产图时必需，描述为空不再阻断归档导入、工作流与 Agent 写资产 ([#2753](https://github.com/ArcReel/ArcReel/issues/2753)) ([317a7d0](https://github.com/ArcReel/ArcReel/commit/317a7d0da81e69b42c0210b28fcf6da9a68af08b)), closes [#2745](https://github.com/ArcReel/ArcReel/issues/2745)
* **资产:** 改名或合并资产后已确认的集保持已确认，待确认规划里的并入目标随之改写 ([701097f](https://github.com/ArcReel/ArcReel/commit/701097f41dc468b1789565ea40cb2b3080822fe1)), closes [#2935](https://github.com/ArcReel/ArcReel/issues/2935)
* **链接:** 「跳到这里看」指向其他项目的单元时只跳转，不再按当前项目的生成模式聚焦与起播 ([9f77bc2](https://github.com/ArcReel/ArcReel/commit/9f77bc2d7be7c993010634878589b51484fee71a)), closes [#2906](https://github.com/ArcReel/ArcReel/issues/2906)


### ♻️ 重构

* **Agent 工具集:** 删除旧内嵌工具路径，Agent 工具只由声明定义并经两个薄 adapter 暴露 ([b68213c](https://github.com/ArcReel/ArcReel/commit/b68213cc084b40661ce824da1ad6e304612a966c)), closes [#2710](https://github.com/ArcReel/ArcReel/issues/2710)
* **custom-provider:** 声明式运行时引擎与视频语义解耦，端点投影统一经 definition_media_type 读媒体类型 ([7ee5b33](https://github.com/ArcReel/ArcReel/commit/7ee5b33e4edf575019024c985f0139839b195716)), closes [#2881](https://github.com/ArcReel/ArcReel/issues/2881)
* **data-root:** 统一运行数据位置并保留现有项目访问行为 ([f89df44](https://github.com/ArcReel/ArcReel/commit/f89df442d5434530fd3a2d7be4248486747b46f4)), closes [#2716](https://github.com/ArcReel/ArcReel/issues/2716)
* **frontend:** allowed_without_reference_images 契约放宽为可空 ([b078b77](https://github.com/ArcReel/ArcReel/commit/b078b777b98996d7cfe02d4036d272debb8ef295)), closes [#2305](https://github.com/ArcReel/ArcReel/issues/2305)
* **images:** 图片编辑并入正式图共享流水线，结果直接取活化回调产出 ([#2679](https://github.com/ArcReel/ArcReel/issues/2679)) ([1c26f7f](https://github.com/ArcReel/ArcReel/commit/1c26f7f6d031e1231af7ed14e97a9199848c1b22))
* **images:** 统一正式图生成结果的提交路径 ([4e40af7](https://github.com/ArcReel/ArcReel/commit/4e40af722c49093f038db10385375c8b0a26620e)), closes [#2640](https://github.com/ArcReel/ArcReel/issues/2640)
* **script:** 移除脚本转场并保留已有呈现产物时效 ([bf43bb0](https://github.com/ArcReel/ArcReel/commit/bf43bb0fe1786013efbf8abb4e13794aa2cded70)), closes [#2798](https://github.com/ArcReel/ArcReel/issues/2798)
* **storyboard:** 规划器分镜图画布比例改走项目比例规则，删除 extra_reference_images ([300fa5a](https://github.com/ArcReel/ArcReel/commit/300fa5afd984702d29562abdfa18fa8315bf9383)), closes [#2682](https://github.com/ArcReel/ArcReel/issues/2682)
* **video:** 视频生成独立于旁白并保留历史视频时效 ([df2f2af](https://github.com/ArcReel/ArcReel/commit/df2f2af99584aa5b33645c79fce6e732e2991fec)), closes [#2803](https://github.com/ArcReel/ArcReel/issues/2803)
* **workflow:** 展示内容现状、操作准入与建议下一步 ([4ea57ba](https://github.com/ArcReel/ArcReel/commit/4ea57ba3b93474d62805ad6edc4cdc347b00c6d0)), closes [#2850](https://github.com/ArcReel/ArcReel/issues/2850)
* **剧本规划:** 分镜时长改读视频请求事实，解析器删除按请求组装的档位逻辑 ([531f1b8](https://github.com/ArcReel/ArcReel/commit/531f1b8195d2c4b02fd1e17082e8c51b48b55205)), closes [#2732](https://github.com/ArcReel/ArcReel/issues/2732)
* **市场:** 支持独立安装市场校验工具并保留投稿诊断 ([074d81c](https://github.com/ArcReel/ArcReel/commit/074d81ce10dbabe45cc697efe84b9261a117d445))
* **视频能力:** 删除无人调用的能力入口、不可达的时长兜底与无人读取的无图档位字段 ([#2742](https://github.com/ArcReel/ArcReel/issues/2742)) ([1f786f0](https://github.com/ArcReel/ArcReel/commit/1f786f02704893d04eb4d8ce42e01c758b74885e)), closes [#2689](https://github.com/ArcReel/ArcReel/issues/2689)
* **视频能力:** 能力接口的时长约束改由视频请求事实给出，解析器删除按请求组装的约束 ([9eaf337](https://github.com/ArcReel/ArcReel/commit/9eaf3378a8d50fdf0f09dc0122f3717eabbe8ba2)), closes [#2734](https://github.com/ArcReel/ArcReel/issues/2734)


### 📚 文档

* **adr:** 新增 ADR 0086「视频请求事实只求值一次」并同步术语表 ([#2687](https://github.com/ArcReel/ArcReel/issues/2687)) ([3a416ba](https://github.com/ArcReel/ArcReel/commit/3a416bab1c16535cc09ba1e24c4256feaac0035b))
* **adr:** 新增 ADR 0087「Agent 工具集单源声明」并登记术语 ([#2711](https://github.com/ArcReel/ArcReel/issues/2711)) ([bd15aac](https://github.com/ArcReel/ArcReel/commit/bd15aac9dbceca115418a76d784b7af238296a9d))
* **adr:** 新增 ADR 0088「数据根分层」并登记术语 ([#2715](https://github.com/ArcReel/ArcReel/issues/2715)) ([10f640c](https://github.com/ArcReel/ArcReel/commit/10f640c391912c0cd168aabdefbc36ffac9c8512))
* **agents:** 项目迁移在一个发行版内至多新增一步 ([b9ea731](https://github.com/ArcReel/ArcReel/commit/b9ea731dd879dc289fe8682949c6e4cbf203dbde))
* **context:** 新增「剪辑与成片」词条 ([4cd1d98](https://github.com/ArcReel/ArcReel/commit/4cd1d985b60dbebc48e5075c220b64a9c03e92b9))
* **contributing:** clarify how promotional contributions are handled ([#2646](https://github.com/ArcReel/ArcReel/issues/2646)) ([7ceb0a4](https://github.com/ArcReel/ArcReel/commit/7ceb0a4750c9fbabb9e5bf73cede7976f9132daf))
* **domain:** 剪辑时间线音量一律静态，不做旁白避让 ([#2788](https://github.com/ArcReel/ArcReel/issues/2788)) ([2b9b5d1](https://github.com/ArcReel/ArcReel/commit/2b9b5d1871012dd90fe63740d0f10235a56e69d4))
* **domain:** 区分编排语速与配音语速，旁白越界降为警告 ([#2790](https://github.com/ArcReel/ArcReel/issues/2790)) ([55595f7](https://github.com/ArcReel/ArcReel/commit/55595f73059b4d216bb586eb7271233cbc217094))
* **domain:** 声明式端点的媒体类型由定义声明，新增图片定义 ([#2887](https://github.com/ArcReel/ArcReel/issues/2887)) ([a51002c](https://github.com/ArcReel/ArcReel/commit/a51002c93f9905c2ed5aaff7fda29dda20243264))
* **domain:** 尚无可用资产图的资产称「待生成」 ([#2776](https://github.com/ArcReel/ArcReel/issues/2776)) ([11b8125](https://github.com/ArcReel/ArcReel/commit/11b812506289d9177b93b32c5c22b38b93dbaa86))
* **domain:** 整本源文按文件显式排序，改动只影响所在文件的切出集并按文本对齐重映射 ([#2832](https://github.com/ArcReel/ArcReel/issues/2832)) ([e11a285](https://github.com/ArcReel/ArcReel/commit/e11a285e11468858c24a01242988a76a2c60e034))
* **domain:** 新增「字幕草稿」词条，字幕文字与样式不属于剪辑决策 ([#2792](https://github.com/ArcReel/ArcReel/issues/2792)) ([092094d](https://github.com/ArcReel/ArcReel/commit/092094d74ad72d9be8462351be58849f7bcf32e1))
* **domain:** 新增资产合并，同一身份登记成两个资产时并入同类型保留资产 ([#2837](https://github.com/ArcReel/ArcReel/issues/2837)) ([7ee24a6](https://github.com/ArcReel/ArcReel/commit/7ee24a6ea54bf5cf120f88ec47770f976240c96c))
* **domain:** 旁白交付方式改为项目配置，新增成片本地渲染 ADR 0095 ([#2777](https://github.com/ArcReel/ArcReel/issues/2777)) ([6516e5a](https://github.com/ArcReel/ArcReel/commit/6516e5a5df2a66dae00c82ae22f38f700df1046f))
* **domain:** 源文件类型随源文件记录，不再是项目级、创建即定 ([#2826](https://github.com/ArcReel/ArcReel/issues/2826)) ([23d541b](https://github.com/ArcReel/ArcReel/commit/23d541bceabdab07ff995dadffea601e2f3a342c))
* **domain:** 重新规划不再因夹有其他来源的集而拒绝，补切出集变动时的集序落位 ([#2825](https://github.com/ArcReel/ArcReel/issues/2825)) ([7539d65](https://github.com/ArcReel/ArcReel/commit/7539d65cceb876a0b0c3eea8768c48bf80067e9f))
* **domain:** 集的身份与播出顺序分离，集号降为内部 ID ([#2818](https://github.com/ArcReel/ArcReel/issues/2818)) ([32039a0](https://github.com/ArcReel/ArcReel/commit/32039a0e13d329080988bbdc1b2b1d9bde058562))
* **frontend:** 标注参考图约束按视频单元生效 ([23feb72](https://github.com/ArcReel/ArcReel/commit/23feb7251c4918ff4e7f3010ec94129625533db4)), closes [#2305](https://github.com/ArcReel/ArcReel/issues/2305)
* **i18n:** 英文译文对齐中文源文，translate-docs 的机械规则交给脚本检查 ([#2922](https://github.com/ArcReel/ArcReel/issues/2922)) ([190e9e1](https://github.com/ArcReel/ArcReel/commit/190e9e13c17c90766a1521b9aa98d7609936aac7))
* **readme:** add OfoxAI to sponsors ([#2677](https://github.com/ArcReel/ArcReel/issues/2677)) ([203e545](https://github.com/ArcReel/ArcReel/commit/203e545378a06e3d4a51d0226bf98d2ccb99caed))
* **readme:** 新增 Star History 图表 ([#2649](https://github.com/ArcReel/ArcReel/issues/2649)) ([76637b1](https://github.com/ArcReel/ArcReel/commit/76637b183712297f13d6dc5c3fa3bc9d5276ab36))
* **readme:** 新增界面一览与案例，更新首页截图 ([#2647](https://github.com/ArcReel/ArcReel/issues/2647)) ([ae90169](https://github.com/ArcReel/ArcReel/commit/ae90169c3300b32cd3b200484e1b55c27e155852))
* **readme:** 裁掉 hero 与广告截图边缘的窗口白边 ([#2648](https://github.com/ArcReel/ArcReel/issues/2648)) ([bc2035a](https://github.com/ArcReel/ArcReel/commit/bc2035aeb9ba7b408fda78dba31f257d7b42b418))
* **standards:** 线程写文件事务改用 run_sync_transaction，中文文案写作前调用 tech-doc-style-chinese ([6193fb2](https://github.com/ArcReel/ArcReel/commit/6193fb2b558aac7bba9b3f5dff9d196f1c3d1f0b)), closes [#2931](https://github.com/ArcReel/ArcReel/issues/2931)
* **领域:** 准入挂在 AI 操作上、资产识别并入脚本规划 ADR 0091/0092 ([#2750](https://github.com/ArcReel/ArcReel/issues/2750)) ([87f9a3f](https://github.com/ArcReel/ArcReel/commit/87f9a3fbe3da59b06c92f8ba844fb500931cc31d))
* **领域:** 分集规划含 AI 规划与手工切分，重新规划走候选→采纳，模型登记输出上限定批次 ([#2766](https://github.com/ArcReel/ArcReel/issues/2766)) ([4b9288d](https://github.com/ArcReel/ArcReel/commit/4b9288d4c189c5e01e962515bc633ebd3e26e77f))
* **领域:** 剪辑时间线领域模型 ADR 0090，视频单元升级为统称 ([#2748](https://github.com/ArcReel/ArcReel/issues/2748)) ([6189a96](https://github.com/ArcReel/ArcReel/commit/6189a96053c07a627ed726848980c8aa4f582621))
* **领域:** 官方服务作为市场覆盖层，修订 ADR 0078，新增实例标识与分享提交 ADR 0093/0094 ([ad30263](https://github.com/ArcReel/ArcReel/commit/ad3026340addf3a7f05bc9e06052a8fa14cb4767))
* **领域:** 广告/短片整份生成一并识别新增资产，新增「创作灵感」词条 ([#2781](https://github.com/ArcReel/ArcReel/issues/2781)) ([104f926](https://github.com/ArcReel/ArcReel/commit/104f9267a6c11c4fa4f9c9e5749875c16c61cfb9))
* **领域:** 待修复草稿由创作者直接修改或交 AI 修复，违约清零即采用 ([#2780](https://github.com/ArcReel/ArcReel/issues/2780)) ([22c9f79](https://github.com/ArcReel/ArcReel/commit/22c9f795ef18a1d1a67308960db619cac40887be))
* **领域:** 新增「章节切分点」词条 ([#2789](https://github.com/ArcReel/ArcReel/issues/2789)) ([e4ccbe7](https://github.com/ArcReel/ArcReel/commit/e4ccbe7c7e17e6a2110117b0700d65ff1f55d43d))
* **领域:** 新增资产的处理由 AI 在规划时决定，资产新增别名 ([#2779](https://github.com/ArcReel/ArcReel/issues/2779)) ([16610ee](https://github.com/ArcReel/ArcReel/commit/16610eee59a34cbe3e2022d08e0242caa67c19ff))
* **领域:** 补记发声归属与旁白交付方式 ADR 0089 ([#2738](https://github.com/ArcReel/ArcReel/issues/2738)) ([42a5173](https://github.com/ArcReel/ArcReel/commit/42a51730b0259620278c90b6cd5c8c7a99494e69))

## [0.31.0](https://github.com/ArcReel/ArcReel/compare/v0.30.0...v0.31.0) (2026-09-23)

### 🌟 版本亮点

* **接入自建 ComfyUI：** 支持导入自建 ComfyUI 工作流生成图片和视频，自动识别关键参数，并可在保存前预览请求、测试连接。
* **端点市场：** 在设置页即可浏览、安装、更新和卸载端点，已安装端点有新版本时会提示。
* **提示词模版与预览：** 设置页可按流程查看全部提示词模版与 36 种画风；生成分镜、资产图和参考视频前，可预览最终提示词与参考图。
* **时间线编辑剧本：** 剧本确认后，可直接在时间线上增删分镜、修改旁白；生成提示词时仅处理有改动的分镜。
* **任务与安全改进：** 任务取消仅适用于排队中的任务；文件下载与访问的安全校验进一步加强。

### ✨ 新功能

* **assets:** 支持预览资产图草稿的最终提示词 ([9c9c0f2](https://github.com/ArcReel/ArcReel/commit/9c9c0f2a9ce47a66530be9cb317c2b567db25f98)), closes [#2638](https://github.com/ArcReel/ArcReel/issues/2638)
* **auth:** 认证关闭时的启动告警与前端常驻提示条 ([#2605](https://github.com/ArcReel/ArcReel/issues/2605)) ([f952f2c](https://github.com/ArcReel/ArcReel/commit/f952f2cbfa2fd273de2ea45953e534a591c6bb71))
* **comfyui:** ComfyUI 视频 backend 主路径——上传、提交、轮询、产物入库与溯源 ([d027b2e](https://github.com/ArcReel/ArcReel/commit/d027b2e663d2aea9e4298cc699af6c2b92bb6479)), closes [#2552](https://github.com/ArcReel/ArcReel/issues/2552) [#2552](https://github.com/ArcReel/ArcReel/issues/2552)
* **comfyui:** ComfyUI 端点定义的 schema、校验与导入分流 ([56cb567](https://github.com/ArcReel/ArcReel/commit/56cb567d563b41762014f2270d93b5239b549742)), closes [#2548](https://github.com/ArcReel/ArcReel/issues/2548)
* **comfyui:** 图像通道——ComfyUI 端点跑分镜图与 i2i 用途 ([62a55ea](https://github.com/ArcReel/ArcReel/commit/62a55eabb1060d92937f47f7085d036f3b538377)), closes [#2558](https://github.com/ArcReel/ArcReel/issues/2558)
* **comfyui:** 实发 workflow 的构造——填值、尺寸帧数换算、种子、Avoid 拆分与按张数改图 ([6c0bb0c](https://github.com/ArcReel/ArcReel/commit/6c0bb0c03eed9aef472e6428ddaad06e35306ed0)), closes [#2551](https://github.com/ArcReel/ArcReel/issues/2551)
* **comfyui:** 导入 workflow 时认出节点绑定候选，重导入时重匹配已确认的绑定 ([1012fe0](https://github.com/ArcReel/ArcReel/commit/1012fe079e2b332c69ee4f9440c7188db9dcea8d)), closes [#2549](https://github.com/ArcReel/ArcReel/issues/2549)
* **comfyui:** 视频 backend 健壮性——叫停远端、续跑、失败判定全集与 warning 通道 ([e03491e](https://github.com/ArcReel/ArcReel/commit/e03491eea7613e85b85358a136cd339f05b0ef63)), closes [#2553](https://github.com/ArcReel/ArcReel/issues/2553)
* **comfyui:** 视频能力与尺寸时长约束改由节点绑定推导，不再猜模型名 ([1ec7bd8](https://github.com/ArcReel/ArcReel/commit/1ec7bd8428a65b922245dd1cbbd259a76a138f37)), closes [#2554](https://github.com/ArcReel/ArcReel/issues/2554)
* **comfyui:** 端点测试对 ComfyUI 端点给出预览请求与测试连接 ([fe4bd3a](https://github.com/ArcReel/ArcReel/commit/fe4bd3a1a84b0281d171a28bf151f166595d5dca)), closes [#2555](https://github.com/ArcReel/ArcReel/issues/2555)
* **comfyui:** 设置页可为导入的 workflow 逐项确认节点绑定并保存 ([5b45272](https://github.com/ArcReel/ArcReel/commit/5b45272e30c9ffe14179d16facef34b99ce9086b)), closes [#2556](https://github.com/ArcReel/ArcReel/issues/2556)
* **comfyui:** 设置页可新建 ComfyUI 供应商并挂接 ComfyUI 端点 ([1cf11b0](https://github.com/ArcReel/ArcReel/commit/1cf11b02c73b31302565829346473bd72fc14ea6)), closes [#2550](https://github.com/ArcReel/ArcReel/issues/2550)
* **comfyui:** 设置页可预览 ComfyUI 端点将发出的请求并真实测试一次连接 ([a1ba44d](https://github.com/ArcReel/ArcReel/commit/a1ba44db80cd39c16517275852a10648b3835792)), closes [#2557](https://github.com/ArcReel/ArcReel/issues/2557)
* **frontend:** 分镜最终提示词预览改为按钮触发的弹窗 ([be77ffe](https://github.com/ArcReel/ArcReel/commit/be77ffeeb4fd42ea48d3e2d0913ff527575adf1e)), closes [#2635](https://github.com/ArcReel/ArcReel/issues/2635)
* **frontend:** 提示词模版列表按流程分组筛选 ([a44cba3](https://github.com/ArcReel/ArcReel/commit/a44cba36ac18fdb7a0a2f80d17a5fa793c7fe846)), closes [#2633](https://github.com/ArcReel/ArcReel/issues/2633)
* **market:** 已安装端点计算可更新、已修改与市场中不可用两轴状态，确认弹窗支持更新 ([c5b1e2d](https://github.com/ArcReel/ArcReel/commit/c5b1e2d74fa6ebb5dbe846240b203fd4123b507b)), closes [#2496](https://github.com/ArcReel/ArcReel/issues/2496)
* **market:** 市场条目支持确认安装与卸载，安装记录随端点原子落库 ([740e792](https://github.com/ArcReel/ArcReel/commit/740e79293f09a0f1efc2cd03c70b3579220f92fb)), closes [#2495](https://github.com/ArcReel/ArcReel/issues/2495)
* **market:** 市场条目浏览接口与设置页条目网格 ([d20a660](https://github.com/ArcReel/ArcReel/commit/d20a6600f966ba2a745881aeab9151781ab4176d)), closes [#2494](https://github.com/ArcReel/ArcReel/issues/2494)
* **market:** 支持市场源登记、刷新与设置页管理 ([359572e](https://github.com/ArcReel/ArcReel/commit/359572e4d289f582402e8622f5b66605612c78d6)), closes [#2492](https://github.com/ArcReel/ArcReel/issues/2492)
* **market:** 支持生成校验市场源并提示端点版本要求 ([927d112](https://github.com/ArcReel/ArcReel/commit/927d1125e46e9e6af6a2f0cd2f6ecaf1cedd1d6e)), closes [#2490](https://github.com/ArcReel/ArcReel/issues/2490)
* **market:** 调用端点侧接入市场——从市场获取入口、详情头部两轴徽标与来源、更新动作、投稿外链，导出文件名对齐 slug ([71f7b7c](https://github.com/ArcReel/ArcReel/commit/71f7b7ca4563b56cb595bd35e3357a8b71030757)), closes [#2497](https://github.com/ArcReel/ArcReel/issues/2497)
* **migrations:** 遗留风格值一次性归一为项目 schema 迁移 ([6e851c7](https://github.com/ArcReel/ArcReel/commit/6e851c74ec04fbbeac0c912d7ee9f75e15ca3029)), closes [#2462](https://github.com/ArcReel/ArcReel/issues/2462)
* **prompts:** Agent 语言规范移到 Agent 分栏，模版列表不再返回它 ([afacc4b](https://github.com/ArcReel/ArcReel/commit/afacc4b678116bd5218cd58d6ed64a009cda1f01)), closes [#2637](https://github.com/ArcReel/ArcReel/issues/2637)
* **prompts:** 分集规划提示词整段模版化 ([e9e926b](https://github.com/ArcReel/ArcReel/commit/e9e926ba919e9fdbe140451d4eee3055e6d9cc2e)), closes [#2468](https://github.com/ArcReel/ArcReel/issues/2468)
* **prompts:** 参考生视频单元拆分与提示词编写整段模版化 ([8d2c871](https://github.com/ArcReel/ArcReel/commit/8d2c8717430e0dc9e2ed53c19023b2fde6250c0a)), closes [#2473](https://github.com/ArcReel/ArcReel/issues/2473)
* **prompts:** 参考生视频提示词整段模版化并收敛第三段 ([076b2f9](https://github.com/ArcReel/ArcReel/commit/076b2f9766b38f50e741d20c42aef640bf403582)), closes [#2471](https://github.com/ArcReel/ArcReel/issues/2471)
* **prompts:** 宫格联合图提示词整段模版化 ([9318b9a](https://github.com/ArcReel/ArcReel/commit/9318b9a7792a05fe46fd5413a18beb3357e2aa25)), closes [#2466](https://github.com/ArcReel/ArcReel/issues/2466)
* **prompts:** 广告片两条路线整段模版化 ([aaa0572](https://github.com/ArcReel/ArcReel/commit/aaa05720584d9a652a55d6ee340f983e3de21c7a)), closes [#2472](https://github.com/ArcReel/ArcReel/issues/2472)
* **prompts:** 提示词编写与旁白切分整段模版化并收敛措辞 ([4ba6f47](https://github.com/ArcReel/ArcReel/commit/4ba6f47ef94b810e23142bd48b14d3d84d66cfb5)), closes [#2469](https://github.com/ArcReel/ArcReel/issues/2469)
* **prompts:** 模版声明制作步骤与触发方，片段 protected 赋义，列表卡片显示 ([efcc951](https://github.com/ArcReel/ArcReel/commit/efcc951525125595f9eeb831a7536b7970fe2983)), closes [#2632](https://github.com/ArcReel/ArcReel/issues/2632)
* **prompts:** 源文总览与 drama 脚本规划整段模版化 ([5088643](https://github.com/ArcReel/ArcReel/commit/5088643857474f2acce5c67c1e77b77969f2e2cd)), closes [#2467](https://github.com/ArcReel/ArcReel/issues/2467)
* **prompts:** 统一分镜提示词包装并补全视频排除项 ([dd49080](https://github.com/ArcReel/ArcReel/commit/dd4908012560cec74a424ec0c7a1f234133b588d)), closes [#2465](https://github.com/ArcReel/ArcReel/issues/2465)
* **prompts:** 统一资产图提示词模版与变体片段 ([6d0201f](https://github.com/ArcReel/ArcReel/commit/6d0201f9767af7a4f721777cbb6b4b3a0b9eca33))
* **prompts:** 风格分析与 Agent 语言规范收编为模版，人设并入 CLAUDE.md ([4c19a8e](https://github.com/ArcReel/ArcReel/commit/4c19a8e600a71446bf53c5cc047b888c65327d6d))
* **reference-video:** 支持预览单元草稿最终提示词与参考图 ([c33d404](https://github.com/ArcReel/ArcReel/commit/c33d404949b535c40311521e267980008500c4c6)), closes [#2639](https://github.com/ArcReel/ArcReel/issues/2639)
* **reference:** 参考画布单元卡片显示待编写提示 ([8e7cbc0](https://github.com/ArcReel/ArcReel/commit/8e7cbc00abfa32330ddf2b2727c8d21e48f0d7db)), closes [#2533](https://github.com/ArcReel/ArcReel/issues/2533)
* **script-review:** 内容确认即整集转为正式脚本，已有正式脚本时须显式认可覆盖 ([3cda5ee](https://github.com/ArcReel/ArcReel/commit/3cda5eefbf11e203b910f11c66f2e2433a9be930)), closes [#2505](https://github.com/ArcReel/ArcReel/issues/2505)
* **script-review:** 内容确认页在视频模型无法解析时提前提示，覆盖确认失败时确认框保持打开 ([b70ac3c](https://github.com/ArcReel/ArcReel/commit/b70ac3c8e1b286ff0d32095b7eb281d3666fb6c1)), closes [#2540](https://github.com/ArcReel/ArcReel/issues/2540)
* **script-review:** 确认后的脚本规划只读，保存与草稿编辑拒绝并指引到时间线 ([5fb5856](https://github.com/ArcReel/ArcReel/commit/5fb5856234f7a1dd092f589c04cef883bff13784)), closes [#2507](https://github.com/ArcReel/ArcReel/issues/2507)
* **script:** 提示词编写只读正式脚本，默认填全部待编写条目，取消 scope ([abbc529](https://github.com/ArcReel/ArcReel/commit/abbc529e23dd55776cf7c317ed33601097fad29d)), closes [#2506](https://github.com/ArcReel/ArcReel/issues/2506)
* **script:** 时间线开放旁白正文编辑，对应原文只读展示并随参考单元透传，Agent 写入须为本集源文逐字片段 ([327a4cf](https://github.com/ArcReel/ArcReel/commit/327a4cf81bfd6c4bcbb1de6b5e1ece8c8fb4bcf3)), closes [#2508](https://github.com/ArcReel/ArcReel/issues/2508)
* **script:** 正式脚本条目增加待编写标记，插入置位、编写清除、工作流与时间线读标记 ([e4d193d](https://github.com/ArcReel/ArcReel/commit/e4d193d8c2787fed17d078d39226c2d11f6c8fed)), closes [#2504](https://github.com/ArcReel/ArcReel/issues/2504)
* **settings:** 在提示词模版中展示 36 条画风 ([abc2178](https://github.com/ArcReel/ArcReel/commit/abc2178854dd24fc7e0a878ff4163a5e89b7b5d5)), closes [#2474](https://github.com/ArcReel/ArcReel/issues/2474)
* **settings:** 提示词片段详情与模版/片段 URL 直达 ([4ab7e2c](https://github.com/ArcReel/ArcReel/commit/4ab7e2c02b67d6a3a8f356b68fada0545f40feb2)), closes [#2636](https://github.com/ArcReel/ArcReel/issues/2636)
* **settings:** 新增提示词模版只读浏览 ([e88abfd](https://github.com/ArcReel/ArcReel/commit/e88abfdfba424ba83839076ebc8d5f675d3bbbfe)), closes [#2464](https://github.com/ArcReel/ArcReel/issues/2464)
* **settings:** 模版详情支持片段原位展开、变体切换与可选块标注 ([f486143](https://github.com/ArcReel/ArcReel/commit/f486143b4a137f89e97756154e9d833bb3f41b03)), closes [#2634](https://github.com/ArcReel/ArcReel/issues/2634)
* **tasks:** 取消只对排队中的任务开放，执行中的任务总是跑到终态 ([a926576](https://github.com/ArcReel/ArcReel/commit/a9265769835e95c40b8ed7e2d71259c4651ab1a9)), closes [#2608](https://github.com/ArcReel/ArcReel/issues/2608)
* **timeline:** 时间线手动新增 / 移除分镜，参考画布移除单元 ([bec2320](https://github.com/ArcReel/ArcReel/commit/bec23208def300bdfe835d6532759efbea126076)), closes [#2510](https://github.com/ArcReel/ArcReel/issues/2510)


### 🐛 Bug 修复

* **agent:** 从自定义供应商导入 Agent 凭证改为服务端复制密钥 ([#2599](https://github.com/ArcReel/ArcReel/issues/2599)) ([d3d0c45](https://github.com/ArcReel/ArcReel/commit/d3d0c454bf1f228122adc48db7b23f4220dbf065))
* **agent:** 让各创作类型获得准确的身份职责 ([#2512](https://github.com/ArcReel/ArcReel/issues/2512)) ([f02de5b](https://github.com/ArcReel/ArcReel/commit/f02de5bb5b76bf47c7081d3180bec2e3563414c8))
* **archive:** 未选风格的项目也能导出与导入 ([#2514](https://github.com/ArcReel/ArcReel/issues/2514)) ([2251b17](https://github.com/ArcReel/ArcReel/commit/2251b1758e9b0a907cd67ab27e6bfd2798fa10fd))
* **auth:** 会话鉴权拒绝带 purpose 声明的 token ([#2597](https://github.com/ArcReel/ArcReel/issues/2597)) ([108d168](https://github.com/ArcReel/ArcReel/commit/108d168037d843bcd09f64ee49652959085fae93))
* **billing:** 账本 generate_audio 只在调用方声明时落值，非视频行留空 ([6c508d9](https://github.com/ArcReel/ArcReel/commit/6c508d9a745d12588f2a615b5cbe9969657c5331))
* **comfyui:** stage 1 的并行票收敛与 AI review 九轮修复 ([98ee8ff](https://github.com/ArcReel/ArcReel/commit/98ee8ffb95ec95df54dd7195ad661f6ef3dd34a0)), closes [#2547](https://github.com/ArcReel/ArcReel/issues/2547) [#2548](https://github.com/ArcReel/ArcReel/issues/2548) [#2549](https://github.com/ArcReel/ArcReel/issues/2549) [#2550](https://github.com/ArcReel/ArcReel/issues/2550) [#2551](https://github.com/ArcReel/ArcReel/issues/2551) [#2546](https://github.com/ArcReel/ArcReel/issues/2546)
* **comfyui:** 产物容器白名单与上传约定对齐，图像端点放开测试连接 ([#2624](https://github.com/ArcReel/ArcReel/issues/2624)) ([62456ef](https://github.com/ArcReel/ArcReel/commit/62456ef1bbf885f54453cc7f11eb9b4a05abc205))
* **comfyui:** 产物类型不符的提示改为列出端点应产出的扩展名 ([#2618](https://github.com/ArcReel/ArcReel/issues/2618)) ([42b08c6](https://github.com/ArcReel/ArcReel/commit/42b08c676ee798b0a668e55e9b65f863db09ca66))
* **comfyui:** 收口 stage 3 的接缝、指南事实与 AI 审查发现 ([d15192b](https://github.com/ArcReel/ArcReel/commit/d15192b3f991a51e517e7d5cb986014adf8bca9d)), closes [#2546](https://github.com/ArcReel/ArcReel/issues/2546)
* **comfyui:** 收口五票之间的接缝与 AI 审查发现 ([fc3126b](https://github.com/ArcReel/ArcReel/commit/fc3126b9279b6a958fdeaa01fb80ad2a2f4cff13)), closes [#2552](https://github.com/ArcReel/ArcReel/issues/2552) [#2553](https://github.com/ArcReel/ArcReel/issues/2553) [#2554](https://github.com/ArcReel/ArcReel/issues/2554) [#2555](https://github.com/ArcReel/ArcReel/issues/2555) [#2556](https://github.com/ArcReel/ArcReel/issues/2556)
* **comfyui:** 档位为空的三支各说一句准确的提示语 ([9116977](https://github.com/ArcReel/ArcReel/commit/9116977e0b405da2acd1e3a26b2927506a2e34ec)), closes [#2571](https://github.com/ArcReel/ArcReel/issues/2571)
* **comfyui:** 重导入沿用旧节点前先核对标题，互换编号不再张冠李戴 ([ac30807](https://github.com/ArcReel/ArcReel/commit/ac3080784ff0635c59168b2cda08ff7bbe2bb683)), closes [#2569](https://github.com/ArcReel/ArcReel/issues/2569)
* **episode-ledger:** 源文候选不跟随符号链接——source/ 目录为符号链接或 junction 时视为无源文，直下符号链接条目静默跳过 ([6a3e6cd](https://github.com/ArcReel/ArcReel/commit/6a3e6cd8a774419c1e64ad6eac4b95e4194980a3)), closes [#2369](https://github.com/ArcReel/ArcReel/issues/2369)
* **files:** 公开文件路由只放行媒体目录内的媒体文件并加 nosniff ([#2601](https://github.com/ArcReel/ArcReel/issues/2601)) ([c1cf1c6](https://github.com/ArcReel/ArcReel/commit/c1cf1c625656bd5278c1f9a67e62fc4836405027))
* **i18n:** 任务队列与工作流面板显示文本任务与角色衍生的任务类型名 ([4941899](https://github.com/ArcReel/ArcReel/commit/494189999ab1c96bc9d130e75c04eafb9d783e95))
* **market:** 收敛审查循环——安装绑定确认页核对的定义并守住抓取期间刷新，安装记录按市场源身份归属，更新流程锁定编辑与头部元数据同源 ([3437ed4](https://github.com/ArcReel/ArcReel/commit/3437ed4f838aa554b5ffe11c8f716ae79696fac1))
* **market:** 收敛审查循环——市场源校验对畸形输入给出诊断，工作流索引名回退与符号链接处理一致 ([3d35d2e](https://github.com/ArcReel/ArcReel/commit/3d35d2e4dd2502632afcb8e915b664d9650b77b0))
* **market:** 收敛审查循环——抓取与刷新守住边界和并发语义，市场源管理的本地状态按操作顺序合并 ([af1af38](https://github.com/ArcReel/ArcReel/commit/af1af381a7d243476f73dc3e1769025657e2680f))
* **market:** 校验器与生成器拒绝条目目录内的符号链接 ([da22e7d](https://github.com/ArcReel/ArcReel/commit/da22e7d858d23173cf19801874b6ac1f1cac1dc7)), closes [#2529](https://github.com/ArcReel/ArcReel/issues/2529)
* **project-migrations:** 升级到正式脚本机制时集绑定只认逐字规范名，别名写法一律拒绝升级 ([200674f](https://github.com/ArcReel/ArcReel/commit/200674feb06a9954a49a05181912bc0b06dcc16e)), closes [#2565](https://github.com/ArcReel/ArcReel/issues/2565)
* **prompts:** 修正宫格与广告档位措辞，补设置页文案与措辞理由的守卫 ([#2515](https://github.com/ArcReel/ArcReel/issues/2515)) ([e9e28f6](https://github.com/ArcReel/ArcReel/commit/e9e28f6043bc339c409ea265a6da7315673b2614))
* **prompts:** 判重改为模版显式开启并逐行判定，收敛风格值归一化 ([2bb1458](https://github.com/ArcReel/ArcReel/commit/2bb1458a1706217191307ad391e8dc0550fd3b7d)), closes [#2486](https://github.com/ArcReel/ArcReel/issues/2486)
* **prompts:** 统一文本模版的适用轴与上下文块，补齐广告参考路线的衍生候选 ([ce1628a](https://github.com/ArcReel/ArcReel/commit/ce1628a749249682d8fdd06f04defae6a6c844ec)), closes [#2467](https://github.com/ArcReel/ArcReel/issues/2467) [#2469](https://github.com/ArcReel/ArcReel/issues/2469) [#2472](https://github.com/ArcReel/ArcReel/issues/2472) [#2473](https://github.com/ArcReel/ArcReel/issues/2473)
* **provenance:** 宫格与参考视频的产物依据补记风格描述，v13→v14 一并改写存量登记 ([#2541](https://github.com/ArcReel/ArcReel/issues/2541)) ([09eac88](https://github.com/ArcReel/ArcReel/commit/09eac8845c02181a8259ad06bbb897ddd9f06c73)), closes [#2513](https://github.com/ArcReel/ArcReel/issues/2513)
* **providers:** 供应商产物下载统一走目的地校验与字节上限入口 ([#2606](https://github.com/ArcReel/ArcReel/issues/2606)) ([2c4ca6d](https://github.com/ArcReel/ArcReel/commit/2c4ca6d60673af19840c6995896d37d381fb248d))
* **providers:** 自定义供应商图像默认模型按任务类型桶解析 ([#2622](https://github.com/ArcReel/ArcReel/issues/2622)) ([beb51d0](https://github.com/ArcReel/ArcReel/commit/beb51d020cab51215876db3fb28d376c0a83efb2))
* **regroup:** 预演收紧导入解析、豁免登记与测试去向推导 ([2658986](https://github.com/ArcReel/ArcReel/commit/2658986ae0f5212bd52abf511230b6e64d8abff2)), closes [#2590](https://github.com/ArcReel/ArcReel/issues/2590)
* **script:** 整份编辑副本晋升时只清除正文实际改变的参考单元的待编写标记 ([4c0118f](https://github.com/ArcReel/ArcReel/commit/4c0118f8d72ae70051c7bd0b56c11c54ae4a39e6)), closes [#2534](https://github.com/ArcReel/ArcReel/issues/2534)
* **script:** 服务端拒绝移除一集的唯一分镜 ([7a9a33b](https://github.com/ArcReel/ArcReel/commit/7a9a33b46a0b2ed229185c8b7b06dbd8a482f964)), closes [#2539](https://github.com/ArcReel/ArcReel/issues/2539)
* **script:** 集绑定统一到 scripts/episode_N.json——升级时自定义文件名的剧本改到规范路径，编写与内容确认读同一份剧本 ([0c6432b](https://github.com/ArcReel/ArcReel/commit/0c6432bb522bdc9fe1eb04e338271e9d02079978)), closes [#2538](https://github.com/ArcReel/ArcReel/issues/2538)
* **security:** 供应商探针与模型发现走产物下载同一道出站目的地校验 ([#2621](https://github.com/ArcReel/ArcReel/issues/2621)) ([8faf145](https://github.com/ArcReel/ArcReel/commit/8faf1450d55c2ee42caf92f99d57ed596294d067))
* **settings:** 输出结构页保留联合类型的全部分支 ([f53fcf3](https://github.com/ArcReel/ArcReel/commit/f53fcf3bfa9b80244881cfa3cf71debbbb7e358d)), closes [#2464](https://github.com/ArcReel/ArcReel/issues/2464) [#2465](https://github.com/ArcReel/ArcReel/issues/2465)
* **skills:** pr-ai-review-loop 用 walkthrough 正文的提交锚点判定 CodeRabbit 是否覆盖当前 HEAD ([df30f0a](https://github.com/ArcReel/ArcReel/commit/df30f0a128b40d6870e8a3cce8e3aa412c70bfe7))
* **skills:** walkthrough 锚点存在时不再回退到 review 提交锚点 ([f959e4d](https://github.com/ArcReel/ArcReel/commit/f959e4d0a76352b39176eab013843250620e288c))
* **stage-1:** 批量取消在作用域内无 queued 任务时提前返回 ([31c5e98](https://github.com/ArcReel/ArcReel/commit/31c5e985c3709c7ac4d51904ea73e567017c5796))
* **stage-1:** 收敛审查循环——编写保留视觉改编描述、手写视觉层视为已编写、确认物化防并发改写 ([d0351e7](https://github.com/ArcReel/ArcReel/commit/d0351e7984a5233d1be47fafeea5b919d3607fe8))
* **stage-1:** 收敛审查循环——跳过集全程可用、集绑定失联不误读别集剧本、迁移边角进裁决 ([d162e6c](https://github.com/ArcReel/ArcReel/commit/d162e6c8da218bbcd7037ff7d059cc4f4bc6d59a))
* **stage-2:** 收敛审查循环——覆盖清单按集绑定读写、结构编辑防重复与误移除、迁移 v14→v15 边角进报告 ([a026fc4](https://github.com/ArcReel/ArcReel/commit/a026fc4a2cbb316789e6e8285ef1e94947469e2f))
* **tasks:** 取消路径的目标行查询经过 _scope_query ([9317ae4](https://github.com/ArcReel/ArcReel/commit/9317ae4690d3a54b96149f90e4d251d5adba9ce1)), closes [#2398](https://github.com/ArcReel/ArcReel/issues/2398)
* **tasks:** 退役 cancelling 的迁移级联取消排队下游，并收紧关停与取消文档的口径 ([1cf17bf](https://github.com/ArcReel/ArcReel/commit/1cf17bfaa447ac0d929e11e1789ee1619d373bb1)), closes [#2608](https://github.com/ArcReel/ArcReel/issues/2608)
* **task:** 下载失败任务重试的目标行查询经 _scope_query ([#2542](https://github.com/ArcReel/ArcReel/issues/2542)) ([5839ef3](https://github.com/ArcReel/ArcReel/commit/5839ef3bfb65a13a0f01fb697dad68509d3a02be)), closes [#2537](https://github.com/ArcReel/ArcReel/issues/2537)
* **text_backends:** 降级链识别 Instructor reask 崩溃并剥离 think 思考块 ([#2446](https://github.com/ArcReel/ArcReel/issues/2446)) ([93f1464](https://github.com/ArcReel/ArcReel/commit/93f14642506f13a6ee78c4b7c6d54ce3dfa8ad7c))
* **thumbnail:** ffmpeg/ffprobe 子进程按操作分档设置 deadline ([#2603](https://github.com/ArcReel/ArcReel/issues/2603)) ([2cfbd60](https://github.com/ArcReel/ArcReel/commit/2cfbd60e9eca4c399d42185080e1347ef6f8b479))
* **timeline:** 分镜列表徽标改按 pending_authoring 显示「待编写」，去掉「待生成」措辞 ([e95077b](https://github.com/ArcReel/ArcReel/commit/e95077bf09b4aa4cf0d3e259cb236abd58a325ce)), closes [#2543](https://github.com/ArcReel/ArcReel/issues/2543)
* **versions:** 统一快照路径解析与校验 ([#2600](https://github.com/ArcReel/ArcReel/issues/2600)) ([eec3c21](https://github.com/ArcReel/ArcReel/commit/eec3c21efc772acaec11890f772910221a29ef9e))
* **video:** 端点固定时长的模型可生成参考视频，TTS 旁白交付明示不支持 ([#2623](https://github.com/ArcReel/ArcReel/issues/2623)) ([301c8a3](https://github.com/ArcReel/ArcReel/commit/301c8a38eb7c95cdb5b3019c6ed7aa4ff73e03ef))


### ♻️ 重构

* **architecture:** 强制核心库与服务端分界 ([1a94371](https://github.com/ArcReel/ArcReel/commit/1a9437108335761a9649021f7269e266a9a1d988)), closes [#2592](https://github.com/ArcReel/ArcReel/issues/2592)
* **backends:** 拆分视频契约与运行支持 ([9d89cc8](https://github.com/ArcReel/ArcReel/commit/9d89cc84d8e955fb5a52517a45e2a0025926ea78)), closes [#2610](https://github.com/ArcReel/ArcReel/issues/2610)
* **endpoint:** 调用端点的校验、投影与端点测试按定义类型分派，媒体类型改读端点定义 ([31618e1](https://github.com/ArcReel/ArcReel/commit/31618e1e052c91a2ef029a8b7f58981ed07ac84f)), closes [#2547](https://github.com/ArcReel/ArcReel/issues/2547)
* **frontend:** API 模块抽出错误契约、共享类型与传输层 ([48f99a9](https://github.com/ArcReel/ArcReel/commit/48f99a95ea448b78bb9cc5debbddda1f872c0cb7)), closes [#2595](https://github.com/ArcReel/ArcReel/issues/2595)
* **frontend:** 将 src/pages 并入 components/pages，页面目录合一 ([fa760c5](https://github.com/ArcReel/ArcReel/commit/fa760c5669d9c70d642f4b0ba714e54cf684b467)), closes [#2594](https://github.com/ArcReel/ArcReel/issues/2594)
* **generation:** 执行器改由应用装配处注入，拆出重启自愈与续跑 ([fe1e15e](https://github.com/ArcReel/ArcReel/commit/fe1e15e2fcc4b3726154cce7e320741e1a991b8a)), closes [#2609](https://github.com/ArcReel/ArcReel/issues/2609)
* **migration:** v14→v15 集绑定只认规范剧本，删掉非规范绑定的改名与另存兜底 ([b74c2c1](https://github.com/ArcReel/ArcReel/commit/b74c2c1cc34b796352ea90eb238e0f5d0d21ee3c)), closes [#2561](https://github.com/ArcReel/ArcReel/issues/2561)
* **prompts:** 共享片段按媒体改名并内联单亲子片段 ([c345412](https://github.com/ArcReel/ArcReel/commit/c345412e8fb8df744e60fe1ca63c121594e74ac5)), closes [#2630](https://github.com/ArcReel/ArcReel/issues/2630)
* **prompts:** 模版 description 只写用途，取舍理由迁入提交说明 ([5c2e35e](https://github.com/ArcReel/ArcReel/commit/5c2e35e594dc9897422bedc3fa18053ccebc5861)), closes [#2631](https://github.com/ArcReel/ArcReel/issues/2631)
* **script:** 正式脚本成为唯一内容真相，退役条目指纹与转换预演并迁移存量项目 ([e2f4ea9](https://github.com/ArcReel/ArcReel/commit/e2f4ea91444ecc6a92e87c1b44cae3b9715f79b6)), closes [#2509](https://github.com/ArcReel/ArcReel/issues/2509)
* **settings:** 清理模版列表不可达的会话触发方分支 ([7c04d92](https://github.com/ArcReel/ArcReel/commit/7c04d92abfc0c279dcf148afc3fb6da053774cb1)), closes [#2629](https://github.com/ArcReel/ArcReel/issues/2629)
* **tasks:** 正式图像提交移到独立模块，删除绕环惰性代理 ([1d95ec6](https://github.com/ArcReel/ArcReel/commit/1d95ec654d9c7a3d14cdd4040aef92329beae47b)), closes [#2611](https://github.com/ArcReel/ArcReel/issues/2611)
* 按映射表把核心库与应用服务层搬入领域包 ([e00e28b](https://github.com/ArcReel/ArcReel/commit/e00e28b87ed5d0682de614d6988eee193d614682)), closes [#2591](https://github.com/ArcReel/ArcReel/issues/2591)


### 📚 文档

* **adr:** 0083 按各候选库的实际阻断条件重写，修正 APScheduler 并发评估 ([87388ec](https://github.com/ArcReel/ArcReel/commit/87388eca3f8f9c4d712657e7d4a0a99af20e3272))
* **adr:** 内容确认即把脚本规划转为正式脚本，提示词编写只填待编写分镜 ([5cce55e](https://github.com/ArcReel/ArcReel/commit/5cce55ecfb0535c7d08ed5657269c042b5a1a262)), closes [#2503](https://github.com/ArcReel/ArcReel/issues/2503)
* **adr:** 提示词模版 description 只写用途，共享片段门槛约束片段间引用，术语表新增「模版正文」 ([#2627](https://github.com/ArcReel/ArcReel/issues/2627)) ([38b4903](https://github.com/ArcReel/ArcReel/commit/38b4903c1ddebede5ce6145f4ac6b4d25aece01c)), closes [#2459](https://github.com/ArcReel/ArcReel/issues/2459)
* **adr:** 记录生成队列现阶段保持自研，术语表「取消」收窄为只对排队任务开放 ([f488f7f](https://github.com/ArcReel/ArcReel/commit/f488f7f71ee8dbe841a3d3ed7ccbbcfc9ddf3d38))
* **agent:** 内容修改在正式脚本上 patch，重跑脚本规划只用于整集重做并须经覆盖确认 ([97f0b92](https://github.com/ArcReel/ArcReel/commit/97f0b92a0a640499de32e7bae2b1214661b25dea)), closes [#2511](https://github.com/ArcReel/ArcReel/issues/2511)
* **comfyui:** 文档站新增自建 ComfyUI 的 workflow 接入指南 ([c8cac44](https://github.com/ArcReel/ArcReel/commit/c8cac44fd711e0c02cfb06ab5a01f3b0390bf278)), closes [#2559](https://github.com/ArcReel/ArcReel/issues/2559)
* **comfyui:** 登记 ComfyUI 端点与节点绑定术语并记录两份 ADR ([#2544](https://github.com/ArcReel/ArcReel/issues/2544)) ([6996754](https://github.com/ArcReel/ArcReel/commit/699675495451a757d69b6f9fbf57d4967925acd5))
* **contributing:** 说明在 worktree 与沙箱里运行闸门的方式 ([aab959a](https://github.com/ArcReel/ArcReel/commit/aab959abea34b1c3b0642c711891ce732c6c9acd))
* **market:** 文档站新增市场使用指南，供应商指南链到市场 ([032eb33](https://github.com/ArcReel/ArcReel/commit/032eb33d85912e6a7cda624314e195c0583aa2d6)), closes [#2498](https://github.com/ArcReel/ArcReel/issues/2498)
* **market:** 登记市场系术语并记录零服务端市场与安装记录 ADR ([#2479](https://github.com/ArcReel/ArcReel/issues/2479)) ([306c271](https://github.com/ArcReel/ArcReel/commit/306c2712e7226d335287273ab0295624b3d23f3b))
* **project-manager:** save_script 与 sync_episode_from_script 的文件名契约按规范名口径更正 ([8a12edf](https://github.com/ArcReel/ArcReel/commit/8a12edff38bc19cb777e4063d9b065e05c43458f)), closes [#2561](https://github.com/ArcReel/ArcReel/issues/2561)
* **prompts:** 对齐负向提示词与片段引用的术语口径 ([f2c3e90](https://github.com/ArcReel/ArcReel/commit/f2c3e90dddbc3f00bda25612d3bb831c254c6308)), closes [#2461](https://github.com/ArcReel/ArcReel/issues/2461) [#2463](https://github.com/ArcReel/ArcReel/issues/2463)
* **prompts:** 明确整段提示词模版与命名变体边界 ([88fd58b](https://github.com/ArcReel/ArcReel/commit/88fd58b5e7a25350c7bf61920456e65d331900aa)), closes [#2461](https://github.com/ArcReel/ArcReel/issues/2461)
* **readme:** add Fluxion AI to sponsors ([#2458](https://github.com/ArcReel/ArcReel/issues/2458)) ([79f6970](https://github.com/ArcReel/ArcReel/commit/79f697026ccf981c44f3650c29fbf8faa1e4463d))


### ↩️ 回滚

* **auth:** 移除认证关闭提示条，保留启动日志告警 ([#2613](https://github.com/ArcReel/ArcReel/issues/2613)) ([5fa907d](https://github.com/ArcReel/ArcReel/commit/5fa907de664d8e6b16caa4b63786dcfee6e4b828))

## [0.30.0](https://github.com/ArcReel/ArcReel/compare/v0.29.0...v0.30.0) (2026-09-10)

### 🌟 版本亮点

* **使用记录：** 设置页新增调用 KPI、趋势、费用构成与异常提示，支持筛选、翻页和深链查看单次调用的输入、响应与失败原因。
* **参考图提示词引用机制优化：** 分镜图与宫格图统一以「图N」指认；参考图按后端上限在入队前裁剪并显示提示，同时保留完整的产物依据与宫格记录。
* **脚本流程：** 脚本规划可机械转换为正式脚本，提示词保持待生成状态；草稿存在时不再因条目失效提示而从时间线整体消失。
* **错误反馈与兼容性：** 修正无效凭证、加载和刷新失败的反馈，并确保旧项目的视频版本在升级后仍可正常显示和预览。

### ✨ 新功能

* **prompt:** 分镜图与宫格图参考图统一以图N指认，反向尾词改为 Avoid 键 ([43e48c6](https://github.com/ArcReel/ArcReel/commit/43e48c6e412575f9c7c62776b7f0a1b4538c3cb8)), closes [#2179](https://github.com/ArcReel/ArcReel/issues/2179) [#2179](https://github.com/ArcReel/ArcReel/issues/2179)
* **reference:** 参考图裁剪改在入队前确认，移除不可达的用量警示展开 ([567b32e](https://github.com/ArcReel/ArcReel/commit/567b32e004b0fe7d9e7623042bb76d113e126639)), closes [#2427](https://github.com/ArcReel/ArcReel/issues/2427)
* **script:** 脚本规划机械转为正式脚本，提示词待生成 ([8f336e8](https://github.com/ArcReel/ArcReel/commit/8f336e81ce0ad0b979f088603816c1f3ddfaf8e0)), closes [#2176](https://github.com/ArcReel/ArcReel/issues/2176)
* **storyboard:** 参考图超限裁剪对用户与 Agent 可见 ([ca6a81e](https://github.com/ArcReel/ArcReel/commit/ca6a81e0fa963662fa5b924e1b21aa56cb96f71c))
* **usage:** 一次请求拿到用量总览的 KPI、趋势、构成与需要关注 ([ed62ff9](https://github.com/ArcReel/ArcReel/commit/ed62ff9f123ceefdc4f4c879fb89a1cde1e7a7b0)), closes [#2407](https://github.com/ArcReel/ArcReel/issues/2407)
* **usage:** 使用记录可按维度筛选并 keyset 翻页，详情返回完整输入与响应 ([d094d9c](https://github.com/ArcReel/ArcReel/commit/d094d9c3f72dd6ac266ccdf70464f819c332eb3e)), closes [#2406](https://github.com/ArcReel/ArcReel/issues/2406)
* **usage:** 供应商调用可追溯来源、任务和输入，取消不再记为失败 ([eef3374](https://github.com/ArcReel/ArcReel/commit/eef3374231b96d01d032b3f5cd77a1df4ed61529)), closes [#2402](https://github.com/ArcReel/ArcReel/issues/2402)
* **usage:** 失败调用落机器码与参数，原文保留 ([75e5898](https://github.com/ArcReel/ArcReel/commit/75e5898c460616a25d24dee674a4e036dfc2eab7)), closes [#2405](https://github.com/ArcReel/ArcReel/issues/2405)
* **usage:** 记账结算发项目事件，启动收口孤儿 pending 调用行 ([c79e24c](https://github.com/ArcReel/ArcReel/commit/c79e24c0fc36356b6db2f87c5c9296c87030d8ce)), closes [#2404](https://github.com/ArcReel/ArcReel/issues/2404)
* **usage:** 设置页改用使用记录区，逐次调用可筛选、可深链 ([b9163ec](https://github.com/ArcReel/ArcReel/commit/b9163ec3f634b58ba0e78ec9986a59d6bedfc5c6)), closes [#2408](https://github.com/ArcReel/ArcReel/issues/2408)
* **usage:** 设置页补趋势图、构成表与需要关注 ([369b476](https://github.com/ArcReel/ArcReel/commit/369b47626a35ffb65c64fae26d372bab94e70233)), closes [#2409](https://github.com/ArcReel/ArcReel/issues/2409)
* **usage:** 顶栏用量入口合并任务与费用，退役旧统计接口 ([433b7ce](https://github.com/ArcReel/ArcReel/commit/433b7ce423ae7de200336a39b54a41680102add6)), closes [#2410](https://github.com/ArcReel/ArcReel/issues/2410)


### 🐛 Bug 修复

* **agent-runtime:** 从 CLI init 消息解析 sdk_session_id，凭证无效时不再误报「SDK 会话创建超时」 ([#2371](https://github.com/ArcReel/ArcReel/issues/2371)) ([2a5c6fb](https://github.com/ArcReel/ArcReel/commit/2a5c6fbbd06c0fbb7e51717c89008faf915050dd))
* **agent:** base_url 收敛为存储值即调用值 ([833c390](https://github.com/ArcReel/ArcReel/commit/833c390d5e9999509719a85d8536f1e30c0c7538)), closes [#2359](https://github.com/ArcReel/ArcReel/issues/2359)
* **generation:** warnings 与条目状态正交，切分落格失败不再吞掉裁剪提示 ([594b69e](https://github.com/ArcReel/ArcReel/commit/594b69ee68a41b030868fbd1f129960a965ff8f7))
* **generation:** 持久化批次终态补 warnings，并把「可渲染」立为 warning 的不变量 ([c09ee1f](https://github.com/ArcReel/ArcReel/commit/c09ee1f87a97259a8891677ba4021f30b39cb212))
* **i18n:** 使用记录空态改用「使用记录」口径 ([c74e162](https://github.com/ArcReel/ArcReel/commit/c74e1629c93ddfaa4f4a9367469df8bb8d338a0a)), closes [#2416](https://github.com/ArcReel/ArcReel/issues/2416)
* **migration:** 旧视频版本记录补写类型化来源，升级后视频照常显示与预览 ([#2374](https://github.com/ArcReel/ArcReel/issues/2374)) ([11f77f8](https://github.com/ArcReel/ArcReel/commit/11f77f8f43a4ce21e59674cfe5b1e3bc8e9922cb))
* **prompt:** 提示词 YAML 序列化不再按 80 列折行 ([9009f2e](https://github.com/ArcReel/ArcReel/commit/9009f2ed50273b7632e31b32c6a0c5de9b86e479))
* **script-review:** 剧本文件顶层不是对象时条目时效返回 None ([87da8e2](https://github.com/ArcReel/ArcReel/commit/87da8e22150c322fb5530ff08ec72659f1e03391))
* **stage-1:** 收敛审查循环——凭证 base_url 归一迁移与端点拼接、宫格待生成分镜拒绝、机械转换并发与预演口径 ([e55b189](https://github.com/ArcReel/ArcReel/commit/e55b1893ee5edf0a4928aa5dee78cf3fd54728eb))
* **storyboard:** 参考图上限只裁实发与编号，产物依据与宫格记录仍按完整参考图集登记 ([5e4c52d](https://github.com/ArcReel/ArcReel/commit/5e4c52d04d4725fb7cfee75cdac16759fe744d42)), closes [#2414](https://github.com/ArcReel/ArcReel/issues/2414)
* **storyboard:** 参考图按图像后端上限裁剪后再编号，声明行不再指认没发出的图 ([d1951f7](https://github.com/ArcReel/ArcReel/commit/d1951f76313d9e8e20e46a8926127dd3653e6b92)), closes [#2414](https://github.com/ArcReel/ArcReel/issues/2414) [#2414](https://github.com/ArcReel/ArcReel/issues/2414)
* **storyboard:** 宫格任务失败时也带上整张宫格的 warning ([1840974](https://github.com/ArcReel/ArcReel/commit/18409749594b44fe2193f118c60d5af8bc1cc3fe))
* **timeline:** 剧本条目失效提示改读无准入的条目时效，草稿在场时不再整体消失 ([7c52e32](https://github.com/ArcReel/ArcReel/commit/7c52e32ef0eb3e1c0d87ab1d62a5d8cade4e6bde))
* **usage:** 审查循环整合——记账结算与启动收口的接线、分类与边界修复 ([91f7db1](https://github.com/ArcReel/ArcReel/commit/91f7db1ec53ea4f9b8b2a2348d82277e72a10b1c))
* **usage:** 审查收敛——取消可重试、加载失败与刷新时机修正、悬浮层与设置页口径对齐 ([6ccff07](https://github.com/ArcReel/ArcReel/commit/6ccff0706d4cef9acae5456a95e1d792c79e9ec1))
* **usage:** 成功率、日期与时长按语言统一，任务行目标标签对齐记账口径，刷新失败给提示 ([c4d608f](https://github.com/ArcReel/ArcReel/commit/c4d608fca385752573de23fcdddb9659c2f43e8a)), closes [#2428](https://github.com/ArcReel/ArcReel/issues/2428)
* **usage:** 补全续跑失败原因 ([91b5068](https://github.com/ArcReel/ArcReel/commit/91b506810f01f37661f52c10a1c7d4d31eee6c8f)), closes [#2417](https://github.com/ArcReel/ArcReel/issues/2417)
* **usage:** 设置页与悬浮层 KPI 的调用次数与失败数按界面语言格式化 ([6ed993d](https://github.com/ArcReel/ArcReel/commit/6ed993d5433de0c93d8e10e2912e21e3d96d5d45)), closes [#2431](https://github.com/ArcReel/ArcReel/issues/2431)
* **usage:** 进行中音频任务的分镜标签与记账口径一致，趋势图调用次数按界面语言 ([134c654](https://github.com/ArcReel/ArcReel/commit/134c65440b5d5bdc993e4a605410f438eb827dfa)), closes [#2428](https://github.com/ArcReel/ArcReel/issues/2428) [#2431](https://github.com/ArcReel/ArcReel/issues/2431)


### ♻️ 重构

* **config:** 任务类型内部标识符收敛为 generation_type ([d80bed1](https://github.com/ArcReel/ArcReel/commit/d80bed1a6eaaa3344dacee318b61c6a7ef3581f9)), closes [#1976](https://github.com/ArcReel/ArcReel/issues/1976)
* **skills:** 以价值判断精简 AFK 复盘并保留高质量报告 ([#2376](https://github.com/ArcReel/ArcReel/issues/2376)) ([b49a12e](https://github.com/ArcReel/ArcReel/commit/b49a12e31130faa8964af6f521384b34d013a6ed))
* **skills:** 以工程判断驱动 PR AI review 收敛 ([#2375](https://github.com/ArcReel/ArcReel/issues/2375)) ([67ec8ed](https://github.com/ArcReel/ArcReel/commit/67ec8ed0c49c25bc45be523505ac0cf7e43eb0ce))
* **usage:** resume 补账按 api_calls.task_id 反查调用行 ([5b87802](https://github.com/ArcReel/ArcReel/commit/5b8780266cda8734dcf14613e8eb37789ead4920)), closes [#2403](https://github.com/ArcReel/ArcReel/issues/2403)


### 📚 文档

* **agents:** Spec 只打 Spec 标签，细分 issue 统一称 ticket ([6717f0b](https://github.com/ArcReel/ArcReel/commit/6717f0b73b24074fa2920b48cf1d0bf9e026cdab))
* **research:** 修正图表库选型摘要中体积排序 ([f24136f](https://github.com/ArcReel/ArcReel/commit/f24136ff809e27b57017878e27cb6219142a7847)), closes [#2401](https://github.com/ArcReel/ArcReel/issues/2401)
* 合入使用记录投影 ADR、计费节词条与两份调研文档 ([57070c9](https://github.com/ArcReel/ArcReel/commit/57070c9a23ffa3e4e08385068d5786136a0c9e69)), closes [#2401](https://github.com/ArcReel/ArcReel/issues/2401)

## [0.29.0](https://github.com/ArcReel/ArcReel/compare/v0.28.0...v0.29.0) (2026-09-05)


### 🌟 版本亮点

* **Agent 记忆：** Agent 会记住你的偏好和项目的创作约定，跨会话生效；可在设置页查看和修改。
* **角色衍生：** 角色可登记换装、受伤等不同形态，脚本按剧情引用，生成时自动使用对应资产图。
* **供应商失败原因可查看：** 生成失败时直接显示供应商返回的拒绝原因，不再只有「未知错误」。
* **生成更省心：** 引用了未登记的角色会在生成前提示；视频时长选项按模型能力自动收窄；已有资产图不再重复生成。
* **对话体验改进：** 切回前台立即恢复连接；聊天附图自动压缩，大图不再卡住会话。


### ✨ 新功能

* **agent-memory:** 两级记忆目录派生与 AgentAccessPolicy 放行 ([02ec1ae](https://github.com/ArcReel/ArcReel/commit/02ec1aeecd1cce1433c364a661c04935359bf188)), closes [#2333](https://github.com/ArcReel/ArcReel/issues/2333)
* **agent-memory:** 创作 Agent 的笔记按项目与用户分开保存并在开场带上用户偏好 ([2e3d9ee](https://github.com/ArcReel/ArcReel/commit/2e3d9eecebf1fb55ad2141088523c357154671c3)), closes [#2336](https://github.com/ArcReel/ArcReel/issues/2336)
* **agent-memory:** 在设置页查看与编辑用户记忆和项目记忆 ([6b630e5](https://github.com/ArcReel/ArcReel/commit/6b630e565dd2237089e7307b17fb058da17ff928)), closes [#2338](https://github.com/ArcReel/ArcReel/issues/2338)
* **agent-memory:** 通过 API 列出、读写、删除与清空项目与用户两级记忆 ([80cab45](https://github.com/ArcReel/ArcReel/commit/80cab453ee6a49bcd83e605044f4d3e1e2c23e30)), closes [#2337](https://github.com/ArcReel/ArcReel/issues/2337)
* **archive:** 覆盖导入保留项目记忆 ([89c58e3](https://github.com/ArcReel/ArcReel/commit/89c58e33cfb40188225c708b9739a84437ea2c30)), closes [#2334](https://github.com/ArcReel/ArcReel/issues/2334)
* **draft-quarantine:** 隔离草稿信封带上版本位，无版本位的存量草稿按 v1 读 ([64c8b6d](https://github.com/ArcReel/ArcReel/commit/64c8b6d4fb0207719fdeddfd5df3124f0a783c44)), closes [#2329](https://github.com/ArcReel/ArcReel/issues/2329)
* **frontend:** 任务失败通知带上供应商拒因摘要 ([4f0c48a](https://github.com/ArcReel/ArcReel/commit/4f0c48ab2d1a5a2427f6f45683fbf12815777429)), closes [#2330](https://github.com/ArcReel/ArcReel/issues/2330)
* **generate:** 整集配音与宫格批量入队返回逐项任务映射，前端逐项标记占用 ([b018389](https://github.com/ArcReel/ArcReel/commit/b018389c0640dfc29a3b3c870741919285e77fe2)), closes [#1411](https://github.com/ArcReel/ArcReel/issues/1411)
* **generation:** 展示脱敏的供应商拒因 ([a786774](https://github.com/ArcReel/ArcReel/commit/a786774ccee2910ba76a23a4b2674b41082c6ccc)), closes [#1146](https://github.com/ArcReel/ArcReel/issues/1146)
* **generation:** 引用未登记或缺资产图时在生成入口阻断并列出名称 ([ece3234](https://github.com/ArcReel/ArcReel/commit/ece3234072ef130a75a4051401ccf1dd4950a389)), closes [#2341](https://github.com/ArcReel/ArcReel/issues/2341)
* **sse:** 切回前台立即重连事件流，不再等完剩余退避 ([89c5f9c](https://github.com/ArcReel/ArcReel/commit/89c5f9c2a2dec13b6738364beecc0e057915d522)), closes [#2304](https://github.com/ArcReel/ArcReel/issues/2304)
* **video-caps:** 统一服务端视频时长约束解析 ([3ad96e0](https://github.com/ArcReel/ArcReel/commit/3ad96e0ea05b9928f581a0e251d561ddae9a571f))
* **分集规划:** 按单集目标时长折算每集原文体量 ([9db8317](https://github.com/ArcReel/ArcReel/commit/9db83175061b5ad5565357c4b632212ced3f4ac2))
* **引用:** 脚本引用 @[角色/衍生] 与级联改名 ([d8665c0](https://github.com/ArcReel/ArcReel/commit/d8665c054d4872ef7b2a48de8cda1fdc094dc0b6)), closes [#2343](https://github.com/ArcReel/ArcReel/issues/2343)
* **角色衍生:** Agent 拆解时识别并登记衍生，脚本按剧情状态写 @[角色/衍生] ([1db0ed8](https://github.com/ArcReel/ArcReel/commit/1db0ed81895b11fac30259e44dfe558102790d9e)), closes [#2344](https://github.com/ArcReel/ArcReel/issues/2344)
* **角色衍生:** 两条生成路线按引用注入衍生资产图 ([e107f01](https://github.com/ArcReel/ArcReel/commit/e107f0101182310bc25d60c74f5abaf3db026d67)), closes [#2345](https://github.com/ArcReel/ArcReel/issues/2345)
* **角色:** 角色下可登记衍生并在角色卡浮层里管理 ([e68ca47](https://github.com/ArcReel/ArcReel/commit/e68ca47b3449016a34ce2b555fab7aa389b2c79c)), closes [#2340](https://github.com/ArcReel/ArcReel/issues/2340)
* **资产库:** 角色的衍生随本体整套进出全局资产库 ([549f2d5](https://github.com/ArcReel/ArcReel/commit/549f2d5420acc84f7541754a87757029380d677d)), closes [#2346](https://github.com/ArcReel/ArcReel/issues/2346)


### 🐛 Bug 修复

* **agent-credentials:** 火山方舟套餐补默认模型与建议模型，空模型不再报「未知错误」 ([#2370](https://github.com/ArcReel/ArcReel/issues/2370)) ([9352e9d](https://github.com/ArcReel/ArcReel/commit/9352e9d88f914df1078d4fd4325ee95a093558b7)), closes [#2324](https://github.com/ArcReel/ArcReel/issues/2324)
* **agent-memory:** 收敛记忆路径知识、补齐围栏两层与术语一致性 ([0c1d43a](https://github.com/ArcReel/ArcReel/commit/0c1d43aacf7e33635767067faa7eb65d756548c3)), closes [#2325](https://github.com/ArcReel/ArcReel/issues/2325)
* **agent-runtime:** 统一附加指令术语 ([6bf9177](https://github.com/ArcReel/ArcReel/commit/6bf9177a8fbf8d03508569e7f420c88f96dd27b4)), closes [#2335](https://github.com/ArcReel/ArcReel/issues/2335)
* **agent:** isolate inherited Claude auth tokens ([#2228](https://github.com/ArcReel/ArcReel/issues/2228)) ([7aa71d8](https://github.com/ArcReel/ArcReel/commit/7aa71d8ce9408c92ed9fc5b8ba879282ff5f63ee))
* **artifact-manifest:** Windows 下按二进制描述符算内容摘要并统一源文换行口径 ([a84749e](https://github.com/ArcReel/ArcReel/commit/a84749e8946211931ee126135cba16a5e6ec878e))
* **async:** async 路径上的同步读素材与 read_text 卸载到线程 ([09f760b](https://github.com/ArcReel/ArcReel/commit/09f760b2e96e458687c5037177a0f9096ad7470f)), closes [#2247](https://github.com/ArcReel/ArcReel/issues/2247)
* **audio:** DashScope 音频落盘改用 run_sync_transaction 结算取消 ([168a1dd](https://github.com/ArcReel/ArcReel/commit/168a1dd89a6e78995cfe01deb76108556873c03c)), closes [#2234](https://github.com/ArcReel/ArcReel/issues/2234)
* **audit:** 补齐收集口径并去掉第二次全量 parse ([#2274](https://github.com/ArcReel/ArcReel/issues/2274)) ([ebc8ae8](https://github.com/ArcReel/ArcReel/commit/ebc8ae85826abae26fa7289df24105618bb4e41c))
* **auth:** 避免 SSE 在 URL 暴露会话凭证 ([946b048](https://github.com/ArcReel/ArcReel/commit/946b048567670c969911e13e17d41ce518d14980))
* **chat-attachments:** 压缩附图并避免大消息挂死会话 ([7e55747](https://github.com/ArcReel/ArcReel/commit/7e5574706abb2b943f3998ea521a688c1d2af346)), closes [#2275](https://github.com/ArcReel/ArcReel/issues/2275)
* **ci:** release PR 无变化时 release-please 不再红 ([#2273](https://github.com/ArcReel/ArcReel/issues/2273)) ([c5c329d](https://github.com/ArcReel/ArcReel/commit/c5c329d67ac4f99c7e572b869065caede311becc))
* **compose-video:** 合成视频时自动定位 ffmpeg/ffprobe 并按 UTF-8 读取输出 ([99d1d03](https://github.com/ArcReel/ArcReel/commit/99d1d03688ddf36f3fcd0ecfb368eae140f71b26)), closes [#2271](https://github.com/ArcReel/ArcReel/issues/2271)
* **provider-detail:** 切换供应商后保存按钮不再被上一个供应商的在途请求卡住 ([8f45283](https://github.com/ArcReel/ArcReel/commit/8f452834a677c0d57836cd831b13be187e25047e)), closes [#2322](https://github.com/ArcReel/ArcReel/issues/2322)
* **providers:** 收敛 AI 审查反馈 ([e1409e3](https://github.com/ArcReel/ArcReel/commit/e1409e3658eeae10ab1b1e1171da201bde86f23e))
* **providers:** 译名缺键回退归一、详情页随语言重取、保存后刷新失败可见 ([12350af](https://github.com/ArcReel/ArcReel/commit/12350af5c3a1cd672bce010715e0088c3ec1856a)), closes [#2215](https://github.com/ArcReel/ArcReel/issues/2215)
* **providers:** 连接测试、检查更新与模型发现失败时不再回显 URL 里的凭证 ([5e7d68a](https://github.com/ArcReel/ArcReel/commit/5e7d68a50405f748a868880c7efa92850a26a3a5)), closes [#2328](https://github.com/ArcReel/ArcReel/issues/2328)
* **reference-video:** 台词记号紧跟对应动作落位，参考音频只取音色 ([#2315](https://github.com/ArcReel/ArcReel/issues/2315)) ([802eb54](https://github.com/ArcReel/ArcReel/commit/802eb54111d0b4f16ddbb066439c6286175d5300))
* **reference-video:** 收敛无归属旁白丢弃后的行内拼接与无声知会 ([30240f6](https://github.com/ArcReel/ArcReel/commit/30240f661f001144002787227b4000039b9074ba)), closes [#2264](https://github.com/ArcReel/ArcReel/issues/2264)
* **reference-video:** 无归属旁白不再下发视频模型 ([60ff1c5](https://github.com/ArcReel/ArcReel/commit/60ff1c53a48de2b9afec63274fb040738b2b155e)), closes [#2264](https://github.com/ArcReel/ArcReel/issues/2264)
* **script-plan:** 缺省源文仅读取本集派生内容 ([54ad6db](https://github.com/ArcReel/ArcReel/commit/54ad6db42598ee46ad1cd88a7a7845f34a27f750)), closes [#2270](https://github.com/ArcReel/ArcReel/issues/2270)
* **settings:** 修正密钥框可访问名并复用公共复制按钮 ([ec0babb](https://github.com/ArcReel/ArcReel/commit/ec0babb718f2c7e20021ce373181a27637302fdd)), closes [#2318](https://github.com/ArcReel/ArcReel/issues/2318)
* **skills:** 收紧 Agent 工作流边界 ([#2260](https://github.com/ArcReel/ArcReel/issues/2260)) ([956758f](https://github.com/ArcReel/ArcReel/commit/956758f4f4f43c1df03a7081fc62a831f52f44e9))
* **tool-runtime:** agent 入参非 str 走降级而非 internal_error，类型标注按实际契约收敛 ([e37a72e](https://github.com/ArcReel/ArcReel/commit/e37a72ebb0687ae2717c31b47dba6058759492a4)), closes [#2229](https://github.com/ArcReel/ArcReel/issues/2229) [#2236](https://github.com/ArcReel/ArcReel/issues/2236)
* **video-backends:** 脱敏轮询与取结果错误 ([1fe476e](https://github.com/ArcReel/ArcReel/commit/1fe476e6e28eacdc58bb47a91efbf3cd203c0610)), closes [#2317](https://github.com/ArcReel/ArcReel/issues/2317)
* **video-caps,sse:** 集成修复——脏 resolution 收口、能力端点真实 resolver 覆盖、SSE 退避归零时机与约束在途禁选 ([30e457f](https://github.com/ArcReel/ArcReel/commit/30e457f5819deee60cec915657fab5642ade92c7)), closes [#1453](https://github.com/ArcReel/ArcReel/issues/1453) [#1541](https://github.com/ArcReel/ArcReel/issues/1541) [#2202](https://github.com/ArcReel/ArcReel/issues/2202)
* **video-workflow:** 避免重复生成已有资产图 ([2108c1f](https://github.com/ArcReel/ArcReel/commit/2108c1fcb1020ae942504d7392d16f067ad9626a)), closes [#1980](https://github.com/ArcReel/ArcReel/issues/1980)
* **workflow-state:** 手动预拆分的 source/episode_N.txt 在无原文时视为源文，路线直达逐集脚本规划 ([#2368](https://github.com/ArcReel/ArcReel/issues/2368)) ([b8a1aff](https://github.com/ArcReel/ArcReel/commit/b8a1aff1d5bab74d3e48ded8f98bac612d2c325f)), closes [#2366](https://github.com/ArcReel/ArcReel/issues/2366)
* **角色衍生:** 衍生资产图的完成事件、预览重复告警与两处替身失真 ([6d6eb1b](https://github.com/ArcReel/ArcReel/commit/6d6eb1bad345de59220c6b56d7444c2c8ceb6b38)), closes [#2342](https://github.com/ArcReel/ArcReel/issues/2342) [#2343](https://github.com/ArcReel/ArcReel/issues/2343)
* **角色:** 衍生表在迁移与覆盖写时不再被抹掉 ([060456c](https://github.com/ArcReel/ArcReel/commit/060456c7d390b26cbcb166d99fbb75fa078f9110)), closes [#2339](https://github.com/ArcReel/ArcReel/issues/2339) [#2340](https://github.com/ArcReel/ArcReel/issues/2340) [#2341](https://github.com/ArcReel/ArcReel/issues/2341)
* **资产指纹/提示词/资产库:** 媒体子目录软链、资产块尖括号与库删图时序 ([3bff63d](https://github.com/ArcReel/ArcReel/commit/3bff63d4a1542d7bc183fab18886f8c22fdaae63)), closes [#2344](https://github.com/ArcReel/ArcReel/issues/2344) [#2345](https://github.com/ArcReel/ArcReel/issues/2345) [#2346](https://github.com/ArcReel/ArcReel/issues/2346) [#2362](https://github.com/ArcReel/ArcReel/issues/2362)
* **资产指纹:** 项目媒体指纹扫描递归下探，覆盖角色衍生资产图 ([f9598e5](https://github.com/ArcReel/ArcReel/commit/f9598e5d28904924ca23629e6523a0008958485a)), closes [#2362](https://github.com/ArcReel/ArcReel/issues/2362)


### ⚡ 性能优化

* **projects:** 项目列表改用登记口径统计产物，不再逐项目哈希图片 ([#2277](https://github.com/ArcReel/ArcReel/issues/2277)) ([b424f7c](https://github.com/ArcReel/ArcReel/commit/b424f7c8d4d10e496d3330f1dd6a487277e2c534))


### ♻️ 重构

* **agent-memory:** 收敛索引超限口径并修掉记忆文件柜的两处过期读 ([3520606](https://github.com/ArcReel/ArcReel/commit/352060639e7c73918df565b75e4d592097006a86)), closes [#2336](https://github.com/ArcReel/ArcReel/issues/2336) [#2337](https://github.com/ArcReel/ArcReel/issues/2337) [#2338](https://github.com/ArcReel/ArcReel/issues/2338)
* **assets:** 收拢已登记引用名的构造入口 ([ae11ef3](https://github.com/ArcReel/ArcReel/commit/ae11ef33ccfbdae54d2047d9ff9e94b8da0008c0)), closes [#2339](https://github.com/ArcReel/ArcReel/issues/2339)
* **basedpyright:** 开启 unused-function 与 unreachable 两条规则并清零存量 ([34ef11f](https://github.com/ArcReel/ArcReel/commit/34ef11f1a095d0f28e9ccd995067b82c60f9578d)), closes [#2237](https://github.com/ArcReel/ArcReel/issues/2237)
* **episode-planner:** 统一派生源文路径来源 ([6377f8b](https://github.com/ArcReel/ArcReel/commit/6377f8b0ec2582cdd7aea6da6a5cfd2d728090f0)), closes [#2316](https://github.com/ArcReel/ArcReel/issues/2316)


### 📚 文档

* **adr:** 记录浏览器原生请求的凭证载体决策并补齐相关词条 ([#1541](https://github.com/ArcReel/ArcReel/issues/1541)) ([965e294](https://github.com/ArcReel/ArcReel/commit/965e294e78ca02a6d24a6294e1f1348f4f40f4fc))
* **agent-memory:** 入库 Agent 记忆词条、两级落盘 ADR 与调研笔记 ([7692798](https://github.com/ArcReel/ArcReel/commit/7692798ba612019d0f4134613b0116ad582fab33)), closes [#2332](https://github.com/ArcReel/ArcReel/issues/2332)
* **contributing:** 测试替身规则改为可核对判据，仓库内依赖对象用真实实例 ([c2177de](https://github.com/ArcReel/ArcReel/commit/c2177dec8787623f96834f61f9f00f129f226147))
* **frontend:** mono kicker 固定英文不进 i18n，回收两个 kicker 翻译 key ([#2272](https://github.com/ArcReel/ArcReel/issues/2272)) ([22f63bc](https://github.com/ArcReel/ArcReel/commit/22f63bc813405f95504a2c0d102e026292f7c002))
* **testing:** mutmut runbook 回填选模块规则、已走查模块表、曳光弹步骤，普查脚本进 scripts/ ([#2365](https://github.com/ArcReel/ArcReel/issues/2365)) ([8e22155](https://github.com/ArcReel/ArcReel/commit/8e22155f76a63887539f095bff6f69edb12b531e))
* **testing:** mutmut runbook 第三层「等价变异体被杀」先新进程复核区分判定错误与整轮作废 ([#2354](https://github.com/ArcReel/ArcReel/issues/2354)) ([efd483b](https://github.com/ArcReel/ArcReel/commit/efd483bba80525b82f478d82b2950da9c23ce43b))
* **testing:** 固化 mutmut 变异测试 runbook、三层验收比对脚本与独立依赖组 ([#2285](https://github.com/ArcReel/ArcReel/issues/2285)) ([1b6a0c2](https://github.com/ArcReel/ArcReel/commit/1b6a0c2bea3c3137707ebc8aec4519454407fdc2))
* **triage:** 记录逐模型输出 token 上限表为 out-of-scope ([#2269](https://github.com/ArcReel/ArcReel/issues/2269)) ([aacf2c6](https://github.com/ArcReel/ArcReel/commit/aacf2c606ec20ad91fc8005cfed46d98ce1ba207))
* 登记文风与抑制注释规范 ([bea1393](https://github.com/ArcReel/ArcReel/commit/bea13931ec61841051f0532328bf604fc2ebdc89))

## [0.28.0](https://github.com/ArcReel/ArcReel/compare/v0.27.0...v0.28.0) (2026-08-30)


### 🌟 版本亮点

* **接入更多视频服务：** 在设置页即可创建、导入和测试自定义调用端点，并预览实际请求与生成结果；Agent 还能根据服务商文档协助完成配置。视频下载中断后可直接继续，无需重新生成或重复计费。
* **用你习惯的 Agent 创作：** 即使不使用内嵌 Agent，也能按界面引导接入外部 Agent；接入后可安全地查看项目、规划和维护内容，并完成整套创作流程。
* **脚本与提示词更好改：** 修改脚本中的少量内容时，只重新生成受影响的部分，其他提示词、备注、转场和已有产物会保留；还可查看、复制模型实际收到的最终提示词，或切换到纯文本编辑。
* **创作意图更容易表达：** 可设置单集目标时长，让脚本规划更贴合预期体量；参考生视频流程新增场景引用提醒，角色声音也可选择按描述保持一致或使用参考音频。
* **长任务进度一目了然：** 后台任务会实时显示排队、运行和总耗时；长时间的文本与媒体生成会保留任务状态，遇到中断后也能继续处理，减少从头再来的等待。


### ✨ 新功能

* **agent:** Agent 辅助适配自定义调用端点 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([e7c3b27](https://github.com/ArcReel/ArcReel/commit/e7c3b278e20db5cd1e2174f3a2a4c9f180af3e25)), closes [#2162](https://github.com/ArcReel/ArcReel/issues/2162)
* **agent:** publish external Agent installation guide ([465ecc0](https://github.com/ArcReel/ArcReel/commit/465ecc0c7bab51926ac84805b4f9f5a76698a76b)), closes [#2076](https://github.com/ArcReel/ArcReel/issues/2076)
* **agent:** return complete workflow tool results ([165888e](https://github.com/ArcReel/ArcReel/commit/165888e048c7ef8fb171e5b27b7e64845aed4172)), closes [#2064](https://github.com/ArcReel/ArcReel/issues/2064)
* **agent:** support revisioned draft workflows ([8869763](https://github.com/ArcReel/ArcReel/commit/8869763232bddf664c3bce30721067f236044deb)), closes [#2070](https://github.com/ArcReel/ArcReel/issues/2070)
* **agent:** unify episode script edit operations ([62d4d29](https://github.com/ArcReel/ArcReel/commit/62d4d29e532a0a28b82788aa6de7cdda139474f2)), closes [#2069](https://github.com/ArcReel/ArcReel/issues/2069)
* **agent:** unify step1 text generation across agent hosts ([e8f7e7b](https://github.com/ArcReel/ArcReel/commit/e8f7e7b777eb4280d757268877f2f5c1da665454)), closes [#2068](https://github.com/ArcReel/ArcReel/issues/2068)
* **custom-endpoint:** 实现声明式视频运行时与下载续跑 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([3083ceb](https://github.com/ArcReel/ArcReel/commit/3083ceb791f4e2aaa78d3a3ee2e07c116fec10ee)), closes [#2156](https://github.com/ArcReel/ArcReel/issues/2156)
* **custom-endpoint:** 端点测试三端点与连通性检查更名 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([1f2584d](https://github.com/ArcReel/ArcReel/commit/1f2584d5e16d23893c0414507dbc7ffa4b75e0b2)), closes [#2157](https://github.com/ArcReel/ArcReel/issues/2157)
* **custom-endpoint:** 自定义调用端点实体存储与 CRUD/validate API ([45143e3](https://github.com/ArcReel/ArcReel/commit/45143e3d38a416dddd4ad970b79438c76723c480)), closes [#2154](https://github.com/ArcReel/ArcReel/issues/2154)
* **custom-endpoint:** 补全测试连接素材与结果预览 ([527f09b](https://github.com/ArcReel/ArcReel/commit/527f09b30fa0f3820b313144ea757b3a4f515b13)), closes [#2224](https://github.com/ArcReel/ArcReel/issues/2224)
* **custom-provider:** validate 对 auth 值中疑似字面凭证给出 warning [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([2aa254c](https://github.com/ArcReel/ArcReel/commit/2aa254cd03867667c91942e73fe68cd6f0f71033))
* **custom-provider:** 内置调用端点支持随版声明式定义 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([44e30e3](https://github.com/ArcReel/ArcReel/commit/44e30e3c46078fe02fe171f6930ae863efb0743c)), closes [#2158](https://github.com/ArcReel/ArcReel/issues/2158)
* **custom-provider:** 实现声明式模板渲染与响应提取 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([5a0d0ba](https://github.com/ArcReel/ArcReel/commit/5a0d0bae431303476c11b03938cf3bf82773d97b)), closes [#2153](https://github.com/ArcReel/ArcReel/issues/2153)
* **custom-provider:** 收编 newapi / v2 / minimax 为随版声明式视频端点 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([7c61c07](https://github.com/ArcReel/ArcReel/commit/7c61c078812fd1206cd2a232d234d0ce098c1059)), closes [#2159](https://github.com/ArcReel/ArcReel/issues/2159)
* **custom-provider:** 自定义调用端点定义格式 schema 与共享校验器 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([36cb7b4](https://github.com/ArcReel/ArcReel/commit/36cb7b4dce73324a1622552d59af634f374c5d83)), closes [#2152](https://github.com/ArcReel/ArcReel/issues/2152)
* **frontend:** make embedded agent credentials optional ([75211c8](https://github.com/ArcReel/ArcReel/commit/75211c885e4f555615d26d774c76aac092a5dd2d)), closes [#2065](https://github.com/ArcReel/ArcReel/issues/2065)
* **frontend:** 后台任务展示已运行/已等待时长与总耗时 ([9f9585f](https://github.com/ArcReel/ArcReel/commit/9f9585fca640e8d70161c0d1fb1f8475cb9630f9)), closes [#2014](https://github.com/ArcReel/ArcReel/issues/2014) [#2014](https://github.com/ArcReel/ArcReel/issues/2014)
* **frontend:** 新增外部智能体接入引导 ([2f2e944](https://github.com/ArcReel/ArcReel/commit/2f2e944647f9699a99591bdb93593abac2587105)), closes [#2078](https://github.com/ArcReel/ArcReel/issues/2078)
* **frontend:** 记住智能体栏开合偏好 ([a676edb](https://github.com/ArcReel/ArcReel/commit/a676edbdc31a59e85f8f3702a8f3007543ae96a3)), closes [#2066](https://github.com/ArcReel/ArcReel/issues/2066)
* **i18n:** 模型目录与用量统计的名称跟随界面语言 ([eb952f9](https://github.com/ArcReel/ArcReel/commit/eb952f903ef39c9123034bab756a32f982f0e91f)), closes [#1761](https://github.com/ArcReel/ArcReel/issues/1761)
* **i18n:** 模型选择器显示模型译名，系统配置的供应商名跟随语言 ([a911138](https://github.com/ArcReel/ArcReel/commit/a911138930313454d4935de2ad425f79e375a5fb)), closes [#2203](https://github.com/ArcReel/ArcReel/issues/2203)
* **mcp:** add safe project entry tools ([52a781c](https://github.com/ArcReel/ArcReel/commit/52a781c72a403346b7543e3e7513aaa5118ebc7a)), closes [#2074](https://github.com/ArcReel/ArcReel/issues/2074)
* **mcp:** expose authenticated remote endpoint ([5d2612f](https://github.com/ArcReel/ArcReel/commit/5d2612fe7219c7ab781fe7a0b195cc626798ab0c)), closes [#2067](https://github.com/ArcReel/ArcReel/issues/2067)
* **mcp:** expose planning and maintenance tools ([8c1d523](https://github.com/ArcReel/ArcReel/commit/8c1d523d222dcc0c0c947de197f512b125c7fd78)), closes [#2072](https://github.com/ArcReel/ArcReel/issues/2072)
* **mcp:** expose safe revisioned content readers ([609e33d](https://github.com/ArcReel/ArcReel/commit/609e33da7c7f97750c8d7252537afe7307396d35)), closes [#2073](https://github.com/ArcReel/ArcReel/issues/2073)
* **media:** unify video generation targets ([b4724fe](https://github.com/ArcReel/ArcReel/commit/b4724fedf83d9c7bf3ca8cd0b8288768f1178556)), closes [#2079](https://github.com/ArcReel/ArcReel/issues/2079)
* **media:** 统一宿主无关的持久媒体批次 ([96ae7fb](https://github.com/ArcReel/ArcReel/commit/96ae7fb11681f456c0eceea9cd10889cbffafeec)), closes [#2075](https://github.com/ArcReel/ArcReel/issues/2075)
* **prompt:** 提示词最终文本预览与纯文本形态编写 ([30faa29](https://github.com/ArcReel/ArcReel/commit/30faa29f5beac7cf9c5452f9b6ffe531ceb28e2c)), closes [#2177](https://github.com/ArcReel/ArcReel/issues/2177)
* **queue:** add durable generation batch controls ([d53e4a9](https://github.com/ArcReel/ArcReel/commit/d53e4a9f378f82b051f35ba4823192aa3a036960)), closes [#2071](https://github.com/ArcReel/ArcReel/issues/2071)
* **queue:** enqueue long-running text generation ([b8302b6](https://github.com/ArcReel/ArcReel/commit/b8302b668b7fbf36aea761895c1ec95e283725c9)), closes [#2080](https://github.com/ArcReel/ArcReel/issues/2080)
* **script:** 参考生视频加入场景引用规则与未引用场景的读时提示 ([112476b](https://github.com/ArcReel/ArcReel/commit/112476b96af16b5b846acdd61d433653c0d9b9c4)), closes [#2181](https://github.com/ArcReel/ArcReel/issues/2181)
* **script:** 脚本规划指纹按条目比对，提示词编写增量合并保留未变条目 ([54d0b7e](https://github.com/ArcReel/ArcReel/commit/54d0b7efba1d8f6a71e91c62f18fcd999c9971ae)), closes [#2175](https://github.com/ArcReel/ArcReel/issues/2175)
* **settings:** 自定义调用端点设置页 UI [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([17fc6fd](https://github.com/ArcReel/ArcReel/commit/17fc6fdd1b9460016206d287d9fd0d57dd19f0ec)), closes [#2161](https://github.com/ArcReel/ArcReel/issues/2161)
* **skills:** add explicit ArcReel MCP setup skill ([9cde9be](https://github.com/ArcReel/ArcReel/commit/9cde9bea6a5bb19f74ce681eb928214793bff3f9)), closes [#2077](https://github.com/ArcReel/ArcReel/issues/2077)
* **skills:** add portable ArcReel workflow skill ([94ef4e8](https://github.com/ArcReel/ArcReel/commit/94ef4e88fe3af473afda633b2ae9714c5d3de193)), closes [#2081](https://github.com/ArcReel/ArcReel/issues/2081)
* **video:** 视频轮询统一失败预算与全局超时设置 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([7e91372](https://github.com/ArcReel/ArcReel/commit/7e91372ddde263548d6b147766c7839c2541e455)), closes [#2155](https://github.com/ArcReel/ArcReel/issues/2155)
* **video:** 纯文生请求在不支持的模型上提交前被拦下 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([fa04928](https://github.com/ArcReel/ArcReel/commit/fa049282d6315f7c6ba08200d1a0b243bfd0dc3b)), closes [#2160](https://github.com/ArcReel/ArcReel/issues/2160)
* **voice:** 角色声音绑定方式改为项目设置，默认按声音描述约束 ([d3cd1b6](https://github.com/ArcReel/ArcReel/commit/d3cd1b6f1029a355c66f6665df54d08b639f1d1e)), closes [#2180](https://github.com/ArcReel/ArcReel/issues/2180)
* **项目设置:** 新增可选的单集目标时长，脚本规划按它把握整集体量 ([279ff5a](https://github.com/ArcReel/ArcReel/commit/279ff5a40f5f302d76b6c038ef4eeeef9a5ef646)), closes [#2178](https://github.com/ArcReel/ArcReel/issues/2178)


### 🐛 Bug 修复

* address stage integration review findings ([6cd3d44](https://github.com/ArcReel/ArcReel/commit/6cd3d44407b7e19210d5b7437c2e4efbab7ba39b))
* **agent:** 优化外部 Agent 接入引导与 skills 分发 [Spec [#2062](https://github.com/ArcReel/ArcReel/issues/2062)] ([#2149](https://github.com/ArcReel/ArcReel/issues/2149)) ([c9a50fd](https://github.com/ArcReel/ArcReel/commit/c9a50fddf83f6109e96f2eea92759c63956d23dd))
* **custom-endpoints:** 按阶段归档测试连接响应 ([5b152f6](https://github.com/ArcReel/ArcReel/commit/5b152f6933b3c0e285418a7993f110693428218b)), closes [#2186](https://github.com/ArcReel/ArcReel/issues/2186)
* **custom-endpoints:** 收敛审查反馈 ([5df8174](https://github.com/ArcReel/ArcReel/commit/5df817459a5eca03e35e08ac77071ee8b8d3c9a4))
* **custom-endpoints:** 本地化模板渲染诊断 ([81c8fbf](https://github.com/ArcReel/ArcReel/commit/81c8fbfa9d2622a76a9d88c4d8c59d05e66c8759)), closes [#2187](https://github.com/ArcReel/ArcReel/issues/2187)
* **custom-endpoint:** text_to_video 由必需图输入单一推导，删掉重复的键前缀常量 ([6117f43](https://github.com/ArcReel/ArcReel/commit/6117f4372ce3dced272fc149e5d877356bde35d1)), closes [#2154](https://github.com/ArcReel/ArcReel/issues/2154) [#2158](https://github.com/ArcReel/ArcReel/issues/2158) [#2160](https://github.com/ArcReel/ArcReel/issues/2160)
* **custom-provider:** 收敛 JSONPath 求值异常 ([6cb7e25](https://github.com/ArcReel/ArcReel/commit/6cb7e25cd895f7bfc3698c146ec21784ef80f550)), closes [#2188](https://github.com/ArcReel/ArcReel/issues/2188)
* **frontend:** 列表分隔符随语言输出、轮询超时输入口径统一 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([641f638](https://github.com/ArcReel/ArcReel/commit/641f6382fab80648e73a1a602e73f3ab98b1e944))
* **frontend:** 界面语言切换后重取模型目录 ([36fef00](https://github.com/ArcReel/ArcReel/commit/36fef009430ac0a999ae5eacb6816b685ac5d4af)), closes [#2194](https://github.com/ArcReel/ArcReel/issues/2194)
* **frontend:** 设置页侧栏「调用端点」栏位移到 Agent 下方 ([0d72b5a](https://github.com/ArcReel/ArcReel/commit/0d72b5a98f81d2d34991eeaed7c3012c0d27990e))
* **frontend:** 设置页模型桶与端点表单文案校对修订 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([de1192a](https://github.com/ArcReel/ArcReel/commit/de1192a7bd21ee75e983cc9c42e99e921f27ad5c))
* **frontend:** 轮询超时输入保留字符串编辑态，失焦解析取整 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([1a30b3c](https://github.com/ArcReel/ArcReel/commit/1a30b3c2b819773bdde19820df938d0677af8fb9))
* **i18n:** 导入提示按 Spec 命名改为「定义 JSON 文件」 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([#2190](https://github.com/ArcReel/ArcReel/issues/2190)) ([50aa713](https://github.com/ArcReel/ArcReel/commit/50aa7134899d60ca2ce91723098eec539ea795fe)), closes [#2161](https://github.com/ArcReel/ArcReel/issues/2161)
* **i18n:** 收敛声音绑定方式与提示词预览的用户文案 ([#2201](https://github.com/ArcReel/ArcReel/issues/2201)) ([ad6ea24](https://github.com/ArcReel/ArcReel/commit/ad6ea2472a55509f58e0308d00748fe1f4e7fefd))
* **integration:** consolidate stage 3 review findings ([9d74105](https://github.com/ArcReel/ArcReel/commit/9d741057fab537f21e4896a6b785e59a1314739e))
* **mcp:** complete durable polling descriptions ([ef3d4e8](https://github.com/ArcReel/ArcReel/commit/ef3d4e800f1b0e13ffded1bd392d7b592e7ab47a)), closes [#2117](https://github.com/ArcReel/ArcReel/issues/2117)
* **mcp:** defer upload cancellation until source settles ([5a5275e](https://github.com/ArcReel/ArcReel/commit/5a5275e0629d4d2c2275680dd67ac963669db775)), closes [#2087](https://github.com/ArcReel/ArcReel/issues/2087)
* **mcp:** document remote media polling contract ([1ffdaed](https://github.com/ArcReel/ArcReel/commit/1ffdaed41e8a29d8c5c9c5c7e4f1e8d2e002c6c0)), closes [#2115](https://github.com/ArcReel/ArcReel/issues/2115)
* **mcp:** integrate stage review findings ([1dc838d](https://github.com/ArcReel/ArcReel/commit/1dc838d46c2cbaa6be01408b1b12fea036dbf231))
* **mcp:** 远程 MCP 外部接入零配置 [[#2221](https://github.com/ArcReel/ArcReel/issues/2221)] ([#2222](https://github.com/ArcReel/ArcReel/issues/2222)) ([82c99e2](https://github.com/ArcReel/ArcReel/commit/82c99e2dc1f2d9e1e0570f42fb128743048edb22))
* **media:** align durable batch contracts ([6389b04](https://github.com/ArcReel/ArcReel/commit/6389b04e571e62756d89a4027b60e3d7b2702fd1)), closes [#2105](https://github.com/ArcReel/ArcReel/issues/2105)
* **migrations:** v7→v8 草稿改名与激活预检合并为一个前置只读段 ([cefbbc7](https://github.com/ArcReel/ArcReel/commit/cefbbc7a06a5ba53cb3cdff60b721ba8c54149bb)), closes [#2197](https://github.com/ArcReel/ArcReel/issues/2197)
* **project:** 修复脚本规划产物在项目升级后整份清单读不出来 ([5c6e9ad](https://github.com/ArcReel/ArcReel/commit/5c6e9ad940551bb44fac64713763aee34d8a2cd4)), closes [#2199](https://github.com/ArcReel/ArcReel/issues/2199)
* **queue:** clean migration-rejected text batches ([7cd3f1f](https://github.com/ArcReel/ArcReel/commit/7cd3f1f54dd0ba121c2c9f630e76265b0c22ff8e)), closes [#2110](https://github.com/ArcReel/ArcReel/issues/2110)
* **queue:** compensate cancelled episode commits ([78dd785](https://github.com/ArcReel/ArcReel/commit/78dd785b6615d15cf53ea56c767e9d18e5f9dbcb)), closes [#2113](https://github.com/ArcReel/ArcReel/issues/2113)
* **queue:** conditionally clean fresh batches ([7225e7a](https://github.com/ArcReel/ArcReel/commit/7225e7a556a76d03932d4cbb40f0605db55ad75b)), closes [#2111](https://github.com/ArcReel/ArcReel/issues/2111)
* **queue:** 分镜图入队即拒绝非文本 scene，与渲染判据同源 ([5a60552](https://github.com/ArcReel/ArcReel/commit/5a605526349fdd5687e1e0f1cf7720acc956b196)), closes [#2195](https://github.com/ArcReel/ArcReel/issues/2195)
* **script:** 存量剧本条目指纹按整集指纹读时回填 ([4328b42](https://github.com/ArcReel/ArcReel/commit/4328b4284692ab95852383b527e0c222c6710fed)), closes [#2196](https://github.com/ArcReel/ArcReel/issues/2196)
* **script:** 容忍类 warning 进入草稿违约报告与晋升回执 ([44bfec9](https://github.com/ArcReel/ArcReel/commit/44bfec94c660a14c638df07de6e670464c364e64)), closes [#2198](https://github.com/ArcReel/ArcReel/issues/2198)
* **script:** 避免基线指纹阻塞事件循环 ([a3b8340](https://github.com/ArcReel/ArcReel/commit/a3b8340a3fb505bd5942accd111c14cf23c7fd3c)), closes [#2088](https://github.com/ArcReel/ArcReel/issues/2088)
* **settings:** protect endpoint definitions and recovery links ([070c7cf](https://github.com/ArcReel/ArcReel/commit/070c7cf9d6b9a9ba4285e83a3e106c939703851a)), closes [#2225](https://github.com/ArcReel/ArcReel/issues/2225)
* **skills:** complete two-skill onboarding ([fab0d6c](https://github.com/ArcReel/ArcReel/commit/fab0d6ce6963531df8392221dd1c141ca998ad04)), closes [#2106](https://github.com/ArcReel/ArcReel/issues/2106)
* **stage-1:** 收敛审查循环的术语残留、错误文案与测试覆盖 ([b43a274](https://github.com/ArcReel/ArcReel/commit/b43a27450a8dba5047cbe6eeded7f75b3eeba8c2)), closes [#2173](https://github.com/ArcReel/ArcReel/issues/2173) [#2014](https://github.com/ArcReel/ArcReel/issues/2014)
* **stage-1:** 收敛审查循环的目录译名重取、子智能体 references 引用与注释措辞 ([bd465fa](https://github.com/ArcReel/ArcReel/commit/bd465fa5083949cb095473db55ca2ea910214539))
* **stage-2:** 提示词形态切换在渲染不出最终文本时不切换并就地报因 ([0d57b9b](https://github.com/ArcReel/ArcReel/commit/0d57b9b16604467512684ab2fe8a3c5d0e868401)), closes [#2177](https://github.com/ArcReel/ArcReel/issues/2177)
* **stage-3:** 收编审查循环的规则口径、目录刷新与注释修正 ([dce1828](https://github.com/ArcReel/ArcReel/commit/dce18285f37b828e683ea49402678a5af0e1d018)), closes [#2181](https://github.com/ArcReel/ArcReel/issues/2181) [#2194](https://github.com/ArcReel/ArcReel/issues/2194) [#2197](https://github.com/ArcReel/ArcReel/issues/2197)
* **stage:** apply AI review feedback ([eecf876](https://github.com/ArcReel/ArcReel/commit/eecf8769bed34e7c082380102cfed15c7b18a88e)), closes [#2137](https://github.com/ArcReel/ArcReel/issues/2137)
* **stage:** 收敛 stage 1 审查反馈 ([82e2870](https://github.com/ArcReel/ArcReel/commit/82e2870838c571486696440317131d219702981c))
* **stage:** 收敛 stage 1 的 AI 审查意见 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([44d22bf](https://github.com/ArcReel/ArcReel/commit/44d22bfaa5e270bb53df8becdfb3c441879d9312)), closes [#2152](https://github.com/ArcReel/ArcReel/issues/2152) [#2155](https://github.com/ArcReel/ArcReel/issues/2155)
* **stage:** 收敛 stage-3 集成期 AI 审查修复 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([20d07be](https://github.com/ArcReel/ArcReel/commit/20d07be22168058be83ea9e00300e116635a51a1))
* **stage:** 收敛 stage-4 AI 审查循环修复 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([606848c](https://github.com/ArcReel/ArcReel/commit/606848c69361abc68ec276a5eee663599ae992e5))
* **stage:** 收敛 stage-5 AI 审查循环修复 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([d31d65d](https://github.com/ArcReel/ArcReel/commit/d31d65d4223982f33e22ae338cc04e2bf81e4492))
* **test:** WorkflowPanel 防抖合并用例改用安全余量断言 ([86bf05a](https://github.com/ArcReel/ArcReel/commit/86bf05ae22110fcc2554980529af23d5227cb9cb)), closes [#2205](https://github.com/ArcReel/ArcReel/issues/2205)
* **text-generation:** compensate cancelled invalid step1 drafts ([d139bff](https://github.com/ArcReel/ArcReel/commit/d139bff21fc5cb8277d81151e6a704bc9b64da50)), closes [#2118](https://github.com/ArcReel/ArcReel/issues/2118)
* **video:** 三家通道下载失败可续跑取件 ([267214e](https://github.com/ArcReel/ArcReel/commit/267214e58a9f7d9210d41dc82a06969aa63b2a0b)), closes [#2217](https://github.com/ArcReel/ArcReel/issues/2217)
* **workflow:** observe active product generation ([78a4953](https://github.com/ArcReel/ArcReel/commit/78a4953b050de68e2db71a22c4569fd4c89dae1c)), closes [#2114](https://github.com/ArcReel/ArcReel/issues/2114)
* **workflow:** preserve caller facts after migration ([2a248dd](https://github.com/ArcReel/ArcReel/commit/2a248dd64ec23d7a3e5c7fed3a3fff93eaef98f1)), closes [#2107](https://github.com/ArcReel/ArcReel/issues/2107)
* **workflow:** recover active text tasks ([7ac5d2a](https://github.com/ArcReel/ArcReel/commit/7ac5d2a353618384a4c01f71a9e2444e279b7f85)), closes [#2112](https://github.com/ArcReel/ArcReel/issues/2112)


### ⚡ 性能优化

* **tests:** 缩短本地与 CI 测试耗时 ([#2210](https://github.com/ArcReel/ArcReel/issues/2210)) ([e0badf9](https://github.com/ArcReel/ArcReel/commit/e0badf9bf381cd18bbc3294ed7fd8d3a0408c734))


### ♻️ 重构

* **prompt-rules:** 节奏与场景引用规则改为 agent profile references 单一来源 ([f7e305a](https://github.com/ArcReel/ArcReel/commit/f7e305af1dfb5dd9097ed805171cbfe389083e0c)), closes [#2208](https://github.com/ArcReel/ArcReel/issues/2208)
* **script:** 剧本流水线两段改名为脚本规划 / 提示词编写 ([deed150](https://github.com/ArcReel/ArcReel/commit/deed1500ee9fc05fe05dc2fe3a04d0926dcb9469)), closes [#2173](https://github.com/ArcReel/ArcReel/issues/2173)
* 脚本规划变体、供应商目录与晋升回执各收一处实现 ([8e2bd94](https://github.com/ArcReel/ArcReel/commit/8e2bd94d46088e1de556d15d0956edd263384c51)), closes [#2204](https://github.com/ArcReel/ArcReel/issues/2204)


### 📚 文档

* **adr:** 0001-0011/0039 正文全量对齐落地现状 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([0a9bd82](https://github.com/ArcReel/ArcReel/commit/0a9bd82888cf4c35fe5247c8fc1c0d1cdd8c8bd3))
* **adr:** status 全量对齐落地现状并修订 0039 末条 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([5cc8132](https://github.com/ArcReel/ArcReel/commit/5cc8132621c372a1710973ad89014fa681fdc46a))
* **adr:** 记录远程 MCP API Key 信任边界 ([3d471c2](https://github.com/ArcReel/ArcReel/commit/3d471c2e67eee35869498a9a7911058b43391e7f)), closes [#2067](https://github.com/ArcReel/ArcReel/issues/2067) [#2062](https://github.com/ArcReel/ArcReel/issues/2062)
* **protocol:** 入库自定义调用端点 ADR 与术语文档 [Spec [#2150](https://github.com/ArcReel/ArcReel/issues/2150)] ([926ec43](https://github.com/ArcReel/ArcReel/commit/926ec437a53d3fd7d1b0d73037dc56439da96b21)), closes [#2151](https://github.com/ArcReel/ArcReel/issues/2151)
* **readme:** add sponsor section ([#2103](https://github.com/ArcReel/ArcReel/issues/2103)) ([5b03ccc](https://github.com/ArcReel/ArcReel/commit/5b03ccc9c659ae21fe6214e14159a9999d713ba9))
* simplify pull request template ([3a9680b](https://github.com/ArcReel/ArcReel/commit/3a9680b790963bf69a10b529ebe0c5e2fcf8a588))
* **triage:** 记录镜头间首尾帧自动接龙与旁白走视频模型为 out-of-scope ([a5183fd](https://github.com/ArcReel/ArcReel/commit/a5183fd133a04f77d378a9ed3926cda46f8265f4))
* 补记提示词形态与单一渲染出口的取舍 ([f75693f](https://github.com/ArcReel/ArcReel/commit/f75693fceeee41cdf3dd85f32e7ab9af4a0d152e)), closes [#2209](https://github.com/ArcReel/ArcReel/issues/2209)

## [0.27.0](https://github.com/ArcReel/ArcReel/compare/v0.26.0...v0.27.0) (2026-08-24)

### 🌟 Highlights

* **制作进度一目了然：** 服务端统一维护制作计划与产物清单，工作台会标出当前可用、已经过期和需要修复的内容；智能体也会按成功、失败、受阻逐项汇报，不再把“已入队”当成“已完成”。
* **视频生成更稳、更可控：** 生成前统一预检与报价，批量任务先整体验证，服务重启后可安全接续；成片可在同一入口预览、下载并导出到剪映。
* **网页与智能体协作不再互相覆盖：** 已定稿内容的修改改走隔离草稿和晋升流程，并补齐并发安全的批量编辑；台词与画外音也可直接写在画面描述同一行。
* **旧项目恢复路径更清楚：** 数据升级失败会明确标记为“需要修复”，可在对话中修复后重试；已删除或丢失的分镜、视频和旁白能够重新生成。


### ✨ 新功能

* **agent:** 智能体修改已定稿的分集内容改走草稿晋升，不再与网页端保存互相覆盖 ([#1924](https://github.com/ArcReel/ArcReel/issues/1924)) ([83769a6](https://github.com/ArcReel/ArcReel/commit/83769a65d49cbaa050e24cb3bbc9c6a7d912d1cf))
* **agent:** 智能体改用与界面一致的正式叫法，生成摘要不再露出工具名与状态枚举 ([#1959](https://github.com/ArcReel/ArcReel/issues/1959)) ([270aba6](https://github.com/ArcReel/ArcReel/commit/270aba6d94d04ea2bd3fc874ec8b7b004a3725bf))
* **agent:** 生成结果逐项返回成功/失败/受阻，失效产物不再重复付费重生 ([#1890](https://github.com/ArcReel/ArcReel/issues/1890)) ([6adc823](https://github.com/ArcReel/ArcReel/commit/6adc823af6af4ccf4f5216f99a336f3d6497a7a3))
* **assets:** prevent duplicate names across project assets ([#1784](https://github.com/ArcReel/ArcReel/issues/1784)) ([9e43a96](https://github.com/ArcReel/ArcReel/commit/9e43a965b2538ecdd809bad7275e1b595ae4520f))
* **docs:** 搭建官方文档站骨架 ([#1855](https://github.com/ArcReel/ArcReel/issues/1855)) ([90cd531](https://github.com/ArcReel/ArcReel/commit/90cd531a5f328f3e66460b240021d42535d602de))
* **i18n:** 创作者界面与用户可见文案统一产品语言 ([#1955](https://github.com/ArcReel/ArcReel/issues/1955)) ([e505735](https://github.com/ArcReel/ArcReel/commit/e505735c6b9e984acef9a6fbf43ff59f34f760c2))
* **i18n:** 项目变更通知跟随界面语言，英文/越南文下不再出现中文 ([#1971](https://github.com/ArcReel/ArcReel/issues/1971)) ([feafcb4](https://github.com/ArcReel/ArcReel/commit/feafcb4158d36aa711840ee402322fdf33ae8fbe))
* **media:** 统一追踪发声媒体来源与付费历史 ([#1859](https://github.com/ArcReel/ArcReel/issues/1859)) ([0d4dbc1](https://github.com/ArcReel/ArcReel/commit/0d4dbc1a1f03e2fbc086024a147144c0f05f5efd))
* **projects:** 启用可验证的产物状态追踪 ([#1866](https://github.com/ArcReel/ArcReel/issues/1866)) ([e61feae](https://github.com/ArcReel/ArcReel/commit/e61feae4d49c0372165c0684c459600e310dd4a5))
* **projects:** 项目列表与卡片改按制作状态显示阶段与可用产物 ([#1933](https://github.com/ArcReel/ArcReel/issues/1933)) ([e347f2b](https://github.com/ArcReel/ArcReel/commit/e347f2b51054162abaa971979118ff9910cb593b))
* **project:** 数据升级失败的项目标为「需要修复」，可在对话中修复后重试 ([#1923](https://github.com/ArcReel/ArcReel/issues/1923)) ([4ae96b2](https://github.com/ArcReel/ArcReel/commit/4ae96b22c20c5d89a963b39f1d339f4ecab1651c))
* **reference-video:** 台词与画外音可写在画面描述同一行，不再要求独占一行 ([#1952](https://github.com/ArcReel/ArcReel/issues/1952)) ([eb5ff24](https://github.com/ArcReel/ArcReel/commit/eb5ff24ce5cc4de97fc8e01f4ee8f246d1196fe7))
* **reference-video:** 统一生成请求预检与报价 ([#1824](https://github.com/ArcReel/ArcReel/issues/1824)) ([6252c64](https://github.com/ArcReel/ArcReel/commit/6252c64a01c838ba27f4cafa2dc2fe3a475fdc7c))
* **step1:** narration 补齐隔离草稿通道，三条路线写边界一致 ([#2019](https://github.com/ArcReel/ArcReel/issues/2019)) ([6d8174a](https://github.com/ArcReel/ArcReel/commit/6d8174ae17f76967419ffe4c869bd389fc24d6cb))
* **studio:** 剧集卡与画布改按产物清单显示可用视频数与「比当前内容旧」件数 ([#1934](https://github.com/ArcReel/ArcReel/issues/1934)) ([8c3f4a0](https://github.com/ArcReel/ArcReel/commit/8c3f4a04d6850594af507f50fc7023d1212cd840))
* **test-gate:** audit_tests --check 挂 CI，eslint 三件套与命名/熔断禁令启用 ([2892f0f](https://github.com/ArcReel/ArcReel/commit/2892f0f15dcd10fb2ab1489c5c40aac2ab9d3e74))
* **video:** 批量生成先整批准入，任一单元有问题就零任务入队 ([#1891](https://github.com/ArcReel/ArcReel/issues/1891)) ([d76443e](https://github.com/ArcReel/ArcReel/commit/d76443e2816f89c3111bff10ce53b021ab9b9d71))
* **video:** 支持使用当前旁白生成单个视频 ([#1828](https://github.com/ArcReel/ArcReel/issues/1828)) ([ed71819](https://github.com/ArcReel/ArcReel/commit/ed71819aadf81015c0af4b3f5db0815607e04fae))
* **video:** 统一成片预览、下载与剪映导出 ([#1865](https://github.com/ArcReel/ArcReel/issues/1865)) ([46e77e0](https://github.com/ArcReel/ArcReel/commit/46e77e052f86b806a40d951e1a7ba73546be4b06))
* **video:** 让视频生成任务在重启后安全接续 ([643d996](https://github.com/ArcReel/ArcReel/commit/643d996707846f454189f593b48af344438f88c6))
* **workflow:** 准确识别视觉产物的内容变化 ([2f01717](https://github.com/ArcReel/ArcReel/commit/2f01717d8083ff1e20eabe0343a2edfba239ddd2))
* **workflow:** 工作台展示服务端权威的制作状态与受控修复入口 ([#1893](https://github.com/ArcReel/ArcReel/issues/1893)) ([830e95c](https://github.com/ArcReel/ArcReel/commit/830e95cd7384c6eca08f77ee66ad4a7a52ecdbd5))
* **workflow:** 建立产物清单与内容来源依据 ([aa4a99c](https://github.com/ArcReel/ArcReel/commit/aa4a99c24767abc4765a64b644bfa69d13e85583))
* **workflow:** 提供完整可执行的制作计划 ([#1892](https://github.com/ArcReel/ArcReel/issues/1892)) ([7b1f7cb](https://github.com/ArcReel/ArcReel/commit/7b1f7cbae311558a85879feffa1e08f923c9f060))
* **workflow:** 智能体按服务端制作计划推进并如实分轴报告产物状态 ([#1894](https://github.com/ArcReel/ArcReel/issues/1894)) ([5bbc8c5](https://github.com/ArcReel/ArcReel/commit/5bbc8c5022ac37a820e59bd8730497dce1c14eaa))
* **剧本:** 支持并发安全的原子批量编辑 ([a280775](https://github.com/ArcReel/ArcReel/commit/a280775462e90cd6fcf0cbfd2a93baafd7c2bec9))
* **助手:** 改写消息时可预览并移除图片 ([a2d3499](https://github.com/ArcReel/ArcReel/commit/a2d34990eb0d8906b35028ca26711e2b8b615ffa))
* **助手:** 改写消息时支持新增图片 ([322a75b](https://github.com/ArcReel/ArcReel/commit/322a75b48842a4743904f14d3822878fb74e4a59))
* 收敛四类资产图提示词版式 ([#2063](https://github.com/ArcReel/ArcReel/issues/2063)) ([a1b972e](https://github.com/ArcReel/ArcReel/commit/a1b972e18bafb75b77ee0a6cc3e82b129b749b13))
* **智能体:** 完善配置完整性与恢复体验 ([99ef4a8](https://github.com/ArcReel/ArcReel/commit/99ef4a88e23221a1df9aed68787df5916336505a))
* **智能体:** 让项目续作状态跨会话保持一致 ([c8c01aa](https://github.com/ArcReel/ArcReel/commit/c8c01aa03e19970161d35d70dc025f15407859c1))
* **视频:** 广告参考路线直出统一视频单元 ([#1786](https://github.com/ArcReel/ArcReel/issues/1786)) ([ed17daa](https://github.com/ArcReel/ArcReel/commit/ed17daaa6900f7158b884624160fa2eca1095d9a))
* **视频:** 统一拦截单元混合发声 ([a456bca](https://github.com/ArcReel/ArcReel/commit/a456bcad5eaff91e5e41f9bb09425af152993292))
* **视频:** 统一视频单元发声归属 ([#1777](https://github.com/ArcReel/ArcReel/issues/1777)) ([6504d18](https://github.com/ArcReel/ArcReel/commit/6504d18ec34a7cbeef6ceb243bcee13cb257d889))


### 🐛 Bug 修复

* **agent:** 会话启动失败时的清理不再被断开挂起卡住 ([#1794](https://github.com/ArcReel/ArcReel/issues/1794)) ([93014b3](https://github.com/ArcReel/ArcReel/commit/93014b38f62d61141cafcc708339df31aaa44a22))
* **agent:** 迁移阻断期文案不再点名已被阻断的写入工具 ([#2026](https://github.com/ArcReel/ArcReel/issues/2026)) ([d6bec65](https://github.com/ArcReel/ArcReel/commit/d6bec658e378f57d0987ada1244dd25af6d2e759))
* **docs:** 文档站锚点检查覆盖各语言译文 ([#1881](https://github.com/ArcReel/ArcReel/issues/1881)) ([4a05d1f](https://github.com/ArcReel/ArcReel/commit/4a05d1ff3185d7c27ae2228f3de114720a403706))
* **docs:** 检出未登记的文档译文 ([#1879](https://github.com/ArcReel/ArcReel/issues/1879)) ([1c8a0d6](https://github.com/ArcReel/ArcReel/commit/1c8a0d62210f41c3bbeab455bce30379d77897fa))
* **frontend:** 视频候选下拉的音轨能力线按各下拉自身的路径取值 ([#2027](https://github.com/ArcReel/ArcReel/issues/2027)) ([243dda5](https://github.com/ArcReel/ArcReel/commit/243dda5c2ae4a5796471896e1904b09adb6062ea))
* **generation:** 批量入队中断不再撤销已创建的视频任务，未入队的目标逐条报告 ([#1922](https://github.com/ArcReel/ArcReel/issues/1922)) ([f37000d](https://github.com/ArcReel/ArcReel/commit/f37000db03a4b9b4afb7ef00bf2a2df14ac626ea))
* **generation:** 旧项目补齐缺失时核实产物文件仍在磁盘，删掉的分镜/视频/旁白能重新生成 ([#1900](https://github.com/ArcReel/ArcReel/issues/1900)) ([8f8936a](https://github.com/ArcReel/ArcReel/commit/8f8936aa2ce6891cae804646989ca08b2a604ad2))
* **grid:** clean up superseded grid generations in SDK enqueue path ([#1785](https://github.com/ArcReel/ArcReel/issues/1785)) ([5743764](https://github.com/ArcReel/ArcReel/commit/5743764ce67087591945e74dea754766126056db))
* **i18n:** 界面与文档统一把角色/场景/道具的标准图叫「资产图」，带货主体叫「商品」 ([#1972](https://github.com/ArcReel/ArcReel/issues/1972)) ([a7ad48f](https://github.com/ArcReel/ArcReel/commit/a7ad48fde52aa54191717024561d740d5f8d99a6))
* **i18n:** 统一 onboarding 文案中剪映英文名的拼写为 Jianying ([#1887](https://github.com/ArcReel/ArcReel/issues/1887)) ([25b911b](https://github.com/ArcReel/ArcReel/commit/25b911ba326de76b3776b2921ae85ade4ec5ccc2))
* **i18n:** 越南文源文件类型描述补齐 gốc，与「剧本 = 用户上传成品」译法对齐 ([#2006](https://github.com/ArcReel/ArcReel/issues/2006)) ([42f7f3d](https://github.com/ArcReel/ArcReel/commit/42f7f3d652b046b444adeb2c44472f3cf8c838b4))
* **lint:** 档案检查不再把「旧格式已废弃」的说明句判为违规 ([#1898](https://github.com/ArcReel/ArcReel/issues/1898)) ([45bbb41](https://github.com/ArcReel/ArcReel/commit/45bbb413a4b33b346c318e7427d40023b3b0ddf9))
* **migration:** 迁移中途被强制关闭的项目不再从项目列表消失 ([#1926](https://github.com/ArcReel/ArcReel/issues/1926)) ([a5d953c](https://github.com/ArcReel/ArcReel/commit/a5d953cdaed586703d175b89beded6345946187f))
* **project-migration:** update_episode 路由补挂迁移守卫 ([#2025](https://github.com/ArcReel/ArcReel/issues/2025)) ([c46b07c](https://github.com/ArcReel/ArcReel/commit/c46b07c160ed7d3d172c2b3b2146a222765a40d5))
* **project-migration:** 升级失败的项目在剧本编辑入口就被拒并说明原因 ([#2017](https://github.com/ArcReel/ArcReel/issues/2017)) ([253b8b7](https://github.com/ArcReel/ArcReel/commit/253b8b75c60dc1d792b23b9a66fb8ebc64089f26))
* **project:** 未升级到当前数据版本的项目一律阻断，产物读取只认产物清单 ([#1932](https://github.com/ArcReel/ArcReel/issues/1932)) ([a25f2ad](https://github.com/ArcReel/ArcReel/commit/a25f2ad323863d351b32f1dc8c779aa125460abd))
* **reference-video:** 批量生成部分入队失败时列出未排上队列的单元与原因 ([#2016](https://github.com/ArcReel/ArcReel/issues/2016)) ([a522d49](https://github.com/ArcReel/ArcReel/commit/a522d493771f9fbb23d7b9b0fe7f785115589da5))
* **sdk-tools:** 只读诊断工具在数据升级未完成的项目上给出可执行的拒绝回执 ([#2020](https://github.com/ArcReel/ArcReel/issues/2020)) ([9721dd7](https://github.com/ArcReel/ArcReel/commit/9721dd76ffabbb267bca8c7fe9e9bdd704f5dadf))
* **video:** detect image MIME from bytes ([#2046](https://github.com/ArcReel/ArcReel/issues/2046)) ([012128b](https://github.com/ArcReel/ArcReel/commit/012128b1c0a07b7fff769b57682b57de49047ed0))
* **video:** 可灵参考路线多图镜头不再静默丢弃音频开关配置 ([#2018](https://github.com/ArcReel/ArcReel/issues/2018)) ([b40eab1](https://github.com/ArcReel/ArcReel/commit/b40eab13fb3b045e320f0f34ddedfd6e76ef534f))
* **video:** 智能体生成视频前必须先和用户确认旁白交付方式 ([#1899](https://github.com/ArcReel/ArcReel/issues/1899)) ([7ab47f4](https://github.com/ArcReel/ArcReel/commit/7ab47f42ca52fdaa3cc9fd2678b31223a24dc56b))
* **video:** 视频已生成成功却被判为超时失败 ([#1889](https://github.com/ArcReel/ArcReel/issues/1889)) ([8f9cd89](https://github.com/ArcReel/ArcReel/commit/8f9cd890e6b04eb1fdacd9c0a8ed563cea7e6ff6)), closes [#1888](https://github.com/ArcReel/ArcReel/issues/1888)
* **任务队列:** 回滚数据库版本不再丢失任务去重索引 ([#1810](https://github.com/ArcReel/ArcReel/issues/1810)) ([e1c6fd9](https://github.com/ArcReel/ArcReel/commit/e1c6fd97ed891d4b1d16933859fffe6d4c3c39db))
* **供应商:** 火山方舟 base_url 支持带尾斜杠或多余空白的输入 ([#1795](https://github.com/ArcReel/ArcReel/issues/1795)) ([e19d2a6](https://github.com/ArcReel/ArcReel/commit/e19d2a606c3e6816aae8d9b37fc5a1476163b0e9))
* **助手:** 改写带图消息不再丢失图片 ([#1798](https://github.com/ArcReel/ArcReel/issues/1798)) ([dafb9d7](https://github.com/ArcReel/ArcReel/commit/dafb9d7517937f628bb834494c849e1c71ce1297))
* **助手:** 改写消息可粘贴图片 ([#1821](https://github.com/ArcReel/ArcReel/issues/1821)) ([620f37e](https://github.com/ArcReel/ArcReel/commit/620f37ef22e6f36142531920bbfad01b9e37d263))
* **助手:** 限制图片附件请求体积 ([f62c36c](https://github.com/ArcReel/ArcReel/commit/f62c36ca98be4af8426dc1ced0e60f4781eeb2ef))
* **视频:** 自定义供应商在途改接口地址后视频任务仍能续跑 ([#1805](https://github.com/ArcReel/ArcReel/issues/1805)) ([24bac37](https://github.com/ArcReel/ArcReel/commit/24bac372780a96bdf3b6acee9b1fe5dd4f5aa56d))
* **自定义供应商:** 万相 2.x 模型的连字符/下划线命名不再被误判为视频 ([#1809](https://github.com/ArcReel/ArcReel/issues/1809)) ([beb1ef6](https://github.com/ArcReel/ArcReel/commit/beb1ef6655e1b27ecc4003b4a79b0433781ca3ca))
* **自定义供应商:** 统一 wan3 连字符形态的时长档位与端点路由识别 ([#1796](https://github.com/ArcReel/ArcReel/issues/1796)) ([0f0321f](https://github.com/ArcReel/ArcReel/commit/0f0321f00fbc9b8891089f72ea24a000cf6ef2da))


### ⚡ 性能优化

* **workflow:** 制作状态查询不再重复读源文，工作台面板不被别的项目刷屏 ([#1927](https://github.com/ArcReel/ArcReel/issues/1927)) ([e8c7347](https://github.com/ArcReel/ArcReel/commit/e8c734738f06e74f9f1b418c0dc62a785c94d653))


### ♻️ 重构

* **agent:** 档案守卫只校验能对照代码的结构，说书档案清掉不适用的成片合成入口 ([#1928](https://github.com/ArcReel/ArcReel/issues/1928)) ([30d981e](https://github.com/ArcReel/ArcReel/commit/30d981ed28976058546429a398c82252472eeb24))
* **cleanup:** 工作台移除恒为空的「上一次执行结果」区块，并清除一批已被替代的旧实现 ([#1935](https://github.com/ArcReel/ArcReel/issues/1935)) ([6669fa6](https://github.com/ArcReel/ArcReel/commit/6669fa6ecf986dc7c078b61552473d0706d3855a))
* **docs-scripts:** 三份 markdown 目录遍历收编进 markdown-scan ([#2012](https://github.com/ArcReel/ArcReel/issues/2012)) ([4894b3f](https://github.com/ArcReel/ArcReel/commit/4894b3fdea95835d1585d7ee94074fbf3cff2861))
* **frontend:** 清理无引用的桶文件、re-export 与失效提示文案 ([#1939](https://github.com/ArcReel/ArcReel/issues/1939)) ([14349d4](https://github.com/ArcReel/ArcReel/commit/14349d46e8435c5bf5f69e7a361db5896cbcd088))
* **i18n:** 界面统一把系统生成的正式产物叫「脚本」，上传的成品仍叫「剧本」 ([#1936](https://github.com/ArcReel/ArcReel/issues/1936)) ([df0d2ba](https://github.com/ArcReel/ArcReel/commit/df0d2ba0946ab64868cb3e5701924cd2a66c2ce4))
* **lib:** 产物激活与内容摘要按职责收敛，消除视频入队与生成任务的重复实现 ([#1937](https://github.com/ArcReel/ArcReel/issues/1937)) ([4d8e86d](https://github.com/ArcReel/ArcReel/commit/4d8e86d6bedf17f7d2799bf15703fb4f33709aab))
* **lib:** 脚本条目访问收口为骨架模块唯一入口 ([#1950](https://github.com/ArcReel/ArcReel/issues/1950)) ([50485cc](https://github.com/ArcReel/ArcReel/commit/50485cca9ef13a492de15745f257a9246e4a8afa))
* **reference-video:** 视频单元只留正文与时长，参考图按正文提及顺序在生成时解析 ([#1956](https://github.com/ArcReel/ArcReel/issues/1956)) ([cfe3117](https://github.com/ArcReel/ArcReel/commit/cfe3117a94aa19870dc118d6cbc3e288c2ad4f0a))
* **studio:** 每集内容规模按生成路线显示分镜数或视频单元数 ([#1954](https://github.com/ArcReel/ArcReel/issues/1954)) ([93908b5](https://github.com/ArcReel/ArcReel/commit/93908b53270beb7fb872302b7b1d2c46a4368d7a))
* **tasks:** 任务记录的供应商协议标识与请求域名分列存放 ([#1951](https://github.com/ArcReel/ArcReel/issues/1951)) ([e760918](https://github.com/ArcReel/ArcReel/commit/e76091873a2871e122aae153535f58775807af38))
* **test:** 重试与轮询时钟改显式注入 seam，with_retry_async 留兼容壳（[#1994](https://github.com/ArcReel/ArcReel/issues/1994)） ([d81d9f3](https://github.com/ArcReel/ArcReel/commit/d81d9f3ae5ac08e34de7fd57e4cfa6fce9d97a60))
* **视频:** 收编各供应商素材 data URI 编码为共享实现 ([#1799](https://github.com/ArcReel/ArcReel/issues/1799)) ([de1129b](https://github.com/ArcReel/ArcReel/commit/de1129bbba82dae587a815d740cbe42e53d14c8e))
* 能力解析器 / HTTP 探测客户端 / 文件系统与子进程注入改形（[#1995](https://github.com/ArcReel/ArcReel/issues/1995)） ([8b85541](https://github.com/ArcReel/ArcReel/commit/8b85541165a1e6a54cf9a754519d59099a50969a))


### 📚 文档

* **adr:** ADR 0034 压缩策略从「实现时评估」改记已决——商品原图保留原件字节 ([#2011](https://github.com/ArcReel/ArcReel/issues/2011)) ([56eec0c](https://github.com/ArcReel/ArcReel/commit/56eec0c4f9b1510318332cf90c95047cc25b7ed5))
* **adr:** ADR 0062 补记归档兼容分支、阻断入口声明、激活语义、锁策略与门面契约 ([#2007](https://github.com/ArcReel/ArcReel/issues/2007)) ([e62fee5](https://github.com/ArcReel/ArcReel/commit/e62fee5ad3e84d15618059002487ac10a669bbee))
* **adr:** 认证 ADR 改号 0059，解除 0053 编号重复 ([8924d88](https://github.com/ArcReel/ArcReel/commit/8924d88b49685435d4cd53950843e2fd06fc6283))
* **agents:** AGENTS.md 按渐进披露精简，遗留工作流文档随之清理 ([#1957](https://github.com/ArcReel/ArcReel/issues/1957)) ([971fcc9](https://github.com/ArcReel/ArcReel/commit/971fcc9f1ed49bb244e802f80aa1f42546777069))
* **api:** 文档站、/skill.md 与 OpenAPI 公开契约统一产品语言 ([#1958](https://github.com/ArcReel/ArcReel/issues/1958)) ([8006659](https://github.com/ArcReel/ArcReel/commit/800665931e27d4839a712f93e142b138270add64))
* **context:** 执行身份词条补齐 endpoint 持久化的两类供应商分支 ([#1789](https://github.com/ArcReel/ArcReel/issues/1789)) ([a622a49](https://github.com/ArcReel/ArcReel/commit/a622a4932cb5301789bda292ace71b089041f4be))
* **context:** 统一领域术语与 Agent / 子智能体命名 ([#1978](https://github.com/ArcReel/ArcReel/issues/1978)) ([a8c09c9](https://github.com/ArcReel/ArcReel/commit/a8c09c902ac2d6c0584ffa16d1016cb5083ec251))
* **contributing:** defer 立项改经复盘确认，不再作为合并前置 ([b732dce](https://github.com/ArcReel/ArcReel/commit/b732dced15afa15cb27822bde1627e95a0ebdc01))
* **contributing:** 测试规范一次成文——分层目录、替身边界、无意义判据、覆盖率与前端规则 ([#1986](https://github.com/ArcReel/ArcReel/issues/1986)) ([9773533](https://github.com/ArcReel/ArcReel/commit/9773533a4f7d0fefa0c2836acafae53b09281387))
* **db:** MySQL 8 兼容性支持调研与基础框架 ([#1984](https://github.com/ArcReel/ArcReel/issues/1984)) ([2dc20e9](https://github.com/ArcReel/ArcReel/commit/2dc20e943461f2d03d5a7892526b52d435b19f39))
* **domain:** 领域术语表回归只定义概念的短词条格式，并记录一次性迁移决策 ([#1949](https://github.com/ArcReel/ArcReel/issues/1949)) ([7db3a0b](https://github.com/ArcReel/ArcReel/commit/7db3a0b9fc6b732806d2c90a88c1076b40b66d41))
* **integrations:** 用官方链接索引替代易漂移的 API 文档镜像 ([#1825](https://github.com/ArcReel/ArcReel/issues/1825)) ([bdfe3db](https://github.com/ArcReel/ArcReel/commit/bdfe3db4364b0720f83bfafcef6d4e150a22bf48))
* **ops:** 补全数据库迁移与备份指引 ([#1872](https://github.com/ArcReel/ArcReel/issues/1872)) ([561a979](https://github.com/ArcReel/ArcReel/commit/561a9797572cf622a6c7ba5cfeaa5c7ba0cfe8bc))
* **readme:** 精简项目首页并集中引导文档站 ([#1873](https://github.com/ArcReel/ArcReel/issues/1873)) ([ec0461f](https://github.com/ArcReel/ArcReel/commit/ec0461feb76ce908b1d28bee933548b9e438b832))
* **site:** 优化中英文站点文案与本地化标题 ([#1870](https://github.com/ArcReel/ArcReel/issues/1870)) ([ae74f47](https://github.com/ArcReel/ArcReel/commit/ae74f473b576a6b89c9c0707b69a5fd06f930740))
* **website:** 渲染文档站的流程图与架构图 ([#1871](https://github.com/ArcReel/ArcReel/issues/1871)) ([1c29195](https://github.com/ArcReel/ArcReel/commit/1c2919553683e45372689df63967da3895fca0c3))
* workflows 纳入全量组，update_docs 档位改名 full/fact-check 并沉淀判据 ([#1987](https://github.com/ArcReel/ArcReel/issues/1987)) ([b114c10](https://github.com/ArcReel/ArcReel/commit/b114c101ccd959437e1cb01ef21c7c3ce371beca))
* 删除失效的已知问题清单 ([4df7957](https://github.com/ArcReel/ArcReel/commit/4df7957a54d287ceb7ca6b0db5a161fcddd18fb8))
* 提供完整英文文档与本地翻译工作流 ([#1861](https://github.com/ArcReel/ArcReel/issues/1861)) ([c82dd05](https://github.com/ArcReel/ArcReel/commit/c82dd053eb421af34ed09458aa92333911bc67ac))
* 收编 [#2016](https://github.com/ArcReel/ArcReel/issues/2016)/[#2017](https://github.com/ArcReel/ArcReel/issues/2017)/[#2018](https://github.com/ArcReel/ArcReel/issues/2018)/[#2020](https://github.com/ArcReel/ArcReel/issues/2020) 遗漏的旧术语（[#2024](https://github.com/ArcReel/ArcReel/issues/2024)） ([#2028](https://github.com/ArcReel/ArcReel/issues/2028)) ([f8c1ffd](https://github.com/ArcReel/ArcReel/commit/f8c1ffd9c4db40ad8dd0121a851e52c12c86e413))
* 明确剪映与 CapCut 是不同产品并把术语决策锚进翻译链路 ([#1885](https://github.com/ArcReel/ArcReel/issues/1885)) ([f2e3d13](https://github.com/ArcReel/ArcReel/commit/f2e3d13c610ae415a845710d959aef0229adbe2d))
* 用户文档迁入官方文档站 ([#1860](https://github.com/ArcReel/ArcReel/issues/1860)) ([5d72109](https://github.com/ArcReel/ArcReel/commit/5d72109d9537c08a2dede813d575f091597b71a6))
* 补齐 CONTRIBUTING 写作约定与文档站命令清单缺口 ([#1864](https://github.com/ArcReel/ArcReel/issues/1864)) ([f61e954](https://github.com/ArcReel/ArcReel/commit/f61e954ab1f10f8f046027474ad6d876c2743126))
* 记录产物生命周期与现势判定决策，编排规格改以服务端计划为准 ([#1925](https://github.com/ArcReel/ArcReel/issues/1925)) ([9a5b3b6](https://github.com/ArcReel/ArcReel/commit/9a5b3b6064b112d607269eeb20d3562c37ca3094))

## [0.26.0](https://github.com/ArcReel/ArcReel/compare/v0.25.0...v0.26.0) (2026-08-11)

### 🌟 版本亮点

* **主流视频模型集中升级：** 新增 Seedance 2.5、万相 3.0、MiniMax H3 与 HappyHorse 1.1，最长支持生成 30 秒视频。
* **历史消息可以改写重跑：** ArcReel Agent 对话支持从历史用户消息创建分支会话，改写后自动中断旧流程并重新执行。
* **素材管理更灵活：** 多宫格分镜支持手动上传、版本回滚和独立切分；项目资产重命名会同步更新脚本引用及关联文件。
* **项目配置与生成费用更准确：** 支持项目级语速估算，分镜图和多宫格分镜按实际分辨率估算费用，生成有声视频选项也会遵循模型能力。


### ✨ 新功能

* **供应商:** ark 支持自定义 base_url ([#1765](https://github.com/ArcReel/ArcReel/issues/1765)) ([4ef8af7](https://github.com/ArcReel/ArcReel/commit/4ef8af7606667d0c3c9cfd8aef48b46c01be05b3))
* **供应商:** 接入 Seedance 2.5 与万相 3.0 视频模型，单次可生成 30 秒 ([#1767](https://github.com/ArcReel/ArcReel/issues/1767)) ([c8f64be](https://github.com/ArcReel/ArcReel/commit/c8f64bea57df9408f7b44d9b563498cf4495224c))
* **助手:** 会话可从指定的历史用户消息处分叉，为消息改写打底 ([#1751](https://github.com/ArcReel/ArcReel/issues/1751)) ([8aef999](https://github.com/ArcReel/ArcReel/commit/8aef9998e40bddd8d3b801aadc425b419bae1871))
* **助手:** 分支出的会话可再次改写，并记录它从哪条消息分叉而来 ([#1768](https://github.com/ArcReel/ArcReel/issues/1768)) ([73bfa31](https://github.com/ArcReel/ArcReel/commit/73bfa3198dd22130f12b29483c3f846947cc0ceb))
* **助手:** 历史消息可就地改写，从改写处开启新对话分支 ([#1774](https://github.com/ArcReel/ArcReel/issues/1774)) ([c7e07c6](https://github.com/ArcReel/ArcReel/commit/c7e07c67987f81599d66b52e8ffa2d96a81b788b))
* **助手:** 改写历史消息一步完成中断、分叉与重跑 ([#1773](https://github.com/ArcReel/ArcReel/issues/1773)) ([bb2c9b8](https://github.com/ArcReel/ArcReel/commit/bb2c9b836937022fbadfeef665929dc0df9fc410))
* **宫格:** 联合图支持手动上传与历史版本回滚，切分改为独立动作 ([#1727](https://github.com/ArcReel/ArcReel/issues/1727)) ([d0d7c74](https://github.com/ArcReel/ArcReel/commit/d0d7c74c9f95113085ce4ed871f1317e55eb0a74))
* **视频:** 接入 MiniMax H3 并设为 MiniMax 视频默认模型 ([#1766](https://github.com/ArcReel/ArcReel/issues/1766)) ([47b27ab](https://github.com/ArcReel/ArcReel/commit/47b27abf0b15c874eb27bdf77117d2c3f47fba9d))
* **视频:** 阿里百炼新增 HappyHorse 1.1 三模态并设为默认视频模型 ([#1725](https://github.com/ArcReel/ArcReel/issues/1725)) ([9a7b01c](https://github.com/ArcReel/ArcReel/commit/9a7b01c72ff86b5f8ff91c825730a6e0d8d81908))
* **资产:** 角色/场景/道具/产品支持重命名，剧本引用与关联文件一次改齐 ([#1730](https://github.com/ArcReel/ArcReel/issues/1730)) ([1a6cdce](https://github.com/ArcReel/ArcReel/commit/1a6cdce67b2643e1d800c9d833dda0b25a9a990f))
* **项目:** 语速估算支持项目级配置，创建与设置页可填 ([#1731](https://github.com/ArcReel/ArcReel/issues/1731)) ([7e4007a](https://github.com/ArcReel/ArcReel/commit/7e4007a76e2319a23983e750daaaa87a4b33170c))


### 🐛 Bug 修复

* **grid:** 超上限场景分组切为多张宫格，不再静默丢场景 ([#1720](https://github.com/ArcReel/ArcReel/issues/1720)) ([ac944aa](https://github.com/ArcReel/ArcReel/commit/ac944aa0ec3fbc8c7ab3195628c0f376dbc7c1f2))
* **供应商:** 自定义供应商识别 MiniMax H3 与万相 3.0，时长档位与调用地址不再推错 ([#1771](https://github.com/ArcReel/ArcReel/issues/1771)) ([7c37b65](https://github.com/ArcReel/ArcReel/commit/7c37b65bd5bf3a9d8335e1815bcfeaa71990b357)), closes [#1769](https://github.com/ArcReel/ArcReel/issues/1769)
* **视频:** 百炼视频任务在途改域名后仍能续跑，不再误判为任务过期 ([#1772](https://github.com/ArcReel/ArcReel/issues/1772)) ([be322ce](https://github.com/ArcReel/ArcReel/commit/be322ced0932c18c725f4e613125c68d09d58a20))
* **设置:** 音频开关按视频模型的实际能力置灰，恒有声模型不再被误判为无声 ([#1729](https://github.com/ArcReel/ArcReel/issues/1729)) ([2aff8f9](https://github.com/ArcReel/ArcReel/commit/2aff8f954b571481afeffa930950828aea4a1083))
* **费用估算:** 分镜图按项目实际分辨率档计价 ([#1726](https://github.com/ArcReel/ArcReel/issues/1726)) ([f603555](https://github.com/ArcReel/ArcReel/commit/f6035555e3a27eb6676a231b821cde167d232094))
* **费用估算:** 宫格图按项目实际分辨率档计价，同名条目各自展示正确估算 ([#1722](https://github.com/ArcReel/ArcReel/issues/1722)) ([12aa440](https://github.com/ArcReel/ArcReel/commit/12aa44043c6450da9e49a0e00ddd04a1b3543da7))


### ♻️ 重构

* **供应商:** 恒有声按视频型号声明，同门型号可各自不同 ([#1763](https://github.com/ArcReel/ArcReel/issues/1763)) ([a080db9](https://github.com/ArcReel/ArcReel/commit/a080db923d8e28f501a29e6de19f294c9bf71252))


### 📚 文档

* **skills:** Gemini 通过判定补 pushback 例外 ([829329d](https://github.com/ArcReel/ArcReel/commit/829329de90f578dbf336db0d4b6ddc5fbf673ecb))

## [0.25.0](https://github.com/ArcReel/ArcReel/compare/v0.24.0...v0.25.0) (2026-08-07)

### 🌟 版本亮点

* **角色声音可以跨片段保持一致：** 支持生成和管理角色参考音频，并在视频生成时按模型的声音一致性能力保持角色音色。
* **生成模式与模型选择更清楚：** 创建项目时明确选择分镜图生视频或参考生视频，模型选择按任务类型细分，并显示实际生效的模型与能力限制。
* **参考生视频更易编辑和确认：** 视频单元改用可逐集预览的文稿，问题精确定位到行；待修复草稿可修改后继续，也能在对话中点名单元重新生成。
* **生成保护更完整：** 参考音频、时长和模型能力会在付费前校验，并修复并发编辑覆盖、生成费用错计和续跑时模型漂移等问题。


### ✨ 新功能

* **assets:** 全局资产库带声音入库，画布提示存量片段的声音差异 ([#1525](https://github.com/ArcReel/ArcReel/issues/1525)) ([fd1c4fa](https://github.com/ArcReel/ArcReel/commit/fd1c4fa5d417c9e711d83fa8506f45625a5bdff6))
* **character:** 用 TTS 生成角色参考音频样本 ([#1524](https://github.com/ArcReel/ArcReel/issues/1524)) ([e6a65c2](https://github.com/ArcReel/ArcReel/commit/e6a65c2930ffe466220d13345f0b00e8d78bb6d2))
* **character:** 角色参考音频资产与角色卡「声音」分组 ([#1516](https://github.com/ArcReel/ArcReel/issues/1516)) ([eec7fd6](https://github.com/ArcReel/ArcReel/commit/eec7fd6fe71c1fe62f081c7478bed76adbc71810))
* **projects:** 创建项目时在两张卡片中二选一生成方式,宫格改为可随时切换的分镜开关 ([#1600](https://github.com/ArcReel/ArcReel/issues/1600)) ([337a28d](https://github.com/ArcReel/ArcReel/commit/337a28db2c56d3e9cd5d1bc25145c66c66f93f2b))
* **projects:** 生成路线创建时必填二选一，宫格降为可切换的分镜开关，存量项目自动迁移 ([#1597](https://github.com/ArcReel/ArcReel/issues/1597)) ([17bc98a](https://github.com/ArcReel/ArcReel/commit/17bc98a412f515f72ebc11d112cfc53e4e5c6deb))
* **reference-video:** 剧集参考路径改为按单元设定时长 ([#1518](https://github.com/ArcReel/ArcReel/issues/1518)) ([7724774](https://github.com/ArcReel/ArcReel/commit/7724774df7ca55aedb33e2dbb50a268e3821942f))
* **reference-video:** 剧集参考路径的拆分与展开产出改为文稿格式，结构由系统派生 ([#1534](https://github.com/ArcReel/ArcReel/issues/1534)) ([3471820](https://github.com/ArcReel/ArcReel/commit/3471820f89d61983e27417faa7047566a9674ec6))
* **reference-video:** 剧集台词按角色参考音频生成，跨片段音色可锁定 ([#1532](https://github.com/ArcReel/ArcReel/issues/1532)) ([2d96eb4](https://github.com/ArcReel/ArcReel/commit/2d96eb4965c662c8eac5644d21529ca882c53be8))
* **reference-video:** 参考路径产出不合规范时保留草稿，智能体修复后直接晋升 ([#1540](https://github.com/ArcReel/ArcReel/issues/1540)) ([651a566](https://github.com/ArcReel/ArcReel/commit/651a5661f99543b79c0e49d448d5f997977b53f8))
* **reference-video:** 参考路径拆分结果按集预览，违约定位到出问题的那一行 ([#1546](https://github.com/ArcReel/ArcReel/issues/1546)) ([ae3b06c](https://github.com/ArcReel/ArcReel/commit/ae3b06c88b8200fd5ccaad6c15a04248586b97a8))
* **reference-video:** 广告参考视频与剧集共用同一套画面提示词渲染 ([#1537](https://github.com/ArcReel/ArcReel/issues/1537)) ([fc21722](https://github.com/ArcReel/ArcReel/commit/fc217220dfe9a58ac0445552fd8ab15d725c00c7))
* **reference-video:** 拆分按单元有无参考图分别给可选时长，无引用单元不再被收窄 ([#1538](https://github.com/ArcReel/ArcReel/issues/1538)) ([afa4faf](https://github.com/ArcReel/ArcReel/commit/afa4faf8137c96898663dc4a17803dd80b04c1dc))
* **reference-video:** 文稿里标注谁在说话，编辑器解析预览即时显示系统读到的台词 ([#1531](https://github.com/ArcReel/ArcReel/issues/1531)) ([1b49714](https://github.com/ArcReel/ArcReel/commit/1b49714cd935d8ebe9e037cb1c5e852314954617))
* **settings:** 按用途筛选可选模型的候选接口，配不出执行必败的组合 ([#1536](https://github.com/ArcReel/ArcReel/issues/1536)) ([3108047](https://github.com/ArcReel/ArcReel/commit/31080473aeebd112eac91cf15a7809378a3c52db))
* **settings:** 文生图/图生图未单独配置时回退默认图片模型，存量重复配置自动收敛 ([#1543](https://github.com/ArcReel/ArcReel/issues/1543)) ([0d3ddf0](https://github.com/ArcReel/ArcReel/commit/0d3ddf03a8aadff57d4cec0135fc38734b9e8c75))
* **settings:** 模型设置统一为默认模型 + 按用途细分，未指定处显示实际生效模型 ([#1547](https://github.com/ArcReel/ArcReel/issues/1547)) ([a4529d4](https://github.com/ArcReel/ArcReel/commit/a4529d478b541b8b86ebef1bac09bc67691c9dbe))
* **settings:** 自定义模型能力编辑时提示该模型正被哪些全局配置引用 ([#1544](https://github.com/ArcReel/ArcReel/issues/1544)) ([16b22cb](https://github.com/ArcReel/ArcReel/commit/16b22cb756727f63580a23e3825c296dad6ebf41))
* **video:** 剧集视频按角色声音描述生成，跨片段音色更稳 ([#1526](https://github.com/ArcReel/ArcReel/issues/1526)) ([94c29af](https://github.com/ArcReel/ArcReel/commit/94c29af30b1bc2f74281f0cd52e596e562b397c6))
* **video:** 视频模型按用途（图生/参考生）分桶配置，缺能力或引用失效时生成入口报错并指引修复 ([#1539](https://github.com/ArcReel/ArcReel/issues/1539)) ([a4b4688](https://github.com/ArcReel/ArcReel/commit/a4b4688777c6ef4133fb8f9742bc84599d0d957b))
* **video:** 选择视频模型时直接看到声音一致性档位与模型规格 ([#1522](https://github.com/ArcReel/ArcReel/issues/1522)) ([7600b28](https://github.com/ArcReel/ArcReel/commit/7600b28daff92d521bc5fd0ca7901d9e1b4bf226))
* **剧本:** 分集拆分与剧本生成支持逐次携带用户意见，遵循强度由正文表达 ([#1699](https://github.com/ArcReel/ArcReel/issues/1699)) ([a925313](https://github.com/ArcReel/ArcReel/commit/a925313f76b54b7511a2033e7a9888f53cf7e523))
* **参考视频:** 广告成片可在对话里点名单元重做，不必逐个到界面上操作 ([#1682](https://github.com/ArcReel/ArcReel/issues/1682)) ([0bc751a](https://github.com/ArcReel/ArcReel/commit/0bc751ad1571aecf9dead4dd050d64bb6b5d5ac6))
* **宫格:** 宫格档位改为方形阶梯，密集档位限 4K 分辨率 ([#1691](https://github.com/ArcReel/ArcReel/issues/1691)) ([7211da7](https://github.com/ArcReel/ArcReel/commit/7211da7a5469d57a53616251b0d688061715cb93))


### 🐛 Bug 修复

* **agent-runtime-profile:** 智能体文案与边界对齐二值生成路线 ([#1605](https://github.com/ArcReel/ArcReel/issues/1605)) ([f899ebe](https://github.com/ArcReel/ArcReel/commit/f899ebeb063bc549c647e10be96f9158bb481a99))
* **Agnes 视频:** 修复成片下载失败与成片时长误记 ([#1685](https://github.com/ArcReel/ArcReel/issues/1685)) ([bbd41b6](https://github.com/ArcReel/ArcReel/commit/bbd41b6f4fe9b8070fde6e5616d716e64d92b43f))
* **auth:** 供应商配置与凭证接口补上登录校验，未登录不再可读写 ([#1542](https://github.com/ArcReel/ArcReel/issues/1542)) ([2a7428d](https://github.com/ArcReel/ArcReel/commit/2a7428d705df90ee61d81133c3b612fc74ff3ead))
* **cost-estimation:** 修正宫格实付在重复条目编号下被重复计入合计 ([#1684](https://github.com/ArcReel/ArcReel/issues/1684)) ([f1fb200](https://github.com/ArcReel/ArcReel/commit/f1fb20014d1e0aaf0d6ff9c99416e246529c5d19))
* **cost-store:** 切换项目后迟到的费用估算不再覆盖当前项目显示 ([#1687](https://github.com/ArcReel/ArcReel/issues/1687)) ([1732958](https://github.com/ArcReel/ArcReel/commit/173295822c292e6bf7ea5b32ecd94c587fae3bb1))
* **files:** 上传接口按资产名规则校验 name，拒绝越界路径写入 ([#1586](https://github.com/ArcReel/ArcReel/issues/1586)) ([753080f](https://github.com/ArcReel/ArcReel/commit/753080f47ebc050809d2f6e10b1dcc1980e232bc))
* **i18n:** 中文模板文案与英文 key 集合漂移在构建时即报错 ([#1637](https://github.com/ArcReel/ArcReel/issues/1637)) ([5a7524b](https://github.com/ArcReel/ArcReel/commit/5a7524b7c1f135af5d167760db8c60125d097de0))
* **reference-video:** 关闭音频的剧集不再上传参考音频,台词照常下发 ([#1598](https://github.com/ArcReel/ArcReel/issues/1598)) ([ceda08d](https://github.com/ArcReel/ArcReel/commit/ceda08d642f76d23fc0bc0b56027d7badd9c4cdd))
* **reference-video:** 参考音频总时长超出模型上限时在付费前拦截 ([#1557](https://github.com/ArcReel/ArcReel/issues/1557)) ([2c3fb66](https://github.com/ArcReel/ArcReel/commit/2c3fb6624a6de73840eb64bad49ecd8bcacc0923))
* **reference-video:** 参考音频未设置与不可用的提示语义区分 ([#1553](https://github.com/ArcReel/ArcReel/issues/1553)) ([a63abd4](https://github.com/ArcReel/ArcReel/commit/a63abd4ee84525534001b14b0849c00a3a011b23))
* **reference-video:** 审阅门时长档位解析覆盖自定义供应商，清理死回退分支 ([#1558](https://github.com/ArcReel/ArcReel/issues/1558)) ([09cf9a1](https://github.com/ArcReel/ArcReel/commit/09cf9a14df77eb9497a0d247de90d52ad154fc38))
* **reference-video:** 广告参考图跨编码形式不再漏挂或重复占位 ([#1609](https://github.com/ArcReel/ArcReel/issues/1609)) ([3773dbd](https://github.com/ArcReel/ArcReel/commit/3773dbd719d2268183b8382702c7a7fd418d98de))
* **reference-video:** 智能体修改参考视频拆分改走带锁通道，写盘与网页端保存串行化 ([#1556](https://github.com/ArcReel/ArcReel/issues/1556)) ([12a917b](https://github.com/ArcReel/ArcReel/commit/12a917b989a4960fc138e794dd6560cf3515b141))
* **reference-video:** 视频能力按剧集生效模式解析，被单集覆盖的那一集不再丢参考音频 ([#1555](https://github.com/ArcReel/ArcReel/issues/1555)) ([0f4bc0d](https://github.com/ArcReel/ArcReel/commit/0f4bc0da275b7885e2604ec103364ed696046ec7))
* **reference-video:** 组合字符资产名跨编码形式统一比对，不再误判未登记或漏绑参考图与音色 ([#1595](https://github.com/ArcReel/ArcReel/issues/1595)) ([cbf4375](https://github.com/ArcReel/ArcReel/commit/cbf4375cae5aea564dad5ccc5be211a2cf91f95a))
* **reference-video:** 编辑正文后调整引用标签，仅作说话人的角色不再残留参考图 ([#1554](https://github.com/ArcReel/ArcReel/issues/1554)) ([b9e3b2c](https://github.com/ArcReel/ArcReel/commit/b9e3b2c4b97422bde9363c8d9f0fef77d3f092e3))
* **reference-video:** 网页与智能体同时编辑参考单元时不再互相覆盖，冲突改为提示合并 ([#1606](https://github.com/ArcReel/ArcReel/issues/1606)) ([6416289](https://github.com/ArcReel/ArcReel/commit/6416289e23f5f55dd1102c601a3de759f167f126))
* **skills:** 审查循环防 CodeRabbit 限流假阳性与 rebase 轮次重置 ([#1688](https://github.com/ArcReel/ArcReel/issues/1688)) ([20340a4](https://github.com/ArcReel/ArcReel/commit/20340a4857b6022d79ab49864b5dbea8297352bb))
* **video:** 修正 vidu2.0 的时长与分辨率联动约束，消除无效组合 ([#1610](https://github.com/ArcReel/ArcReel/issues/1610)) ([e7a643d](https://github.com/ArcReel/ArcReel/commit/e7a643dfc4034002c0ea471fb966bfc70192cb6c))
* **video:** 修正可灵有声档位分类、Vidu 参考生视频时长档位与超长提示词静默截断 ([#1587](https://github.com/ArcReel/ArcReel/issues/1587)) ([73a13c4](https://github.com/ArcReel/ArcReel/commit/73a13c4881201145455e0d42c4d674b808b8c859))
* **video:** 视频能力声明收敛为单一真相，参考音频随请求直传 ([#1517](https://github.com/ArcReel/ArcReel/issues/1517)) ([832dc75](https://github.com/ArcReel/ArcReel/commit/832dc757a3fa7f6e8465a92b761a92397730a666))
* **video:** 能力查询与费用估算改按项目生成模式取真正会执行的视频模型 ([#1545](https://github.com/ArcReel/ArcReel/issues/1545)) ([c0f265c](https://github.com/ArcReel/ArcReel/commit/c0f265c3c4cd207f6b3d423ec606d3aec32d2bf5))
* **分镜生视频:** 关闭本集音频后不再向模型描述角色声音特征 ([#1636](https://github.com/ArcReel/ArcReel/issues/1636)) ([5a65ffe](https://github.com/ArcReel/ArcReel/commit/5a65ffe30e2cc36d0131b20f7f8ed00fa14018e1))
* **参考生视频:** 关闭本集音频后不再向模型描述角色声音特征 ([#1631](https://github.com/ArcReel/ArcReel/issues/1631)) ([ffa96fa](https://github.com/ArcReel/ArcReel/commit/ffa96faafc29b3cc10aa70b46590997c40a8d18d))
* **参考直出:** 剧本改动不再清空广告单元已生成的视频，改为提示需重新生成 ([#1657](https://github.com/ArcReel/ArcReel/issues/1657)) ([d9487f2](https://github.com/ArcReel/ArcReel/commit/d9487f2d85d310ca53c8d36e4cfaa1f4c47cc696))
* **参考视频:** 广告成片的过期角标改剧本后立即刷新，版本还原后自动回清 ([#1679](https://github.com/ArcReel/ArcReel/issues/1679)) ([17b6775](https://github.com/ArcReel/ArcReel/commit/17b67752a1c541195bc6b3ffd192157b454dac84))
* **参考视频:** 点名重做撞上同一 unit 的在途任务时拒绝并说明，不再静默沿用 ([#1690](https://github.com/ArcReel/ArcReel/issues/1690)) ([bb40e83](https://github.com/ArcReel/ArcReel/commit/bb40e83045664f1b837284d046677c62dad1d269))
* **归档导入导出:** 英文/越南语用户不再收到中文诊断提示 ([#1634](https://github.com/ArcReel/ArcReel/issues/1634)) ([43cfcbe](https://github.com/ArcReel/ArcReel/commit/43cfcbef1186d45bc4a5b1c96fd61bfe793eaccc))
* **生成:** 中转站供应商结构化输出改走三档降级，失败时给出可读提示 ([#1686](https://github.com/ArcReel/ArcReel/issues/1686)) ([c3f8900](https://github.com/ArcReel/ArcReel/commit/c3f890076df1f3b7c76f65ce6af558c60c71027a))
* **生成:** 参考生视频的无参考图镜头改用图生视频模型生成 ([#1629](https://github.com/ArcReel/ArcReel/issues/1629)) ([709dcf9](https://github.com/ArcReel/ArcReel/commit/709dcf95ad0f58c45d7dab2f11b7700be87e995f))
* **生成:** 参考生视频项目的逐条视频生成给出正确指引 ([#1614](https://github.com/ArcReel/ArcReel/issues/1614)) ([b0a2ce5](https://github.com/ArcReel/ArcReel/commit/b0a2ce5b18232db11ca3c585b9df824caab22f54))
* **生成:** 自定义模型换接口后不再接续轮询旧生成任务 ([#1655](https://github.com/ArcReel/ArcReel/issues/1655)) ([d9ea477](https://github.com/ArcReel/ArcReel/commit/d9ea477b49b010e9ddd001ffac4360d76ff3f77a))
* **视频生成:** 中断续跑沿用入队时选定的模型，不再换模型继续 ([#1633](https://github.com/ArcReel/ArcReel/issues/1633)) ([af75c71](https://github.com/ArcReel/ArcReel/commit/af75c714b0214152e69f405bc720162c6682016b))
* **设置:** 模型候选接口失败时给出可感知的错误态与重试入口 ([#1628](https://github.com/ArcReel/ArcReel/issues/1628)) ([472532c](https://github.com/ArcReel/ArcReel/commit/472532cd653064621ca421b2545f3baf119cd3a0))
* **设置:** 精简模型列表加载失败的提示文案 ([c02bdbc](https://github.com/ArcReel/ArcReel/commit/c02bdbc5d6893efb6691d2ad52beed0664b01d32))
* **资产:** 资产名读写统一按 NFC 归一，同一名字不再产生重复资产与配音映射错位 ([#1625](https://github.com/ArcReel/ArcReel/issues/1625)) ([25b14ab](https://github.com/ArcReel/ArcReel/commit/25b14abd634c7818a24a309ce7cbbe9a102cf1ad))
* **配置解析:** 项目里只填供应商名时不再静默换用其他供应商 ([#1626](https://github.com/ArcReel/ArcReel/issues/1626)) ([4eab9ec](https://github.com/ArcReel/ArcReel/commit/4eab9ec4984999a686c32eef5919fa9d87676248))


### ♻️ 重构

* **config:** 图片模型解析收敛到通用「默认 + 能力桶」四级骨架 ([#1535](https://github.com/ArcReel/ArcReel/issues/1535)) ([9ef7561](https://github.com/ArcReel/ArcReel/commit/9ef7561cafc59eb9516822c4f7fdd0a89ef86bd8))
* **供应商能力:** 视频模型的图生/参考生/文生能力收敛到单一声明处 ([#1630](https://github.com/ArcReel/ArcReel/issues/1630)) ([a7e78bd](https://github.com/ArcReel/ArcReel/commit/a7e78bdb1e0853869c818142acba6f245115fe54))
* **剧本审核:** 两条审核路线共用同一套草稿状态机 ([#1623](https://github.com/ArcReel/ArcReel/issues/1623)) ([3d5f5e6](https://github.com/ArcReel/ArcReel/commit/3d5f5e6e11c2d594faf782ea640ace247da75a7b)), closes [#1617](https://github.com/ArcReel/ArcReel/issues/1617)
* **参考视频:** 声音档收为渲染入口必填，杜绝无声项目被按有声渲染 ([#1656](https://github.com/ArcReel/ArcReel/issues/1656)) ([e6f6cfa](https://github.com/ArcReel/ArcReel/commit/e6f6cfaab936ac0c0dd447caee30ff2b4ba0487e))
* **参考视频:** 提及解析统一输出规范形，含 BOM 的名称前后端判定一致 ([#1654](https://github.com/ArcReel/ArcReel/issues/1654)) ([630a81e](https://github.com/ArcReel/ArcReel/commit/630a81e441973681291474e7718af00bcbe499ef))
* **生成:** 视频身份解析统一走入队钉住的执行身份 ([#1658](https://github.com/ArcReel/ArcReel/issues/1658)) ([7920f8f](https://github.com/ArcReel/ArcReel/commit/7920f8f7a7b0bc6674059c2b5d66aa0517dbf414))
* **生成路线:** 能力查询、费用估算与声音一致性按项目生成路线一次定轴 ([#1601](https://github.com/ArcReel/ArcReel/issues/1601)) ([2e81e32](https://github.com/ArcReel/ArcReel/commit/2e81e32d966054e2434f0c40a3143d91cdbcbc3f))
* **配置:** registry 能力 token 收敛为封闭词汇表，删除零消费声明 ([#1652](https://github.com/ArcReel/ArcReel/issues/1652)) ([5aa00cc](https://github.com/ArcReel/ArcReel/commit/5aa00ccbde8d7e48fe8c14368979ce292576e73f))


### 📚 文档

* **CONTEXT:** 逐条生成端点词条与路线锁定后的行为对齐 ([#1639](https://github.com/ArcReel/ArcReel/issues/1639)) ([6d8c417](https://github.com/ArcReel/ArcReel/commit/6d8c417e8481ec3784f44300667a8541ce47b7da))
* **cost:** 记录费用归属以记账 key 为强证据的决策 ([#1502](https://github.com/ArcReel/ArcReel/issues/1502)) ([440a67c](https://github.com/ArcReel/ArcReel/commit/440a67c861de8cbbbc2d9849ab472ba59ddc58c3))
* **security:** 建立正式安全基线 ([#1668](https://github.com/ArcReel/ArcReel/issues/1668)) ([f9c2d22](https://github.com/ArcReel/ArcReel/commit/f9c2d228915f3122674ab94e9282775e53b08278))
* **skills:** 补记 CI 重跑不含上游修复;afk 清尾立项改为直接建 issue ([#1665](https://github.com/ArcReel/ArcReel/issues/1665)) ([8ce4ec3](https://github.com/ArcReel/ArcReel/commit/8ce4ec343386b253b739fddbfa36d71196b2cffb))
* **上传:** 说明镜头上传与通用上传表的边界及判据 ([#1632](https://github.com/ArcReel/ArcReel/issues/1632)) ([56bc0ad](https://github.com/ArcReel/ArcReel/commit/56bc0ad09ae6f4ffc3c965a293bc98356814f932))
* 优化产品首页与使用文档 ([6883b9f](https://github.com/ArcReel/ArcReel/commit/6883b9fd4cfc546c68c3f84c5c4f0c81edab677e))
* 供应商能力文档收敛为真相源指针，新增执行期判据同源 ADR，审查循环补误报终态出口 ([#1622](https://github.com/ArcReel/ArcReel/issues/1622)) ([0f92a2b](https://github.com/ArcReel/ArcReel/commit/0f92a2bb3513a76615396c0e0e7f983bfc5e51d1))
* 前端异步纪律与审查循环补批次复盘约定,测试替身收敛入 fakes 模块 ([#1648](https://github.com/ArcReel/ArcReel/issues/1648)) ([b679c29](https://github.com/ArcReel/ArcReel/commit/b679c293b92b50acd2e738c1a747b380e8aa6c22))
* 执行身份与锁定入词汇表，统一「钉住」→「锁定」用词 ([#1664](https://github.com/ArcReel/ArcReel/issues/1664)) ([8fdf53a](https://github.com/ArcReel/ArcReel/commit/8fdf53a2108f0841505a88a943ff08dd03d3a301))
* **智能体:** 修正宫格分镜图技能文档的产物路径与切割产物说明 ([#1698](https://github.com/ArcReel/ArcReel/issues/1698)) ([a19cd9d](https://github.com/ArcReel/ArcReel/commit/a19cd9dc95e3aab224e1246fae207a64b39e1b49))
* 添加安装配置与故障排查 FAQ ([#1659](https://github.com/ArcReel/ArcReel/issues/1659)) ([d76082e](https://github.com/ArcReel/ArcReel/commit/d76082e11dd3e1ada50a2746187ef3c5e5ceda13))
* 清理生成路线口径残留注释 ([#1613](https://github.com/ArcReel/ArcReel/issues/1613)) ([0dee5fb](https://github.com/ArcReel/ArcReel/commit/0dee5fb51feddf2c46a050d3d21bee9db53e20d3))
* **生成路线:** 路线锁定的决策依据与业界调研入档，能力与骨架文档按项目路线归口 ([#1604](https://github.com/ArcReel/ArcReel/issues/1604)) ([a16e5a3](https://github.com/ArcReel/ArcReel/commit/a16e5a35d9af88f2cd2e1978744e1de34494f595))
* 能力真相源与执行模型口径入档,审查与 AFK 流程 skill 修订 ([#1582](https://github.com/ArcReel/ArcReel/issues/1582)) ([88eadb3](https://github.com/ArcReel/ArcReel/commit/88eadb38993dca6305303e3f1161e0f1932553d0))

## [0.24.0](https://github.com/ArcReel/ArcReel/compare/v0.23.0...v0.24.0) (2026-07-29)

### 🌟 版本亮点

* **新手引导覆盖完整上手路径：** 从项目大厅、只读示例工作台一路引导到供应商与 Agent 设置，并可随时重新查看。
* **尾帧正式可控：** 分镜可上传或选择尾帧，系统会按模型能力限制入口；Veo 同时支持 4K，并按分辨率与参考图收窄可选时长。
* **广告/短片与分集调整更直接：** 参考生视频拥有专用画布，可直接修改视频单元时长和口播；分集规划支持部分或完整重置。
* **任务和生成费用状态更可信：** 生成任务可按状态筛选并实时刷新，参考生视频的预计费用与实际费用按执行模型、时长和声音能力计算。


### ✨ 新功能

* **agent:** 智能体入队参考视频时先就时长取档向用户确认 ([#1452](https://github.com/ArcReel/ArcReel/issues/1452)) ([1927837](https://github.com/ArcReel/ArcReel/commit/19278378b8da83727e74c7fe5a261bc6a097ac0b))
* **agent:** 智能体可一键重置分集规划，从损坏的分集账本中恢复 ([#1377](https://github.com/ArcReel/ArcReel/issues/1377)) ([d618dbd](https://github.com/ArcReel/ArcReel/commit/d618dbd03a96fe6648d9d61ba039e62575ee883b))
* **frontend:** 模型不支持尾帧时行内警示并提供一键清除 ([#1399](https://github.com/ArcReel/ArcReel/issues/1399)) ([03fb4f4](https://github.com/ArcReel/ArcReel/commit/03fb4f45662966cf189728242efd373c4b455795))
* **onboarding:** 引导文案改用界面上真实的入口名指路 ([#1323](https://github.com/ArcReel/ArcReel/issues/1323)) ([b2722a5](https://github.com/ArcReel/ArcReel/commit/b2722a55c4b00ec53c23898ec5d0b7a19793cea8))
* **onboarding:** 引导示例项目可点进只读工作台预览 ([#1320](https://github.com/ArcReel/ArcReel/issues/1320)) ([0b049e3](https://github.com/ArcReel/ArcReel/commit/0b049e38bb28a2b234616a222bc80e5ee46b0a25))
* **onboarding:** 新手引导带你逛完演示项目工作台，全程 11 步 ([#1322](https://github.com/ArcReel/ArcReel/issues/1322)) ([a8d7544](https://github.com/ArcReel/ArcReel/commit/a8d75449346b70f826805bfc2eb063f5b63cfa14))
* **onboarding:** 新手引导延伸到设置页，带你配好供应商与 Agent ([#1318](https://github.com/ArcReel/ArcReel/issues/1318)) ([954f65e](https://github.com/ArcReel/ArcReel/commit/954f65ed701f0be534d114850d57cb2886fcbf46))
* **onboarding:** 首次引导在大厅逐步高亮真实入口，并展示示例项目卡 ([#1317](https://github.com/ArcReel/ArcReel/issues/1317)) ([f96dde1](https://github.com/ArcReel/ArcReel/commit/f96dde1ed4e32f5bf9cf6355f36cbd653ae21d9e))
* **onboarding:** 首次进入自动弹出使用引导，设置页可随时重看 ([#1309](https://github.com/ArcReel/ArcReel/issues/1309)) ([3efc418](https://github.com/ArcReel/ArcReel/commit/3efc418e8415215821f06fe305fa2a7d216438fd))
* **providers:** 视频模型能力覆盖可在设置中读写并即时生效 ([#1312](https://github.com/ArcReel/ArcReel/issues/1312)) ([dff53fb](https://github.com/ArcReel/ArcReel/commit/dff53fba5d026251dc774d56bfab4614b38c9ee1))
* **providers:** 自定义供应商视频模型能力支持按模型覆盖 ([#1311](https://github.com/ArcReel/ArcReel/issues/1311)) ([bf0ec2a](https://github.com/ArcReel/ArcReel/commit/bf0ec2ae31f9cafde6d96c1a371f00c33c150f8f))
* **script:** 剧本生成与逐镜头时长按当前分辨率、参考图模式过滤可选秒数 ([#1442](https://github.com/ArcReel/ArcReel/issues/1442)) ([5c7c36c](https://github.com/ArcReel/ArcReel/commit/5c7c36c04f4b26ab7a9d32bff3018966d3838b3f))
* **settings:** 视频模型可在设置里查看尾帧判定并按需强制开关 ([#1321](https://github.com/ArcReel/ArcReel/issues/1321)) ([225b2d6](https://github.com/ArcReel/ArcReel/commit/225b2d61f9991f79f0a835d673e625ede829bd61))
* **tasks:** 任务面板按状态筛选，终态任务不再自动消失并展示生成警示 ([#1464](https://github.com/ArcReel/ArcReel/issues/1464)) ([f1ff013](https://github.com/ArcReel/ArcReel/commit/f1ff0132aacae740e6a140149296146cc6ca82c8))
* **tasks:** 生成完成后任务状态与参考生视频成片实时刷新，不再等轮询 ([#1410](https://github.com/ArcReel/ArcReel/issues/1410)) ([d8cdcaf](https://github.com/ArcReel/ArcReel/commit/d8cdcaf0087de0635380b4505925f1945acb456d))
* **video:** ad 参考直出画布可直接改镜头时长与口播文案 ([#1413](https://github.com/ArcReel/ArcReel/issues/1413)) ([d433d90](https://github.com/ArcReel/ArcReel/commit/d433d9049e95679f726ee59bbce4fc9944b63a9c))
* **video:** Veo 支持 4K 输出，参考生视频与高分辨率下时长选项按官方约束收窄 ([#1407](https://github.com/ArcReel/ArcReel/issues/1407)) ([db69463](https://github.com/ArcReel/ArcReel/commit/db6946396c2ab8277837e08c096b674ba9c30ef1))
* **video:** 分集规划支持从指定集数起部分重置，保留在前剧集并续接编号 ([#1414](https://github.com/ArcReel/ArcReel/issues/1414)) ([ad6da4e](https://github.com/ArcReel/ArcReel/commit/ad6da4e50068b3b2f74b21142fb494a84cc4cd4c))
* **video:** 分集调整改走重置后重新规划，删除一次性重排入口 ([#1416](https://github.com/ArcReel/ArcReel/issues/1416)) ([ca73ed6](https://github.com/ArcReel/ArcReel/commit/ca73ed6a6c2152200e618d0e86fbc132005268fb))
* **video:** 参考视频按模型支持的时长档位生成，与剧本时长不一致时生成前先确认 ([#1451](https://github.com/ArcReel/ArcReel/issues/1451)) ([6a41a14](https://github.com/ArcReel/ArcReel/commit/6a41a14961a5cb8950d1174bfba08ebcffc1c916))
* **video:** 广告参考生视频进入按分组组织的专用画布，不再混入不生效的分镜编辑入口 ([#1362](https://github.com/ArcReel/ArcReel/issues/1362)) ([e36c181](https://github.com/ArcReel/ArcReel/commit/e36c1819f17559c5a6760678be9231a121b39632))
* **video:** 源文被改动后拒绝继续分集规划，避免静默切出错误内容 ([#1405](https://github.com/ArcReel/ArcReel/issues/1405)) ([15174d8](https://github.com/ArcReel/ArcReel/commit/15174d8bdb68edccda701a795176126be92146bc))
* **video:** 老项目升级不再机械反推分集位置，重新规划改走一次全量重置 ([#1421](https://github.com/ArcReel/ArcReel/issues/1421)) ([a536495](https://github.com/ArcReel/ArcReel/commit/a536495b900773ee0de923fbf3026b1bd0681e1e))
* **video:** 镜头尾帧支持上传或从项目内选图，快照留存不随源图变动 ([#1342](https://github.com/ArcReel/ArcReel/issues/1342)) ([80b6161](https://github.com/ArcReel/ArcReel/commit/80b61618ca61dbd3acb45216d9cf8f6d2ece75ba))
* **video:** 镜头详情可设置尾帧，支持项目内选图或上传并按模型能力门控 ([#1344](https://github.com/ArcReel/ArcReel/issues/1344)) ([26249e2](https://github.com/ArcReel/ArcReel/commit/26249e2e1e40ac72835467f35d0a7fbcbbe49d98))


### 🐛 Bug 修复

* **archive:** 归档自动修复处理 generated_assets 损坏值，读站点收敛到统一归一化入口 ([#1462](https://github.com/ArcReel/ArcReel/issues/1462)) ([60a61ff](https://github.com/ArcReel/ArcReel/commit/60a61ffa18fd2370b9ab43d257f7331b5753fd98))
* **assets:** 从项目导入资产失败时按界面语言显示资产类型名 ([#1483](https://github.com/ArcReel/ArcReel/issues/1483)) ([767370c](https://github.com/ArcReel/ArcReel/commit/767370c88356c3e7ff0551ccef798f92c7bd3fb9))
* **assets:** 场景、道具、产品设计图不再画进人物 ([#1409](https://github.com/ArcReel/ArcReel/issues/1409)) ([610930f](https://github.com/ArcReel/ArcReel/commit/610930f9bb894321c2776632a8435cc69d647c34))
* **assets:** 资产卡片立绘上传补提交时刻占用复核 ([#1420](https://github.com/ArcReel/ArcReel/issues/1420)) ([53caae0](https://github.com/ArcReel/ArcReel/commit/53caae0fa9dd7c7ce2fe20d2f399fc478627d4a7))
* **config:** 自定义供应商模块可任意顺序独立导入 ([#1337](https://github.com/ArcReel/ArcReel/issues/1337)) ([82250be](https://github.com/ArcReel/ArcReel/commit/82250beedb9748a94e34a1fea9dc27afdf235cae))
* **cost-estimation:** 参考视频的实付费用可按镜头查看 ([#1470](https://github.com/ArcReel/ArcReel/issues/1470)) ([2cb5a48](https://github.com/ArcReel/ArcReel/commit/2cb5a4816ea26cab08db2aaa1f64bcb2174e8d80))
* **cost-estimation:** 参考视频费用预估按实际申请的时长计算 ([#1466](https://github.com/ArcReel/ArcReel/issues/1466)) ([53698cd](https://github.com/ArcReel/ArcReel/commit/53698cd8dffbcbd9a0468e07de93a8a1ae2a6e88))
* **cost-estimation:** 已产生费用合计与真实支出一致，未归属的历史支出单列 ([#1484](https://github.com/ArcReel/ArcReel/issues/1484)) ([d773a3b](https://github.com/ArcReel/ArcReel/commit/d773a3bc112f937c1c77c42d1be0a2861ee2f835))
* **cost-estimation:** 视频费用预估按运行时实际生效的模型与音频档位计算 ([#1485](https://github.com/ArcReel/ArcReel/issues/1485)) ([d946092](https://github.com/ArcReel/ArcReel/commit/d94609236f7579a00024d32e654a775c3ad80753))
* **cost-estimation:** 说书/剧集模式参考生视频的费用预估补上视频项 ([#1472](https://github.com/ArcReel/ArcReel/issues/1472)) ([86790af](https://github.com/ArcReel/ArcReel/commit/86790af799ec106a1be30f0197f7ec7b7360ea8e))
* **cost:** AI Studio 视频费用预估按含音价计算，不采信 audio-off 开关 ([#1433](https://github.com/ArcReel/ArcReel/issues/1433)) ([fbdc0c4](https://github.com/ArcReel/ArcReel/commit/fbdc0c4ef069eb8cb7fe8c2fd661d77d79032634))
* **custom-provider:** 能力覆盖回显与保存的键集合保持一致 ([#1400](https://github.com/ArcReel/ArcReel/issues/1400)) ([4b75a9f](https://github.com/ArcReel/ArcReel/commit/4b75a9f2baadf874192d5d3c1cbea75e57d2ce70))
* **events:** 项目变更不再因快照重建时序而漏播或误报删除 ([#1450](https://github.com/ArcReel/ArcReel/issues/1450)) ([2ed330d](https://github.com/ArcReel/ArcReel/commit/2ed330d2483bcf9fa6847b0012465d876c45a8d1))
* **frontend:** 切换项目时不再误报页面数据刷新失败 ([#1374](https://github.com/ArcReel/ArcReel/issues/1374)) ([18fff21](https://github.com/ArcReel/ArcReel/commit/18fff21287bc9416a9695e605d6b55da36e01d76))
* **frontend:** 快速切换项目时不再被上一个项目迟到的数据覆盖 ([#1359](https://github.com/ArcReel/ArcReel/issues/1359)) ([43dce2d](https://github.com/ArcReel/ArcReel/commit/43dce2dcf6c9028ce768b4325e35fbc66d9edc2f))
* **i18n:** 剧本编辑类错误响应按界面语言呈现，不再混入中文原文 ([#1361](https://github.com/ArcReel/ArcReel/issues/1361)) ([4fa52b6](https://github.com/ArcReel/ArcReel/commit/4fa52b6a113039a6ce2e1a8d05d59e0873e9300d))
* **i18n:** 级联失败任务原因按界面语言正确显示，删除 deprecated /tasks/stream 端点 ([c1faafa](https://github.com/ArcReel/ArcReel/commit/c1faafa29e9fe5d24a65c676234a2472dac612f3))
* **onboarding:** 首次使用引导补齐智能体介绍并理顺文案与跨页转场 ([#1341](https://github.com/ArcReel/ArcReel/issues/1341)) ([3a65d5e](https://github.com/ArcReel/ArcReel/commit/3a65d5e03b91c54172bcc6ac6afa9bf61ece0f16))
* **project:** 快速切换项目时详情不再卡在加载中或残留上一个项目的数据 ([#1403](https://github.com/ArcReel/ArcReel/issues/1403)) ([89b5bd9](https://github.com/ArcReel/ArcReel/commit/89b5bd96093dd445c1c4fa5e6f07f5345bc09d41))
* **routers:** 上传接口项目缺失时报准确的项目不存在文案 ([#1326](https://github.com/ArcReel/ArcReel/issues/1326)) ([55b8936](https://github.com/ArcReel/ArcReel/commit/55b8936e9aa8e214316b26cb3af1ad53f2ce4b99))
* **script:** 剧本资产字段损坏时不再中断进度统计、入队与导出 ([#1419](https://github.com/ArcReel/ArcReel/issues/1419)) ([a0a6d26](https://github.com/ArcReel/ArcReel/commit/a0a6d263d841763990178773dda34cb1eef0ad5a))
* **script:** 剧本资产字段损坏时场景状态计算不再中断 ([#1447](https://github.com/ArcReel/ArcReel/issues/1447)) ([47fb080](https://github.com/ArcReel/ArcReel/commit/47fb080e6bea5c50fecc85dcdf4d17f9843ea8f0))
* **settings:** 供应商模型保存不再被界面无从清理的历史能力覆盖项拦下 ([#1336](https://github.com/ArcReel/ArcReel/issues/1336)) ([6fcc266](https://github.com/ArcReel/ArcReel/commit/6fcc2662997ecdd8957673139c20c43cbc41b54b))
* **tasks:** 任务失败原因按界面语言显示，不再固定中文 ([#1402](https://github.com/ArcReel/ArcReel/issues/1402)) ([42221af](https://github.com/ArcReel/ArcReel/commit/42221af07e1b95008cfd13f7455e6f79fd964a5b))
* **tasks:** 参考图跳过警示中的资产类型显示本地化名称 ([#1471](https://github.com/ArcReel/ArcReel/issues/1471)) ([8c139c5](https://github.com/ArcReel/ArcReel/commit/8c139c5262f6b5ef3318f5a2b167f5b5f8007b0d))
* **video:** Veo 参考图与 1080p/4K 下时长不合规时给出可读拒绝 ([#1338](https://github.com/ArcReel/ArcReel/issues/1338)) ([519a37e](https://github.com/ArcReel/ArcReel/commit/519a37e016b52a738d7c6cd730b1628af2087110))
* **video:** 剧本 generated_assets 损坏时视频入队不再整批中断 ([#1398](https://github.com/ArcReel/ArcReel/issues/1398)) ([70a48f0](https://github.com/ArcReel/ArcReel/commit/70a48f0b6e0169364f94d96f60111e777f8878ba))
* **video:** 参考生视频重试与重新生成时生成按钮全程禁用，不会重复入队 ([#1376](https://github.com/ArcReel/ArcReel/issues/1376)) ([d479c68](https://github.com/ArcReel/ArcReel/commit/d479c6807304e61a9c5394d5be3c9d5fbaf01a06))
* **video:** 后端不支持尾帧时拒绝生成而非静默丢帧 ([#1339](https://github.com/ArcReel/ArcReel/issues/1339)) ([3a200bc](https://github.com/ArcReel/ArcReel/commit/3a200bc49fedca4cc784ebbaeb2c01539cc84fbd))
* **video:** 尾帧选图器移除角色与场景分组 ([#1363](https://github.com/ArcReel/ArcReel/issues/1363)) ([2cb284f](https://github.com/ArcReel/ArcReel/commit/2cb284fbfa71d2ae0e26b4d2a77a3c139be63923))
* **video:** 尾帧选图拒收超大源文件，非法项目名或剧本路径返回可读错误 ([#1346](https://github.com/ArcReel/ArcReel/issues/1346)) ([4c00d0d](https://github.com/ArcReel/ArcReel/commit/4c00d0dc77da4b54e00fd0f5b5505a10493c07e4))
* **video:** 尾帧选图超限改用专属文案，非法剧本文件与选图超限统一返回 400 ([#1364](https://github.com/ArcReel/ArcReel/issues/1364)) ([27ec54f](https://github.com/ArcReel/ArcReel/commit/27ec54f018c59aa2894db1cea09449229088795e))
* **video:** 广告项目参考生视频模式下不再允许设置尾帧 ([#1360](https://github.com/ArcReel/ArcReel/issues/1360)) ([ec01e15](https://github.com/ArcReel/ArcReel/commit/ec01e15c09beef2e292a2ead6ca987433f180485))
* **video:** 生成入队从点击那一刻起就占用资源，请求失败自动解除 ([#1404](https://github.com/ArcReel/ArcReel/issues/1404)) ([fae6af6](https://github.com/ArcReel/ArcReel/commit/fae6af67f16c5e5fa1fbfb3c45d1919eae2d2170))
* **video:** 视频入队对非法分镜图引用给出可读拒绝原因，不再返回通用 500 ([#1375](https://github.com/ArcReel/ArcReel/issues/1375)) ([915662f](https://github.com/ArcReel/ArcReel/commit/915662f9363c2d409785b138a3e36a640483d829))
* **video:** 视频生成拒收越界或非法的分镜图路径，失败原因可读 ([#1358](https://github.com/ArcReel/ArcReel/issues/1358)) ([d23193b](https://github.com/ArcReel/ArcReel/commit/d23193b0750c92692dba2b8d3cdbe70a7aa228a1))
* **video:** 设置了尾帧的镜头生成视频时带上尾帧，不可用时明确报错 ([#1343](https://github.com/ArcReel/ArcReel/issues/1343)) ([0d9cedb](https://github.com/ArcReel/ArcReel/commit/0d9cedb12d1db73168a1ed21ff7a890b1336894e))


### ♻️ 重构

* **frontend:** 占用判定的提交时刻复核统一走 tasks-store 的 isResourceBusy ([#1446](https://github.com/ArcReel/ArcReel/issues/1446)) ([568b1e9](https://github.com/ArcReel/ArcReel/commit/568b1e9e80fbeb2833d6be54a3160d9ed783167a))
* **frontend:** 模型能力收敛到单一管道，警告随模型与能力覆盖变更自动更新 ([#1434](https://github.com/ArcReel/ArcReel/issues/1434)) ([54a076b](https://github.com/ArcReel/ArcReel/commit/54a076b4764157ccd2d841ff6bcb9598cc7d8290))
* **frontend:** 资源占用判定的 kind 参数收紧为联合类型 ([#1460](https://github.com/ArcReel/ArcReel/issues/1460)) ([ddc281a](https://github.com/ArcReel/ArcReel/commit/ddc281a252134c9ba71ffcd3217d29024fb47417))
* **lib:** 收编 lib.config 导入分层，引入 import-linter 契约 ([#1406](https://github.com/ArcReel/ArcReel/issues/1406)) ([c5d4a08](https://github.com/ArcReel/ArcReel/commit/c5d4a08fe423fed8a5a0340b166168f301da623e))
* **media-generator:** 费用记账 segment_id 判定收敛为单点函数 ([#1482](https://github.com/ArcReel/ArcReel/issues/1482)) ([9884add](https://github.com/ArcReel/ArcReel/commit/9884addd59e940a1fc3bc7e30db27bfc0192ab10))
* **onboarding:** 演示工作台的只读禁用统一由组件直读判定 ([#1330](https://github.com/ArcReel/ArcReel/issues/1330)) ([e47a3a7](https://github.com/ArcReel/ArcReel/commit/e47a3a72553edb97d05108e4879429cd42d7e8f9))
* **reference-video:** 参考视频入队前的时长预检不再逐个单元重复查询项目配置 ([#1461](https://github.com/ArcReel/ArcReel/issues/1461)) ([b144a9e](https://github.com/ArcReel/ArcReel/commit/b144a9ef14143bc95894ddf33a9aa28463550232))
* **reference-video:** 收敛剧本 reference_video 戳判定为单一谓词 ([#1487](https://github.com/ArcReel/ArcReel/issues/1487)) ([e065b0b](https://github.com/ArcReel/ArcReel/commit/e065b0bb380d96c5b6385f3134cb08e00944e9e7))
* **tasks:** 删除任务事件表的只写不读死代码链 ([#1448](https://github.com/ArcReel/ArcReel/issues/1448)) ([735ed2c](https://github.com/ArcReel/ArcReel/commit/735ed2c3acc78c6a3957ef6b03c18743bfa461b6))
* **video:** 图生视频不再叠加产品参考图，尾帧不支持时不降级 ([#1308](https://github.com/ArcReel/ArcReel/issues/1308)) ([028b9cf](https://github.com/ArcReel/ArcReel/commit/028b9cf5e10355aef50344fc20da8cefb982a5a3))


### 📚 文档

* **agents:** 精简 AGENTS.md 并将前端规范改为按路径加载 ([#1463](https://github.com/ArcReel/ArcReel/issues/1463)) ([62b8b80](https://github.com/ArcReel/ArcReel/commit/62b8b80820ea4e524c22d0037a038eeac89d0c80))
* **out-of-scope:** 记录智能体运行时不提供后端替换选项的拒绝决策 ([bff4a67](https://github.com/ArcReel/ArcReel/commit/bff4a678d427ed3c0c3acf795582a0b14d36982a))
* **skills:** 清尾轮拆为分拣、验证、立项三段并新增 origin/main 缺陷验证 ([22ce34b](https://github.com/ArcReel/ArcReel/commit/22ce34b8f586c2182802d4256f811143a16a2a8e))
* **video:** 分集账本文档对齐重置与源文指纹的实际行为 ([#1422](https://github.com/ArcReel/ArcReel/issues/1422)) ([0594b51](https://github.com/ArcReel/ArcReel/commit/0594b51582ed8721c24a0233e8de74392849c9a0))

## [0.23.0](https://github.com/ArcReel/ArcReel/compare/v0.22.0...v0.23.0) (2026-07-24)

### 🌟 版本亮点

* **图片可以按指令修改：** 资产图和分镜图新增图片编辑入口，编辑结果保存为新版本，并与其他生成任务保持互斥。
* **内容整理结果先确认再使用：** 旁白/解说与参考生视频的内容整理由服务端生成结构化结果，参考生视频需完成内容确认后才进入视觉生成。
* **文本模型按任务档位配置：** 设置页提供默认、简单和复杂文本模型，旧配置自动迁移。
* **费用与项目切换更可靠：** 自定义供应商价格进入生成费用估算，项目和会话切换不再串数据，错误响应也不再泄露服务器路径。


### ✨ 新功能

* **agent-runtime:** 新增 edit_images 工具，Agent 会话内可指令式编辑设计图/分镜图 ([#1197](https://github.com/ArcReel/ArcReel/issues/1197)) ([d7019d4](https://github.com/ArcReel/ArcReel/commit/d7019d4d22af1312a59a7d04f49ef84934944639))
* **config:** 文本模型按简单/复杂档位配置，旧任务级设置自动迁移 ([#1190](https://github.com/ArcReel/ArcReel/issues/1190)) ([0bbe8e9](https://github.com/ArcReel/ArcReel/commit/0bbe8e9b6ef3e2627f13e685866bf179f733d7f5))
* **frontend:** 前端入队动作层收拢乐观占用打标，并透出取消窗口期的去重反馈 ([#1230](https://github.com/ArcReel/ArcReel/issues/1230)) ([5c48c33](https://github.com/ArcReel/ArcReel/commit/5c48c33707ddc479733fec18725ea44568a9ce58))
* **frontend:** 图片卡片编辑入口——指令弹窗、占用互斥、版本编辑标记 ([#1198](https://github.com/ArcReel/ArcReel/issues/1198)) ([3c9d284](https://github.com/ArcReel/ArcReel/commit/3c9d28481321feada72e8a9d23d0d7ead623eea9))
* **github:** issue 模版迁移 Issue Forms，必填字段引导完整缺陷信息 ([#1207](https://github.com/ArcReel/ArcReel/issues/1207)) ([6909edd](https://github.com/ArcReel/ArcReel/commit/6909eddc29976d4a7dd1bd3e018b0869f3226909))
* **narration:** step1 片段拆分服务端工具化，subagent 降为薄封装 ([#1196](https://github.com/ArcReel/ArcReel/issues/1196)) ([4611141](https://github.com/ArcReel/ArcReel/commit/461114104de7e665ea66fa93111c62f55324ba48))
* **reference-video:** step1 拆分服务端工具化，产物升级为结构化 JSON ([#1192](https://github.com/ArcReel/ArcReel/issues/1192)) ([0c2f149](https://github.com/ArcReel/ArcReel/commit/0c2f14917b30509fb96ef250071bb733310c7a26))
* **reference-video:** step1 拆分纳入 web 审核 gate，确认后才放行视觉生成 ([#1199](https://github.com/ArcReel/ArcReel/issues/1199)) ([f5d8be0](https://github.com/ArcReel/ArcReel/commit/f5d8be0e1c545a2825be2429f13d60e559353fc3))
* **server:** 图片指令式编辑后端通道——设计图与分镜图按指令微调，旧图自动进版本历史 ([#1187](https://github.com/ArcReel/ArcReel/issues/1187)) ([8c87a9c](https://github.com/ArcReel/ArcReel/commit/8c87a9cd3adf72b589e798094c9fd125b3a0e627))
* **server:** 新增 GenerationContext 单次解析入口模块 [Spec [#1161](https://github.com/ArcReel/ArcReel/issues/1161)] ([#1194](https://github.com/ArcReel/ArcReel/issues/1194)) ([4610fa5](https://github.com/ArcReel/ArcReel/commit/4610fa51e24ee26d2e4844b16ad05448f1bb0dc3))
* **settings:** 文本模型配置改按任务档位（默认/简单/复杂）三档 ([#1202](https://github.com/ArcReel/ArcReel/issues/1202)) ([2def3df](https://github.com/ArcReel/ArcReel/commit/2def3df238527767cb7cafafb43d1eb163b6f9d1))


### 🐛 Bug 修复

* **accounting:** SQLite 跨 session 结算 duration_ms 统一时区口径 ([#1213](https://github.com/ArcReel/ArcReel/issues/1213)) ([24b26a7](https://github.com/ArcReel/ArcReel/commit/24b26a7e33c3b9103315c4462eba43cae294648f)), closes [#1211](https://github.com/ArcReel/ArcReel/issues/1211)
* **accounting:** 记账 provider 取解析层身份，Gemini 文本与图像视频调用合组显示 ([#1206](https://github.com/ArcReel/ArcReel/issues/1206)) ([21914b9](https://github.com/ArcReel/ArcReel/commit/21914b93f21c225e894c3457d1a90029d18d922b))
* **agent-runtime:** task 通知条目补全 subagent 归属 ([#1155](https://github.com/ArcReel/ArcReel/issues/1155)) ([f5eec5c](https://github.com/ArcReel/ArcReel/commit/f5eec5c14027ddf1f3e6878c56e0edbff2376fdf))
* **agent:** 提供完整失败观测信息 ([#1269](https://github.com/ArcReel/ArcReel/issues/1269)) ([6f6f1de](https://github.com/ArcReel/ArcReel/commit/6f6f1de65b27122e84353ac2c44b8968bdec6c76))
* **api:** 上传后概览生成失败不再回传服务器路径 ([#1252](https://github.com/ArcReel/ArcReel/issues/1252)) ([9c94036](https://github.com/ArcReel/ArcReel/commit/9c94036dc7c3d61ce5277d28a30ec539bd25d612)), closes [#1251](https://github.com/ArcReel/ArcReel/issues/1251)
* **assistant:** 切换项目后重置助手时间线，消除跨项目条目混排 ([#1152](https://github.com/ArcReel/ArcReel/issues/1152)) ([b7ec761](https://github.com/ArcReel/ArcReel/commit/b7ec7612c5796d80c932fbd11d4217e32f617a0e))
* **assistant:** 新会话幂等查找按项目隔离，消除切换项目后会话串号 ([#1172](https://github.com/ArcReel/ArcReel/issues/1172)) ([1610c33](https://github.com/ArcReel/ArcReel/commit/1610c33ecf17273c8e68a57d844d839680b1cadf))
* **config:** resolver 对 project.json 嵌套字段的非 dict 脏数据降级而非崩溃 ([#1223](https://github.com/ArcReel/ArcReel/issues/1223)) ([d238535](https://github.com/ArcReel/ArcReel/commit/d238535d2c8e40a1b1ce866b39b02c448c8d2440))
* **cost:** 费用预估贯通自定义供应商价格，图片/Grid/视频/音频不再恒显 0 ([#1214](https://github.com/ArcReel/ArcReel/issues/1214)) ([5b90f34](https://github.com/ArcReel/ArcReel/commit/5b90f344e59ec15350a97bf950f98a803b090823))
* **dashboard:** 任务 HUD 的 task_type 标签本地化（zh/en/vi） ([#1221](https://github.com/ArcReel/ArcReel/issues/1221)) ([f87049b](https://github.com/ArcReel/ArcReel/commit/f87049bc48849c8c70f276148cd56a7f1f95c1f6))
* **frontend:** 助手切换项目或会话时旧请求即时中止，杜绝迟到响应误建 SSE 连接 ([#1280](https://github.com/ArcReel/ArcReel/issues/1280)) ([51d85c8](https://github.com/ArcReel/ArcReel/commit/51d85c8ed2d1e207e982976af25432c30ed163dd))
* **frontend:** 宫格重新生成与图片编辑在资源忙碌时明确拒绝 ([#1279](https://github.com/ArcReel/ArcReel/issues/1279)) ([713dddd](https://github.com/ArcReel/ArcReel/commit/713dddda679091022f59b3e588fac0d72480b5bf))
* **generation:** 修复供应商配置变更期间的 backend 缓存竞态与并发构造泄漏 ([#1224](https://github.com/ArcReel/ArcReel/issues/1224)) ([0befdfd](https://github.com/ArcReel/ArcReel/commit/0befdfd6ed306c91e7663878ebd128656922e3df))
* **grids:** 宫格生成成功文案改走多语言，英越用户不再收到中文提示 ([#1266](https://github.com/ArcReel/ArcReel/issues/1266)) ([ac4fdc5](https://github.com/ArcReel/ArcReel/commit/ac4fdc5f678364d7d811d198e35bfb944f173233))
* **providers:** Declare MiniMax M3 vision capability ([#1298](https://github.com/ArcReel/ArcReel/issues/1298)) ([08b2653](https://github.com/ArcReel/ArcReel/commit/08b26534b5772b5d5e743eab3c779dfd4065f2a0))
* **routers:** 项目列表不再回传服务器内部路径，资源不存在响应统一收口 ([#1300](https://github.com/ArcReel/ArcReel/issues/1300)) ([dfcfea6](https://github.com/ArcReel/ArcReel/commit/dfcfea6ef9f4c572c69f0676ee92bb42b7a6a7a3))
* **script-generator:** ad 剧本生成接线 target_language ([#1151](https://github.com/ArcReel/ArcReel/issues/1151)) ([f3423f0](https://github.com/ArcReel/ArcReel/commit/f3423f032ad88b0b16dda5a384810b9450fdfe84))
* **script-generator:** 能力查询软回退时长与供应商保守默认收敛同源 ([#1244](https://github.com/ArcReel/ArcReel/issues/1244)) ([4270c40](https://github.com/ArcReel/ArcReel/commit/4270c404d65389c521bc80115e11df87005c0d8e))
* **script:** 统一剧本条目时长兜底口径，修脏 duration_seconds 致项目列表 5xx ([#1169](https://github.com/ArcReel/ArcReel/issues/1169)) ([64b0285](https://github.com/ArcReel/ArcReel/commit/64b02854b19a69a7c4735bd5f5123368e1bce32d))
* **security:** 路径包含校验统一走 safe_join，收敛遍历告警 ([#1281](https://github.com/ArcReel/ArcReel/issues/1281)) ([c610e26](https://github.com/ArcReel/ArcReel/commit/c610e2692336c9e043c3226ea21b6bfb463bc4f3))
* **server:** 生成端点错误响应不再泄露服务器路径，异常统一由 app 级处理器映射 ([#1153](https://github.com/ArcReel/ArcReel/issues/1153)) ([b13a423](https://github.com/ArcReel/ArcReel/commit/b13a423764103e8d214e897e3aef40ee8329983f))
* **settings:** 用量筛选下拉显示供应商名称而非内部 provider id ([#1189](https://github.com/ArcReel/ArcReel/issues/1189)) ([4ce0dea](https://github.com/ArcReel/ArcReel/commit/4ce0deae004a30693b5d28abb9fad11d30c7931c))
* **studio:** 并发刷新项目时不再相互覆盖，编辑与实时事件同时刷新不再丢失更新 ([#1186](https://github.com/ArcReel/ArcReel/issues/1186)) ([a5ea907](https://github.com/ArcReel/ArcReel/commit/a5ea907c7b95526f9757f867ed05c526602463c6))
* **tasks:** 统一任务活跃状态派生，重试任务不再被历史失败状态遮挡 ([#1156](https://github.com/ArcReel/ArcReel/issues/1156)) ([f65d045](https://github.com/ArcReel/ArcReel/commit/f65d0450cf965b3abdac763bc38f95c137a27fab))
* **validation:** 剧集校验遇非法 content_mode 不再抛异常，改结构化错误 ([#1185](https://github.com/ArcReel/ArcReel/issues/1185)) ([0fdb474](https://github.com/ArcReel/ArcReel/commit/0fdb474dcf3289a05ff771a0f73e6ed30e46ed0c))


### ♻️ 重构

* **accounting:** 自定义供应商价格解析抽为仓储共享方法，预估与记账口径一致 ([#1225](https://github.com/ArcReel/ArcReel/issues/1225)) ([d9149f8](https://github.com/ArcReel/ArcReel/commit/d9149f8483db060056cbd075144af52d1554ac62))
* **api:** 路由错误处理迁移收尾，报错不再泄漏服务器路径 ([#1250](https://github.com/ArcReel/ArcReel/issues/1250)) ([5cea342](https://github.com/ArcReel/ArcReel/commit/5cea3420048a90ee05cb34b2ee79a1259d23382c))
* **config:** resolution 解析收编 ConfigResolver，删除 resolution_resolver 独立模块 ([#1184](https://github.com/ArcReel/ArcReel/issues/1184)) ([4dbdf3c](https://github.com/ArcReel/ArcReel/commit/4dbdf3c570c7ec1f2c32e39e32652b69e801a16e))
* **cost-estimation:** 费用预估图片/视频解析改直调 ConfigResolver ([#1193](https://github.com/ArcReel/ArcReel/issues/1193)) ([d130878](https://github.com/ArcReel/ArcReel/commit/d13087885307ebae798cb5ac7ca86da5eb39016a))
* **generation-tasks:** 五类生成任务收口 GenerationContext 单次解析 ([#1201](https://github.com/ArcReel/ArcReel/issues/1201)) ([5d3f7d4](https://github.com/ArcReel/ArcReel/commit/5d3f7d42478a7e06248a0d1aedfe7a892d5f10ba))
* **generation:** 图片编辑改用生成上下文单点解析并清理旧解析入口 ([#1229](https://github.com/ArcReel/ArcReel/issues/1229)) ([1a5f08d](https://github.com/ArcReel/ArcReel/commit/1a5f08d2a347df0076b8fc67ecadc1fe50ffc26f))
* **ledger:** 记账三通道落地并迁移全部生成路径记账调用点 ([#1203](https://github.com/ArcReel/ArcReel/issues/1203)) ([44f823e](https://github.com/ArcReel/ArcReel/commit/44f823e5839b19b7bf01d14088f7ef195ad31809))
* **server:** 参考视频与 resume 任务的 provider 解析收口到 GenerationContext ([#1200](https://github.com/ArcReel/ArcReel/issues/1200)) ([07923a2](https://github.com/ArcReel/ArcReel/commit/07923a29c9d28713bd721219ef8aba4639904e8a))
* **usage:** 删除用量追踪透传层，读侧就地展开为仓储直调 ([#1205](https://github.com/ArcReel/ArcReel/issues/1205)) ([d4a40ff](https://github.com/ArcReel/ArcReel/commit/d4a40ff8c6ed7dbe58bb095289d9190bceb5828a))
* **usage:** 记账结算收口为结算值对象与共享结算函数，费用计算器改收 PricingParams ([#1195](https://github.com/ArcReel/ArcReel/issues/1195)) ([207f2e7](https://github.com/ArcReel/ArcReel/commit/207f2e7a09a781428294e38b5fb64585a36850fa))


### 📚 文档

* **adr:** 重排撞号编号——image-edit-forks 让号 0050、text-backend-capability-tiers 让号 0051 ([a77b1f3](https://github.com/ArcReel/ArcReel/commit/a77b1f376ee4421df5fd608f94c1bbf3dfadc930))
* **claude-md:** 固化前端占用感知控件接线 checklist ([#1220](https://github.com/ArcReel/ArcReel/issues/1220)) ([660abc6](https://github.com/ArcReel/ArcReel/commit/660abc6d3f0f3925650dba96dc73b1c70a233afb))

## [0.22.0](https://github.com/ArcReel/ArcReel/compare/v0.21.0...v0.22.0) (2026-07-15)

### 🌟 版本亮点

* **画面与视频提示词质量提升：** 分镜图和视频提示词按供应商官方实践优化，参考生视频采用更清晰的镜头描述结构。
* **分集规划更尊重创作者要求：** 用户提出的结构性偏好会持续生效，发生偏离时主动提示。
* **生成反馈更加完整：** 多宫格分镜、参考生视频和旁白配音完成后会正确刷新生成费用与通知。


### ✨ 新功能

* **script:** 分镜图与视频提示词按供应商官方实践优化生成质量，参考生视频镜头描述改用四要素结构 ([#1131](https://github.com/ArcReel/ArcReel/issues/1131)) ([1934c38](https://github.com/ArcReel/ArcReel/commit/1934c38e04a333168957e7be680116099a36ead3))


### 🐛 Bug 修复

* **episode-planner:** 分集规划遵循用户结构性偏好，偏离时主动提示 ([#1116](https://github.com/ArcReel/ArcReel/issues/1116)) ([7e078e9](https://github.com/ArcReel/ArcReel/commit/7e078e9dcb7f50418136fe8be61e5dc6968c2b08))
* **episode-planner:** 锚点折叠表补充弯引号、CJK 波浪号与全角直引号 ([#1111](https://github.com/ArcReel/ArcReel/issues/1111)) ([afffba1](https://github.com/ArcReel/ArcReel/commit/afffba1252cfcbc94fa6e5cc32145264b02abe02))
* **frontend:** ProjectChange action 联合类型补全 reference_video_ready/tts_ready ([#1122](https://github.com/ArcReel/ArcReel/issues/1122)) ([3eff885](https://github.com/ArcReel/ArcReel/commit/3eff8856eaab3d0a2db3eeed4a26853411a79149))
* **frontend:** 参考生视频与 TTS 完成事件补全为一等生成完成，刷新费用并显示正确文案 ([#1127](https://github.com/ArcReel/ArcReel/issues/1127)) ([4ff7f0b](https://github.com/ArcReel/ArcReel/commit/4ff7f0b9e1a2d33af761ad48938b91fba9e0a0f0))
* **frontend:** 宫格生成完成后刷新费用面板 ([#1136](https://github.com/ArcReel/ArcReel/issues/1136)) ([44321d0](https://github.com/ArcReel/ArcReel/commit/44321d055484db312877e55beb1e1e16231b59c4))
* **frontend:** 对话行编辑器用稳定 key，删除中间行不再串行内容 ([#1114](https://github.com/ArcReel/ArcReel/issues/1114)) ([0bfb6ee](https://github.com/ArcReel/ArcReel/commit/0bfb6ee4e22c8bdb2a3d1fd715aa46dddb791754))
* **frontend:** 诊断日志下载在 Firefox/Safari 不再因过早回收 Blob 而静默失败 ([#1115](https://github.com/ArcReel/ArcReel/issues/1115)) ([45dedc5](https://github.com/ArcReel/ArcReel/commit/45dedc5b70404a1290d8f014018dcbb38ef453d2))
* **server:** drama/ad 项目生成完成通知按骨架显示正确名词，不再一律标「分镜」 ([#1117](https://github.com/ArcReel/ArcReel/issues/1117)) ([a015213](https://github.com/ArcReel/ArcReel/commit/a0152134a09ceb8ad7ff118acc237acc472a0d35))
* **server:** 多凭证组供应商切换鉴权方式后旧凭证自动清除，切换立即生效 ([#1113](https://github.com/ArcReel/ArcReel/issues/1113)) ([eaa96f5](https://github.com/ArcReel/ArcReel/commit/eaa96f55dd214fe8609174acde47fd3b3ebc4783))
* **server:** 手动预拆分分集在空账本下自愈登记，解除审核确认死锁 ([#1112](https://github.com/ArcReel/ArcReel/issues/1112)) ([0507b1f](https://github.com/ArcReel/ArcReel/commit/0507b1f66e65902bc26abd40ecb22960e398c3e1))
* **skills:** PR 审查轮询能识别 CodeRabbit 限流评论，避免漏审假通过 ([#1128](https://github.com/ArcReel/ArcReel/issues/1128)) ([6915c14](https://github.com/ArcReel/ArcReel/commit/6915c14e214c78f6836a9f8677f8e81f925e4ae6))
* **text:** Gemini 经代理网关的结构化输出恢复枚举约束，剧本生成不再连续失败 ([#1119](https://github.com/ArcReel/ArcReel/issues/1119)) ([0418d7a](https://github.com/ArcReel/ArcReel/commit/0418d7a7270bafd5ef4d860f71cf3e6d40957f2c))


### ♻️ 重构

* **agent_runtime:** 移除 data_dir 三级构造透传与 .agent_data 空目录创建 ([#1126](https://github.com/ArcReel/ArcReel/issues/1126)) ([fc855b4](https://github.com/ArcReel/ArcReel/commit/fc855b4f55283da8a1ea71ce821f3c29b9e4cb76))
* **script:** 剧本节奏建议转为始终注入，移除灰度开关 ([#1118](https://github.com/ArcReel/ArcReel/issues/1118)) ([99a94d3](https://github.com/ArcReel/ArcReel/commit/99a94d36e14085913602a44218186aa204416fe0))
* **server:** 前端页面服务改用 FastAPI 原生挂载，写请求误入页面路径不再返回页面 ([#1094](https://github.com/ArcReel/ArcReel/issues/1094)) ([3f826ff](https://github.com/ArcReel/ArcReel/commit/3f826ff490aa6c3109126169de1978e3012619cf))


### 📚 文档

* **research:** 落库图像/视频提示词官方最佳实践调研报告 ([#1121](https://github.com/ArcReel/ArcReel/issues/1121)) ([63daa73](https://github.com/ArcReel/ArcReel/commit/63daa73103c017d80a9ac472f4524d32c6d33e42))

## [0.21.0](https://github.com/ArcReel/ArcReel/compare/v0.20.1...v0.21.0) (2026-07-10)

### 🌟 版本亮点

* **Agent 时间线更完整也更快：** 中断、提问、生成任务通知与子智能体统一呈现，断线后可续传，长会话不再随历史增长而明显变慢。
* **分集审阅入口更顺手：** 分集规划后可直接查看对应原文，并一键让 Agent 整理该集脚本。
* **可灵供应商开箱可用：** 内置可灵支持 API Key 鉴权、域名迁移和自定义 base URL。


### ✨ 新功能

* **assistant:** 中断、提问答复与后台任务通知在对话时间线稳定呈现 ([#1061](https://github.com/ArcReel/ArcReel/issues/1061)) ([b3790ad](https://github.com/ArcReel/ArcReel/commit/b3790ad7887b39c76921dd77e2eb04e4f155f5e3))
* **assistant:** 会话时间线切换为事件日志单一读源，断线重连按游标续传 ([#1059](https://github.com/ArcReel/ArcReel/issues/1059)) ([e8c85ac](https://github.com/ArcReel/ArcReel/commit/e8c85acbb882de6fd123ae9d4dc280a7b543e377))
* **assistant:** 重设计对话时间线信息密度——skill 芯片、子任务折叠卡片与思考单行条 ([#1060](https://github.com/ArcReel/ArcReel/issues/1060)) ([b1c946f](https://github.com/ArcReel/ArcReel/commit/b1c946fd447add91b51a4351786a37e57511ad95))
* **frontend:** 分集拆分后点击分集即可审阅源文切片，并一键唤起智能体起草剧本 ([#1090](https://github.com/ArcReel/ArcReel/issues/1090)) ([35faaef](https://github.com/ArcReel/ArcReel/commit/35faaef072e910a2e53c21c7e035af06c3f1bc9b))
* **kling:** 内置可灵供应商支持 API Key 单密钥鉴权、域名迁移与 base_url 手动配置 ([#1082](https://github.com/ArcReel/ArcReel/issues/1082)) ([c242cd0](https://github.com/ArcReel/ArcReel/commit/c242cd06f03a094cb22eac07e111dd4f0b9b1d4c))


### 🐛 Bug 修复

* **agent:** 同步对话不再把截断回复当完整文本静默返回 ([#1069](https://github.com/ArcReel/ArcReel/issues/1069)) ([5f97f53](https://github.com/ArcReel/ArcReel/commit/5f97f53cdd66a1139f59237554ebe9182cddd604))
* **assistant:** 新会话首条消息写入失败不再静默丢失，发送方即时收到错误 ([#1068](https://github.com/ArcReel/ArcReel/issues/1068)) ([e218235](https://github.com/ArcReel/ArcReel/commit/e21823594b18c98889ba6eb7795557003074027d))
* **assistant:** 清理事件日志管道 4 条遗留缺陷——幂等持久化、跨 turn 投影、异常匹配、重复实现 ([#1073](https://github.com/ArcReel/ArcReel/issues/1073)) ([b7cf2fe](https://github.com/ArcReel/ArcReel/commit/b7cf2fea82d5758896408792b6e8359603afe60a))
* **custom-provider:** append seedance API root for mounted base URLs ([#1087](https://github.com/ArcReel/ArcReel/issues/1087)) ([2f3aa18](https://github.com/ArcReel/ArcReel/commit/2f3aa187b2088ef12f7c6d2d1ba8b277cc0aba87))
* **server:** 项目删除后事件流终止轮询，消除 ERROR 刷屏 ([#1080](https://github.com/ArcReel/ArcReel/issues/1080)) ([dc4d443](https://github.com/ArcReel/ArcReel/commit/dc4d4434f1bc4b837d7160486110cc8ab8109cb9))
* **skills:** pr-ai-review-loop 识别 withdrawn 标记并停用未接入的 Codex 触发 ([#1079](https://github.com/ArcReel/ArcReel/issues/1079)) ([e0f4564](https://github.com/ArcReel/ArcReel/commit/e0f456437a74a76c42f8e9122ed701ad31036cb4))
* **text-gen:** 分集规划超长输出改为清晰报错，patch_project 接受数字型 settings ([#1081](https://github.com/ArcReel/ArcReel/issues/1081)) ([abe0ba8](https://github.com/ArcReel/ArcReel/commit/abe0ba8e41a63e0d34c0b3d316b03043bb7ec5d2))


### ⚡ 性能优化

* **assistant:** 时间线投影增量化，长会话直播不再随历史线性变慢 ([#1070](https://github.com/ArcReel/ArcReel/issues/1070)) ([9486816](https://github.com/ArcReel/ArcReel/commit/948681692f62f24ce228836a59e24cdd7f343c36))
* **assistant:** 移除对话历史重算与去重启发式，单条消息开销不再随会话增长 ([#1062](https://github.com/ArcReel/ArcReel/issues/1062)) ([0551f5e](https://github.com/ArcReel/ArcReel/commit/0551f5ec0cfd9f124d99b19f8cf215739eae931d))


### 📚 文档

* **adr:** 智能体对话时间线以会话事件日志为唯一读源的设计决策 ([#1052](https://github.com/ArcReel/ArcReel/issues/1052)) ([6394234](https://github.com/ArcReel/ArcReel/commit/6394234bea3b9d158a32d34ef6775d92e4cfdb15))
* **license:** 补充 NOTICE 附加条款、README 许可证说明与关于页署名 ([#1039](https://github.com/ArcReel/ArcReel/issues/1039)) ([5fab091](https://github.com/ArcReel/ArcReel/commit/5fab0916c9abcb7c31ad7e41ad909cbb1257e0af))
* **triage:** 登记 parked 标签——已评估但刻意搁置的 issue 不进 triage 状态机 ([7fc5620](https://github.com/ArcReel/ArcReel/commit/7fc5620664c5595d2a845d80d50ba717d229feee))

## [0.20.1](https://github.com/ArcReel/ArcReel/compare/v0.20.0...v0.20.1) (2026-07-03)


### 🐛 Bug 修复

* **archive:** 修复广告参考视频项目归档导入不再自愈，损坏骨架条目不再崩溃导入 ([#1033](https://github.com/ArcReel/ArcReel/issues/1033)) ([3b8adc2](https://github.com/ArcReel/ArcReel/commit/3b8adc2fdc3e91f3d9d78989370b172a8e05c249))
* **config:** 供应商 base_url 收敛为 DB 配置唯一来源，移除环境变量兜底与隐式路由覆盖 ([#1017](https://github.com/ArcReel/ArcReel/issues/1017)) ([67d8924](https://github.com/ArcReel/ArcReel/commit/67d89244480ab35ca79834dd17dc21b289c0e6ac))
* **events:** ad 与参考生视频项目恢复分镜级实时事件推送 ([#1012](https://github.com/ArcReel/ArcReel/issues/1012)) ([9e4298a](https://github.com/ArcReel/ArcReel/commit/9e4298a9961bfc06e7205d3c37e2b25a042ccfa9))
* **events:** 参考生视频通知点击定位到对应视频单元，各骨架通知标签一致 ([#1032](https://github.com/ArcReel/ArcReel/issues/1032)) ([01cc2bb](https://github.com/ArcReel/ArcReel/commit/01cc2bbb2a6e036b5a5d97357e9b43fba6d83a81))
* **events:** 广告参考生视频成片就绪补发视频单元通知 ([#1034](https://github.com/ArcReel/ArcReel/issues/1034)) ([9c20872](https://github.com/ArcReel/ArcReel/commit/9c208728f661ecf5eefb10eb450ccfe2e9577737))
* **frontend:** 修复 pnpm-lock.yaml 重复 key 导致的前端依赖安装失败 ([#1030](https://github.com/ArcReel/ArcReel/issues/1030)) ([0a32e84](https://github.com/ArcReel/ArcReel/commit/0a32e847283e6b0d9f57bc99e42072951d467e27))
* **project-events:** 页面刷新或多标签切换时项目实时更新不再漏推 ([#1027](https://github.com/ArcReel/ArcReel/issues/1027)) ([90224a0](https://github.com/ArcReel/ArcReel/commit/90224a0a7b30b0070aa13660e82d8797b3731745))
* **script:** step1 文件名与剧本路径收敛到单一来源，杜绝审核 gate 被文件名漂移静默绕过 ([#995](https://github.com/ArcReel/ArcReel/issues/995)) ([68a6432](https://github.com/ArcReel/ArcReel/commit/68a6432d0af42749fc99827d8293fbbed7746031))
* **text:** 修复 AI 返回格式异常导致的概述生成失败，重试不再重复计费 ([#1029](https://github.com/ArcReel/ArcReel/issues/1029)) ([291daa9](https://github.com/ArcReel/ArcReel/commit/291daa988f5c7e292e046437d98d5f4bd3fffe9f))
* **timeline:** 修复审核面板发声列表编辑串位，加载失败区分错误态并支持重试 ([#996](https://github.com/ArcReel/ArcReel/issues/996)) ([227f83a](https://github.com/ArcReel/ArcReel/commit/227f83a0d1d327cba2c47c175cfa7c8d03bb6c9b))


### ♻️ 重构

* **agent:** SDK options 装配析出为持依赖装配器 ([#1022](https://github.com/ArcReel/ArcReel/issues/1022)) ([f433534](https://github.com/ArcReel/ArcReel/commit/f43353447c00a864b55177d5a124a8b7021283e0))
* **agent:** 会话消息流改产语义化事件，哨兵收编进 seam ([#1020](https://github.com/ArcReel/ArcReel/issues/1020)) ([15c24cb](https://github.com/ArcReel/ArcReel/commit/15c24cb1d98bb78bbc6622e2aa22ee8e709966b5))
* **agent:** 析出 agent 访问规则为零 I/O 单类，内核沙箱编译与 hook 裁决共用同一份规则 ([#1019](https://github.com/ArcReel/ArcReel/issues/1019)) ([369daa2](https://github.com/ArcReel/ArcReel/commit/369daa2474e8665c056c612457317bb3ade590ae))
* **agent:** 析出 SessionManager 的 token/cost 抽取与消息序列化为纯函数模块 ([#1018](https://github.com/ArcReel/ArcReel/issues/1018)) ([36a3d17](https://github.com/ArcReel/ArcReel/commit/36a3d17d2708814f19f2a0d579ebfc7abb4f5117))
* **script:** 剧本骨架分派深收口与消费方穷尽性断言 ([#1011](https://github.com/ArcReel/ArcReel/issues/1011)) ([3e56cd1](https://github.com/ArcReel/ArcReel/commit/3e56cd16f3635061a505488be1eda58718808feb))
* **script:** 剧本骨架知识收归单一真相源，旧字段名分派一次迁清 ([#1010](https://github.com/ArcReel/ArcReel/issues/1010)) ([3864c9c](https://github.com/ArcReel/ArcReel/commit/3864c9cfc683c0a203649b9c782530ec8179569e))
* **sse:** 会话流与项目事件流的订阅广播收敛为参数化 SseChannel 组件 ([#1023](https://github.com/ArcReel/ArcReel/issues/1023)) ([8fad678](https://github.com/ArcReel/ArcReel/commit/8fad67888f9bfdca6314e58f5072b4a03eab7a08))


### 📚 文档

* **adr:** 文本输出 token 上限收敛为非约束安全阀，结构化截断升为可操作硬错误 ([#1028](https://github.com/ArcReel/ArcReel/issues/1028)) ([8c70a9f](https://github.com/ArcReel/ArcReel/commit/8c70a9fb8daddd1ff84e8b2cd939f64798522086))
* **context:** 记录 ad 模式不接入剧本审核 gate 的范围决策 ([#992](https://github.com/ArcReel/ArcReel/issues/992)) ([aee22cf](https://github.com/ArcReel/ArcReel/commit/aee22cf3fa3ae8e0debab96ec676c3ba4defa815))
* **script:** 剧本骨架收口设计 ADR 与「骨架」领域词条 ([#1001](https://github.com/ArcReel/ArcReel/issues/1001)) ([034ffe3](https://github.com/ArcReel/ArcReel/commit/034ffe3e6c9b8ad638ee7043dd416cf4ea0d54ae))

## [0.20.0](https://github.com/ArcReel/ArcReel/compare/v0.19.1...v0.20.0) (2026-07-01)

### 🌟 版本亮点

* **脚本先确认、再生成画面：** 支持网页内容确认和批量编辑多个分镜，剧情演绎中的角色台词与画外音按原文保留。
* **剧情演绎的声音与导出更完整：** 分镜时长会兼顾发声条目长度，超时主动提示，剪映导出自动包含对白和旁白字幕轨。
* **新增 Agnes 与 Seedance 2.0 Mini：** Agnes 文本、图片和视频能力完整接入，Seedance 2.0 Mini 成为火山方舟默认视频模型。
* **供应商并发可以独立控制：** 图片、视频和音频分别支持自定义并发上限，并提供安全的供应商默认值。


### ✨ 新功能

* **agent:** 剧本编辑支持一次批量修改多个分镜的多个字段 ([#989](https://github.com/ArcReel/ArcReel/issues/989)) ([870fb7a](https://github.com/ArcReel/ArcReel/commit/870fb7aa6083fe37b27bc1b959dacb8456dac4c9))
* **agnes:** 接入 Agnes 文本后端 agnes-2.0-flash（结构化输出） ([#966](https://github.com/ArcReel/ArcReel/issues/966)) ([ff3e3e8](https://github.com/ArcReel/ArcReel/commit/ff3e3e8f44921ee21fc2501c08e52ee3d458f20e)), closes [#942](https://github.com/ArcReel/ArcReel/issues/942)
* **agnes:** 视频出厂默认并发 1，避免主动触发上游 503 ([#973](https://github.com/ArcReel/ArcReel/issues/973)) ([0942eac](https://github.com/ArcReel/ArcReel/commit/0942eac248c970e7b98758a6951df8f3fa0eb800)), closes [#944](https://github.com/ArcReel/ArcReel/issues/944)
* **ark:** 接入 Seedance 2.0 Mini 并设为默认视频模型 ([#934](https://github.com/ArcReel/ArcReel/issues/934)) ([7d4ed1e](https://github.com/ArcReel/ArcReel/commit/7d4ed1e702284ee70184e9c71bdda1c3d751bc73))
* **jianying:** drama 成片导出对话/旁白字幕轨 ([#930](https://github.com/ArcReel/ArcReel/issues/930)) ([db353ce](https://github.com/ArcReel/ArcReel/commit/db353ce9fd68a8fa4a9c86a934bdc63d5b556e1d))
* **planner:** 首批分集规划支持透传用户分集偏好 ([#988](https://github.com/ArcReel/ArcReel/issues/988)) ([2e2750b](https://github.com/ArcReel/ArcReel/commit/2e2750baf48408804f893da1d381bf28e7667dc7))
* **providers:** 自定义供应商可单独配置图片/视频/音频并发上限 ([#965](https://github.com/ArcReel/ArcReel/issues/965)) ([54ea3ad](https://github.com/ArcReel/ArcReel/commit/54ea3ad5be3e6e73fd2251e201e562c54da6088f))
* **provider:** 接入 Agnes 内置供应商与图像生成 ([#963](https://github.com/ArcReel/ArcReel/issues/963)) ([048582b](https://github.com/ArcReel/ArcReel/commit/048582b84959728487caec6160c1515d349e044f)), closes [#941](https://github.com/ArcReel/ArcReel/issues/941)
* **provider:** 接入 Agnes 视频生成并修复参考视频生成失败 ([#967](https://github.com/ArcReel/ArcReel/issues/967)) ([f87a8d6](https://github.com/ArcReel/ArcReel/commit/f87a8d667e9ae1a7fa1369eb08a8b90d408b43ca)), closes [#943](https://github.com/ArcReel/ArcReel/issues/943)
* **script:** drama 口播与原文逐字保真，新增场景级原文锚并放开 novel 画外音 ([#932](https://github.com/ArcReel/ArcReel/issues/932)) ([18dada2](https://github.com/ArcReel/ArcReel/commit/18dada2b941556a60e4e6fc2970b4bd649a58633))
* **script:** drama 口播统一为场景级有序发声序列 utterances ([#927](https://github.com/ArcReel/ArcReel/issues/927)) ([cd18e80](https://github.com/ArcReel/ArcReel/commit/cd18e80f237529e64dac8f75cb753faad8bf72f9))
* **script:** drama 生成分镜时长兼顾台词口播长度，减少台词说不完 ([#990](https://github.com/ArcReel/ArcReel/issues/990)) ([e75e9e5](https://github.com/ArcReel/ArcReel/commit/e75e9e5af3dd3d3eb9bbf89444f09339bb1588cd))
* **script:** drama 说话量超场景时长上界时提示可能说不完 ([#931](https://github.com/ArcReel/ArcReel/issues/931)) ([2c85d2d](https://github.com/ArcReel/ArcReel/commit/2c85d2dd7c784bbb8e8601df05510338a3e81c8c))
* **script:** 剧本内容新增 web 审阅确认，确认后再生成画面 ([#945](https://github.com/ArcReel/ArcReel/issues/945)) ([40d631f](https://github.com/ArcReel/ArcReel/commit/40d631f5cdada0fc33e69f79b5663cc29fb81e88))
* 供应商可声明出厂默认并发，未配置时按供应商回退 ([#961](https://github.com/ArcReel/ArcReel/issues/961)) ([f417172](https://github.com/ArcReel/ArcReel/commit/f4171722558f23d949fca2ac2e03bf2e2c27fbc4))


### 🐛 Bug 修复

* **custom-providers:** 获取模型合并默认互斥，避免编辑保存报错 ([#980](https://github.com/ArcReel/ArcReel/issues/980)) ([0cb7fbd](https://github.com/ArcReel/ArcReel/commit/0cb7fbdbd307deeed7cefb8f50ccb8f819b8515c))
* **providers:** 可灵 Kling 设置页补齐图片与视频并发上限配置 ([#960](https://github.com/ArcReel/ArcReel/issues/960)) ([be9c2c5](https://github.com/ArcReel/ArcReel/commit/be9c2c594e230bab19d3c54cb528cfba2f804e6d))
* **providers:** 并发上限禁止填 0，要求 ≥1 或留空回退默认 ([#977](https://github.com/ArcReel/ArcReel/issues/977)) ([222ca35](https://github.com/ArcReel/ArcReel/commit/222ca35e29d39b7c9cef593bc82e665be9c7a413))
* **provider:** 可灵 Kling 在供应商设置显示品牌图标 ([#978](https://github.com/ArcReel/ArcReel/issues/978)) ([fab13c8](https://github.com/ArcReel/ArcReel/commit/fab13c8a882940c35334c886c3dc4240dcb1dc74))
* **script:** 分集规划容忍原文与回显的标点全/半角及空白宽度差异，避免规划失败 ([cf56e12](https://github.com/ArcReel/ArcReel/commit/cf56e12552c64143277d5eb56b3fe648c9d04d59))
* **script:** 说书剧本 step2 不再重写小说原文，消除口播扩写漂移 ([#928](https://github.com/ArcReel/ArcReel/issues/928)) ([a436b84](https://github.com/ArcReel/ArcReel/commit/a436b84336db5839edfdb967a95e0df819453822))
* **settings:** 修复火山方舟 Agent Plan 供应商图标显示 ([#935](https://github.com/ArcReel/ArcReel/issues/935)) ([7fefeb0](https://github.com/ArcReel/ArcReel/commit/7fefeb0a688a85ce9844ebca4397859b99164795))
* **storyboard:** 对话台词改用自适应多行输入，长台词不再被截断 ([c1f0faa](https://github.com/ArcReel/ArcReel/commit/c1f0faaac8fe1023b9e958e6b86c62fba4591873))
* **text:** 火山方舟结构化生成对违例 JSON 自动降级到带校验路径 ([5bfa147](https://github.com/ArcReel/ArcReel/commit/5bfa1474eda553c86febd82d9318b34247ae5216))
* **timeline:** 剧集分镜详情可编辑角色对白 ([70f4c6c](https://github.com/ArcReel/ArcReel/commit/70f4c6c1e80ba53a341b6c732c9959906212b4a8))


### 📚 文档

* drama 口播 utterances 与剧本流水线两段式的领域术语与 ADR ([#921](https://github.com/ArcReel/ArcReel/issues/921)) ([f4c6db5](https://github.com/ArcReel/ArcReel/commit/f4c6db56fd6d57399f39f36a2ef401eb0b4d7a5a))
* **triage:** 记录产品强制限制创作维度为 out-of-scope ([#979](https://github.com/ArcReel/ArcReel/issues/979)) ([8da7a18](https://github.com/ArcReel/ArcReel/commit/8da7a18b5ef0e4c00659b60e2ea0ce95479ae89a))

## [0.19.1](https://github.com/ArcReel/ArcReel/compare/v0.19.0...v0.19.1) (2026-06-24)


### 🐛 Bug 修复

* **agent:** 助手会话内更改风格等项目设置后即时生效 ([#892](https://github.com/ArcReel/ArcReel/issues/892)) ([5e01e41](https://github.com/ArcReel/ArcReel/commit/5e01e414e92b1c33c637af9842ef9c35a5e36334))
* **assistant:** 助手会话冷恢复时跟随用户实际语言，不再回落中文 ([#903](https://github.com/ArcReel/ArcReel/issues/903)) ([e7834fa](https://github.com/ArcReel/ArcReel/commit/e7834fab1904afdd80b3f5ac168bdf71a37b81bc))
* **script:** 代理未强制 schema 时回退带校验路径，修复广告/短片剧本生成失败 ([#902](https://github.com/ArcReel/ArcReel/issues/902)) ([8506403](https://github.com/ArcReel/ArcReel/commit/85064035b7fe297a5dd81bca6d2ab691676af8e8))
* **security:** 关闭 OPENAI_API_KEY 经沙箱子进程泄漏的窗口 ([#905](https://github.com/ArcReel/ArcReel/issues/905)) ([e2b1fe7](https://github.com/ArcReel/ArcReel/commit/e2b1fe7dfbc92dcf0c7d5dede77d6e50b40996a4))
* **security:** 资产与助手路由兜底 500 不再回传内部异常文本 ([#901](https://github.com/ArcReel/ArcReel/issues/901)) ([05dde6a](https://github.com/ArcReel/ArcReel/commit/05dde6a08982341bc19eaedf6d781ebeed288b1e))


### 📚 文档

* 补齐新供应商与旁白配音/广告短片/剧本源，修正过时文档项 ([#890](https://github.com/ArcReel/ArcReel/issues/890)) ([7bceded](https://github.com/ArcReel/ArcReel/commit/7bcededf51eb340b4e22670eb8c094c9ac501433))

## [0.19.0](https://github.com/ArcReel/ArcReel/compare/v0.18.0...v0.19.0) (2026-06-21)

### 🌟 版本亮点

* **剧本源可以直接进入剧情演绎制作：** 尊重作者已有分集，保留角色台词与画外音，并从人物表提取真正需要的角色资产。
* **可灵图片与视频能力完整接入：** 支持 v3、v3-omni、v2.6、video-o1 等模型，以及双凭证直连和自定义供应商接入。
* **旁白配音与项目设置更完整：** 多宫格分镜补齐旁白配音入口，失效的偏好时长可以一键恢复。
* **生成安全性进一步提高：** 修复内部错误信息泄露并升级存在漏洞的依赖。


### ✨ 新功能

* **drama:** 剧本源分集规划尊重作者自带分集，无分集按剧情弧语义切分 ([60aa928](https://github.com/ArcReel/ArcReel/commit/60aa9284db20dfb25f48ae5ff60c118750bdd71f))
* **drama:** 剧集模式支持成品剧本源，单集台词与画外音逐字保留 ([6262acd](https://github.com/ArcReel/ArcReel/commit/6262acdd100baba3ac3c8fee3ca49d3e49b8d34f))
* **kling:** 可灵视频补齐 v3/v3-omni（4K+多图主体）、v2.6 人声、video-o1 参考生视频 ([5a1373a](https://github.com/ArcReel/ArcReel/commit/5a1373aa75ae048cd105c33987b7e447ec64868e)), closes [#835](https://github.com/ArcReel/ArcReel/issues/835)
* **kling:** 接入可灵 Kling JWT 直连视频与默认视频模型 2.5 Turbo ([ea88140](https://github.com/ArcReel/ArcReel/commit/ea88140b7f993f01d71dc8a1c8ca5f607962c6ef))
* **kling:** 新增可灵图像生成，支持 image-o1（默认）与 v3-omni 多分辨率 ([7a70771](https://github.com/ArcReel/ArcReel/commit/7a7077127291b432f393d0661df7386e45690d81)), closes [#834](https://github.com/ArcReel/ArcReel/issues/834)
* **kling:** 自定义供应商可直连可灵 Kling 原生图像与视频生成 ([03d497b](https://github.com/ArcReel/ArcReel/commit/03d497bf826a47af61f26579da449040035a3621)), closes [#836](https://github.com/ArcReel/ArcReel/issues/836)
* **providers:** 设置页支持配置可灵 Kling 账号（Access Key + Secret Key 双密钥） ([32fa35c](https://github.com/ArcReel/ArcReel/commit/32fa35c754ade538b4140699ce22b053ef703a32))
* **screenplay:** 剧本源按作者人物表提取角色，群演空镜不建资产 ([46fda06](https://github.com/ArcReel/ArcReel/commit/46fda06f9657db13b4f6d8997feba3ca844fb5bb))
* **screenplay:** 成品剧本带创作方案前言时直接填充项目概述 ([7b710c6](https://github.com/ArcReel/ArcReel/commit/7b710c672dc50fa7bf35968a5c274c5158cb267e))


### 🐛 Bug 修复

* **ad-mode:** 广告引导页未填产品描述时也能勾选生成标准产品图 ([#823](https://github.com/ArcReel/ArcReel/issues/823)) ([29b240e](https://github.com/ArcReel/ArcReel/commit/29b240e55e82e73d169ee99e833526557b48c542))
* **assistant:** 剧本生成耗时提示不再随重进项目重复弹出 ([#844](https://github.com/ArcReel/ArcReel/issues/844)) ([25d360c](https://github.com/ArcReel/ArcReel/commit/25d360cef00e642377c2490cc9dd0f53aecc0515))
* **frontend:** 默认时长选择器对失效存值显式提示并支持一键回退 ([6cb85c2](https://github.com/ArcReel/ArcReel/commit/6cb85c2d82c680fd17717559bf91cf3d8a7c4ee2))
* **narration:** 补齐宫格模式旁白配音入口与项目级配音设置 ([#846](https://github.com/ArcReel/ArcReel/issues/846)) ([3bf5982](https://github.com/ArcReel/ArcReel/commit/3bf5982f465d0bf555e7cc52f89eca017331591f))
* **providers:** 修正 MiniMax 供应商描述并新增 M3 文本模型为默认 ([a82c5fa](https://github.com/ArcReel/ArcReel/commit/a82c5fa5ccfc979ca8c95a744fc26cea24ac2f72))
* **security:** 修复内部错误信息泄露并升级有漏洞的依赖 ([#849](https://github.com/ArcReel/ArcReel/issues/849)) ([75378fe](https://github.com/ArcReel/ArcReel/commit/75378fefef6bb93ea72bb8a9008f77331f73c68f))


### ♻️ 重构

* **backend:** gemini/kling 媒体后端构造迁入声明式 ProviderSpec 表 ([d9f15ca](https://github.com/ArcReel/ArcReel/commit/d9f15ca9aa3e399ff4dee906353e38859b1357b4))
* **backend:** video 后端 provider_job_id 持久化收口共享 mixin，gemini-aistudio 视频支持自定义 endpoint ([c13f0f7](https://github.com/ArcReel/ArcReel/commit/c13f0f70827c0c6efe1e082f8144f49d2aa2764e))
* **backend:** 抽取共享 JSON 代码栅栏剥离工具，统一大小写不敏感口径 ([755938b](https://github.com/ArcReel/ArcReel/commit/755938b0791741a7c33f8a059a45bde5b23a14be))
* **backend:** 文本后端工厂收口统一构造缝，根除映射漂移 ([#867](https://github.com/ArcReel/ArcReel/issues/867)) ([405087a](https://github.com/ArcReel/ArcReel/commit/405087a75102692a1b10dc41bb69ca1dc5df1835))
* **backend:** 统一内置/自定义供应商的 backend 构造入口 ([a5f9863](https://github.com/ArcReel/ArcReel/commit/a5f98636ba672d566cb917e66396f18574859737))
* **backend:** 统一可灵图像/视频后端的鉴权与提交轮询装配，消除重复 ([63b17a5](https://github.com/ArcReel/ArcReel/commit/63b17a5be4246de5e750fe97324ba7bc6c0f9691))


### 📚 文档

* **adr:** 内置 backend 构造改用声明式缝 (ADR 0039) ([#861](https://github.com/ArcReel/ArcReel/issues/861)) ([a945fe8](https://github.com/ArcReel/ArcReel/commit/a945fe8d84bb67d9923b6b8fd20b6390eaeb06f7))
* **adr:** 记录两栖模型 registry 键与 API 模型名解耦（ADR 0038） ([#855](https://github.com/ArcReel/ArcReel/issues/855)) ([ef6111b](https://github.com/ArcReel/ArcReel/commit/ef6111bd86f898616e42480a1ba4d8fff99d91eb))
* 新增剧本源（source_kind=screenplay）领域术语与 ADR 0036 ([#830](https://github.com/ArcReel/ArcReel/issues/830)) ([f7b88b6](https://github.com/ArcReel/ArcReel/commit/f7b88b68a35b299ed65e41bc9b5e0dcf37bb57d4))
* 新增多 secret 内置 provider 凭证存储 ADR 并修正供应商术语 ([#837](https://github.com/ArcReel/ArcReel/issues/837)) ([4d4dcf1](https://github.com/ArcReel/ArcReel/commit/4d4dcf161db2d0ca8911cd433f24d8a859dc1bc3))

## [0.18.0](https://github.com/ArcReel/ArcReel/compare/v0.17.0...v0.18.0) (2026-06-15)

### 🌟 版本亮点

* **广告/短片拥有完整专用流程：** 可选择目标总时长、管理商品资产、生成镜头脚本，并按视频单元直接生成成片。
* **旁白配音从生成到导出全面打通：** 支持网页试听与批量补齐、Agent 按范围生成、自定义 OpenAI 兼容音频调用通道，以及剪映旁白音轨导出。
* **MiniMax 全模态接入：** 新增 MiniMax 文本、图片、单脸参考生视频和海螺 2.3 系列视频模型。
* **分集规划支持批量推进与重排：** 分集账本记录原文范围和进度，可根据用户意见整批调整后续集。
* **生成费用与任务保护更可靠：** 视频按供应商实际计费时长结算，提交超时不再重复创建任务或重复计费。


### ✨ 新功能

* **agent:** 广告/短片项目对话引导全流程收口，修复 Seedance 2.0 产品镜头视频生成失败 ([#791](https://github.com/ArcReel/ArcReel/issues/791)) ([b164131](https://github.com/ArcReel/ArcReel/commit/b16413126b161634efcaaf305772a71e819e3240))
* **assets:** 广告项目支持产品资产：多图原图上传、标准参考图生成与审核、建项即进初始化页 ([#780](https://github.com/ArcReel/ArcReel/issues/780)) ([3bd9d36](https://github.com/ArcReel/ArcReel/commit/3bd9d36e2f68ab1231747cd458c983975651197e))
* **assistant:** 智能体生成剧本时前端弹出耗时提示，避免误以为卡死 ([#794](https://github.com/ArcReel/ArcReel/issues/794)) ([166191e](https://github.com/ArcReel/ArcReel/commit/166191e139cfa00a4671b3a2557b37f3f140e95d))
* **audio:** Web 端旁白配音上线——设置页配置音色、分镜逐段试听、一键补齐全集 ([#775](https://github.com/ArcReel/ArcReel/issues/775)) ([76ec2ea](https://github.com/ArcReel/ArcReel/commit/76ec2ea57ceb17876d29aed8dd14509b20b1f136))
* **audio:** 导出剪映草稿自动附带逐段旁白音轨 ([#778](https://github.com/ArcReel/ArcReel/issues/778)) ([3508845](https://github.com/ArcReel/ArcReel/commit/3508845c31e20307aaa8aca01029ec82df5aefac))
* **audio:** 智能体一句话即可为单个项目定制旁白音色与语速 ([#782](https://github.com/ArcReel/ArcReel/issues/782)) ([7e10193](https://github.com/ArcReel/ArcReel/commit/7e1019378abb262be96fe210004a2135a3b3f801))
* **audio:** 智能体旁白配音——一句话生成全集、可指定范围、断点续传 ([#773](https://github.com/ArcReel/ArcReel/issues/773)) ([6ef2a32](https://github.com/ArcReel/ArcReel/commit/6ef2a328f4d8b2e435e06c7485e597fe2cfbc201))
* **audio:** 自定义供应商支持接入任意 OpenAI 兼容 TTS 做旁白配音 ([#776](https://github.com/ArcReel/ArcReel/issues/776)) ([d5cd00f](https://github.com/ArcReel/ArcReel/commit/d5cd00fd1b8df169d462c0c8bc75cc6866ec3cb9))
* **audio:** 说书旁白配音打通 DashScope 单段合成(基础设施) ([#713](https://github.com/ArcReel/ArcReel/issues/713)) ([52f1fb4](https://github.com/ArcReel/ArcReel/commit/52f1fb498cf19915359ce2d94a95a4941403d38b))
* **custom-provider:** 自定义供应商可选 MiniMax 图像/视频 endpoint，model id 自动推断 ([#810](https://github.com/ArcReel/ArcReel/issues/810)) ([529d5a9](https://github.com/ArcReel/ArcReel/commit/529d5a9c0e7d2068a21f5642e2671419e3eb4058))
* **export:** 广告/短片项目导出剪映草稿自带口播文案字幕轨，费用预估覆盖单镜头与整片 ([#788](https://github.com/ArcReel/ArcReel/issues/788)) ([ce9e8e3](https://github.com/ArcReel/ArcReel/commit/ce9e8e3e253678d623fa9c54a4660018937a2c5e))
* **generation:** 广告/短片项目支持参考生视频直出：镜头自动分组成片，产品参考全程锚定 ([#790](https://github.com/ArcReel/ArcReel/issues/790)) ([219db49](https://github.com/ArcReel/ArcReel/commit/219db49cd51eb5acb57924e24f4e8454117474cd))
* **generation:** 广告项目产品镜头自动注入产品参考，成片产品忠实于真品 ([#789](https://github.com/ArcReel/ArcReel/issues/789)) ([3448eaa](https://github.com/ArcReel/ArcReel/commit/3448eaac54b9b269139a160d9b127777fd084489))
* **projects:** 分集规划升级：一次规划一批剧情完整的集，一句话意见即可整批重排 ([#774](https://github.com/ArcReel/ArcReel/issues/774)) ([cf10b8d](https://github.com/ArcReel/ArcReel/commit/cf10b8db1003a0561af7a3b61fdc01106d59f013))
* **projects:** 分集账本：老项目升级后已拆的集自动获得原文范围与进度记录 ([#760](https://github.com/ArcReel/ArcReel/issues/760)) ([2e68666](https://github.com/ArcReel/ArcReel/commit/2e6866691194cbbb6731d278475c716c9f928b3c))
* **projects:** 新增「广告/短片」项目类型：向导选择目标总时长，恒单集直达单视频制作 ([#777](https://github.com/ArcReel/ArcReel/issues/777)) ([9e87972](https://github.com/ArcReel/ArcReel/commit/9e87972ff7d9077946a15f57c0cfb53faa3936a1))
* **provider:** MiniMax image-01 图像生成，支持单脸参考立绘 ([#807](https://github.com/ArcReel/ArcReel/issues/807)) ([49c844f](https://github.com/ArcReel/ArcReel/commit/49c844fc9cbd89c5fb9a3c6d6f162fc9e9a8da19))
* **provider:** MiniMax S2V-01 单脸参考生视频 ([#809](https://github.com/ArcReel/ArcReel/issues/809)) ([09bab81](https://github.com/ArcReel/ArcReel/commit/09bab81f5dfd0f1fe532aad4ae8e3ded9ab79664))
* **provider:** 接入 MiniMax 海螺 Hailuo 2.3 / 2.3-Fast 视频生成 ([#808](https://github.com/ArcReel/ArcReel/issues/808)) ([28862f8](https://github.com/ArcReel/ArcReel/commit/28862f81fce86aacb3856dbf8de3cffed41861fa))
* **provider:** 新增 MiniMax 内置供应商，MiniMax-M2.7 文本开箱即用 ([#805](https://github.com/ArcReel/ArcReel/issues/805)) ([e75bb64](https://github.com/ArcReel/ArcReel/commit/e75bb64ebb5481f1a01a0bda10fd269105091254))
* **scripts:** 剧本按分集大纲改编：集尾落地钩子与下集预告，重排失效的集自动回退待预处理 ([#772](https://github.com/ArcReel/ArcReel/issues/772)) ([dc69d10](https://github.com/ArcReel/ArcReel/commit/dc69d10d9d70f47fa461576ec050d38caed5c3e6))
* **script:** 广告/短片项目一键生成带货镜头脚本：八段框架按时长配比，剧本页可编辑镜头口播/时长/顺序 ([#783](https://github.com/ArcReel/ArcReel/issues/783)) ([eb199c7](https://github.com/ArcReel/ArcReel/commit/eb199c766df4217a1b5a51e99800b13abe72f0bb))
* **tasks:** 任务失败原因按界面语言显示 ([#795](https://github.com/ArcReel/ArcReel/issues/795)) ([4ca73ba](https://github.com/ArcReel/ArcReel/commit/4ca73ba6a5cd6ac2cc096b8cc1d687bc91f0b5d3))
* **usage:** 视频费用按供应商回报的实际计费时长结算 ([#785](https://github.com/ArcReel/ArcReel/issues/785)) ([6421864](https://github.com/ArcReel/ArcReel/commit/6421864b3b39abd960b7eaa116a08037fecf0f54))


### 🐛 Bug 修复

* **agent:** 拆分链路指令消歧：按集模式选对中间文件、改后强制重生剧本 ([#757](https://github.com/ArcReel/ArcReel/issues/757)) ([ba71050](https://github.com/ArcReel/ArcReel/commit/ba710505827a4174390be75dbd242e1593880d05))
* **agent:** 收紧智能体沙箱在 Windows 回退下的 Bash 防护与跨平台路径围栏 ([#786](https://github.com/ArcReel/ArcReel/issues/786)) ([b3bf2b6](https://github.com/ArcReel/ArcReel/commit/b3bf2b630b58d5337214cf6145d7eb409a6c268a))
* **custom-provider:** 纯文本 MiniMax 模型经自定义供应商不再被误推到视频端点 ([#820](https://github.com/ArcReel/ArcReel/issues/820)) ([3799176](https://github.com/ArcReel/ArcReel/commit/3799176c5f67ea98695d0a83ef091afb680de98a))
* **dashscope:** 重试按 HTTP 状态码判定，避免 4xx 业务错误被误判重试到超时 ([#796](https://github.com/ArcReel/ArcReel/issues/796)) ([3855d15](https://github.com/ArcReel/ArcReel/commit/3855d15684557876da1312bd8c06fc2170ccc85e))
* **providers:** 并发上限配置填错保存时即时报错，单个坏值不再静默冻结全部供应商容量更新 ([#787](https://github.com/ArcReel/ArcReel/issues/787)) ([e03ff9a](https://github.com/ArcReel/ArcReel/commit/e03ff9aa8205c57f82efd276fae66638b171f413))
* **script:** Gemini 生成剧本时按视频模型时长枚举约束不再报错 ([#803](https://github.com/ArcReel/ArcReel/issues/803)) ([882ead9](https://github.com/ArcReel/ArcReel/commit/882ead9daa728c0923afe5769b8569dc696c1055))
* **settings:** 项目设置时长选项与供应商配置实时一致，不再读到旧值 ([#806](https://github.com/ArcReel/ArcReel/issues/806)) ([37491e6](https://github.com/ArcReel/ArcReel/commit/37491e61447f689c6c19af5fc1a49811078c1b72))
* **video:** 视频生成提交超时不再重复建任务与重复计费 ([#793](https://github.com/ArcReel/ArcReel/issues/793)) ([e4d6160](https://github.com/ArcReel/ArcReel/commit/e4d61607bccd1bddf7bda4d2a33e11f0d3e7d449))
* 资产名称不再允许包含 / 等路径字符，修复此类资产生成失败与 Web 端无法加载的问题 ([#761](https://github.com/ArcReel/ArcReel/issues/761)) ([a6b8a0e](https://github.com/ArcReel/ArcReel/commit/a6b8a0e95c59a599c2abca7cdfaa40ad9c0e08c5))


### 📚 文档

* **adr:** 记录 partial migration 中间态为异常状态的已知限制 ([#792](https://github.com/ArcReel/ArcReel/issues/792)) ([0bce192](https://github.com/ArcReel/ArcReel/commit/0bce192af3822b7f0d70d9c27d32b2ac20530891))
* **agents:** PRD 与细分 issue 列表可辨识约定；新增 teach skill ([#762](https://github.com/ArcReel/ArcReel/issues/762)) ([f0cac6c](https://github.com/ArcReel/ArcReel/commit/f0cac6cf659f3c373f79b56b09d23e07908f612c))

## [0.17.0](https://github.com/ArcReel/ArcReel/compare/v0.16.1...v0.17.0) (2026-06-11)

### 🌟 版本亮点

* **大尺寸参考图生成更稳定：** 系统会自动压缩参考上传副本，避免多张大图超过供应商请求限制，同时保留原始文件。
* **项目内容更易维护：** 集标题和项目概述支持用户与 Agent 编辑。
* **生成产物可以手动替换：** 分镜图和视频支持手动上传，覆盖分镜图生视频、多宫格分镜和参考生视频。


### ✨ 新功能

* **generation:** 参考图自动压缩，多张大参考图不再因超请求体上限导致生成失败 ([#745](https://github.com/ArcReel/ArcReel/issues/745)) ([ddc85c4](https://github.com/ArcReel/ArcReel/commit/ddc85c404da899ef5fcca0b16af54743fe9bfff0))
* **projects:** 分集标题与项目概述支持用户与智能体编辑 ([#744](https://github.com/ArcReel/ArcReel/issues/744)) ([983691b](https://github.com/ArcReel/ArcReel/commit/983691bd3f4ced1f3740f3cd0adc64c922b10ce5))
* 分镜图与镜头视频支持手动上传，覆盖图生视频/宫格/参考生视频三种模式 ([#750](https://github.com/ArcReel/ArcReel/issues/750)) ([351f8f2](https://github.com/ArcReel/ArcReel/commit/351f8f239fd170de277578caa332f1c9b9956d36))


### 🐛 Bug 修复

* OpenAI 官方端点文本生成改用 max_completion_tokens，修复 gpt-5/o 系列模型生成失败 ([#714](https://github.com/ArcReel/ArcReel/issues/714)) ([6c70cd9](https://github.com/ArcReel/ArcReel/commit/6c70cd994bd03a054ef0b93669c4388d8f85932e))


### 📚 文档

* 历史设计稿沉淀为 CONTEXT 术语表与 19 条架构决策记录（ADR 0012-0030） ([#748](https://github.com/ArcReel/ArcReel/issues/748)) ([46fb68f](https://github.com/ArcReel/ArcReel/commit/46fb68f2a306b79914839364c8ae8c0b313eab2a))
* 记录分集拆分重设计决策（ADR 0031/0032：分集账本与服务端分集规划） ([#756](https://github.com/ArcReel/ArcReel/issues/756)) ([fc5c318](https://github.com/ArcReel/ArcReel/commit/fc5c3187caf3d3f12b6d23c4734f26acca04be0c))

## [0.16.1](https://github.com/ArcReel/ArcReel/compare/v0.16.0...v0.16.1) (2026-06-08)


### 🐛 Bug 修复

* **project-manager:** 损坏剧本（数组含非对象元素）不再导致 500，按 script_editor 既有模式干净降级 ([#719](https://github.com/ArcReel/ArcReel/issues/719)) ([b11b3d4](https://github.com/ArcReel/ArcReel/commit/b11b3d470aa48f555e2e40f925fc3b351d224224))
* **script:** 剧本生成时将分镜时长约束到视频模型支持范围，避免不支持时长导致视频生成失败 ([#741](https://github.com/ArcReel/ArcReel/issues/741)) ([72d178f](https://github.com/ArcReel/ArcReel/commit/72d178f3e1eef3aa4d5667ad4b32243abe04b269))
* **video-backends:** V2 create 响应解析 generation_id ([#718](https://github.com/ArcReel/ArcReel/issues/718)) ([ebbeb35](https://github.com/ArcReel/ArcReel/commit/ebbeb359fc15395c1968ea4d7c6f87d2f501d60b)), closes [#716](https://github.com/ArcReel/ArcReel/issues/716)
* **video-backends:** 自定义供应商 BytePlus seedance-2 参考生视频不再因 service_tier 报 400 ([#723](https://github.com/ArcReel/ArcReel/issues/723)) ([ff067d6](https://github.com/ArcReel/ArcReel/commit/ff067d67af96c5077836c9b853a7550f797a66f3))


### ♻️ 重构

* **worker:** 重构生成并发管理,修改并发上限配置不再有中断正在运行任务的风险 ([#726](https://github.com/ArcReel/ArcReel/issues/726)) ([a02e687](https://github.com/ArcReel/ArcReel/commit/a02e6874bbd4181abd2547783f098a57c795eb31))


### 📚 文档

* **context:** 新增「参考图与压缩」术语条目 ([#742](https://github.com/ArcReel/ArcReel/issues/742)) ([a433c60](https://github.com/ArcReel/ArcReel/commit/a433c60c93c8f8d04aef962c99b18faacd979fd6))
* 更新飞书交流群二维码 ([#746](https://github.com/ArcReel/ArcReel/issues/746)) ([f7eb5ce](https://github.com/ArcReel/ArcReel/commit/f7eb5ce4369b030b8fe60a68770c3c36a967b6e1))

## [0.16.0](https://github.com/ArcReel/ArcReel/compare/v0.15.2...v0.16.0) (2026-06-03)

### 🌟 版本亮点

* **阿里百炼全模态接入：** DashScope 文本、图片和视频能力成为内置供应商选项，自定义供应商也覆盖更多视频调用端点。
* **分集长度可按项目和语言控制：** 新增每集目标字数，中、英、越源文件会按各自语言特点规划分集。
* **比例与模型约束全面生效：** 分镜图和视频统一遵循项目比例，并修复参考图数量、可选时长及调用端点重试等兼容问题。
* **生成任务恢复更安全：** 修复取消导致执行器退出、恢复任务重复计费及确定性错误反复重试的问题。


### ✨ 新功能

* **agent:** Agent 改项目 JSON 数据收归 MCP 工具，拒绝通过 Write/Edit/Bash 直接修改 ([#604](https://github.com/ArcReel/ArcReel/issues/604)) ([#608](https://github.com/ArcReel/ArcReel/issues/608)) ([0188e8a](https://github.com/ArcReel/ArcReel/commit/0188e8ad7bd62e43895c7ca3d8b9f56bb18c5e01))
* **custom-provider:** 扩充视频 endpoint 生态并重构 endpoint 自动推断 ([#683](https://github.com/ArcReel/ArcReel/issues/683)) ([35493a1](https://github.com/ArcReel/ArcReel/commit/35493a15666aa614a25ede39327a2a2a49f3faee))
* **provider:** 预设供应商接入阿里百炼 DashScope 全模态 ([#690](https://github.com/ArcReel/ArcReel/issues/690)) ([2c230d0](https://github.com/ArcReel/ArcReel/commit/2c230d0112354e623eb3a0caa6d09eced502cbbd))
* 项目配置新增「每集目标字数」字段；分集切分按源语言（中/英/越）度量 ([#668](https://github.com/ArcReel/ArcReel/issues/668)) ([d0fcf67](https://github.com/ArcReel/ArcReel/commit/d0fcf676fc4283a5a7a2ec1458d73e37a143964f))


### 🐛 Bug 修复

* **compose-video:** 守卫中段双侧 xfade 时间窗重叠 ([#680](https://github.com/ArcReel/ArcReel/issues/680)) ([d6446f0](https://github.com/ArcReel/ArcReel/commit/d6446f04912f6aa8c7f9a8febbb3d0f17b0eba2f)), closes [#667](https://github.com/ArcReel/ArcReel/issues/667)
* **frontend:** 未登录访问项目工作区 URL 重定向到正确的登录页 ([#675](https://github.com/ArcReel/ArcReel/issues/675)) ([567b197](https://github.com/ArcReel/ArcReel/commit/567b19797efa4a66926f20312d84702a6058e462))
* **frontend:** 源文件支持格式统一为共享常量，修正欢迎页格式范围展示 ([#672](https://github.com/ArcReel/ArcReel/issues/672)) ([81f306b](https://github.com/ArcReel/ArcReel/commit/81f306b5174c73e1bbb28382ea408b14a0351424))
* **frontend:** 自定义供应商 Base URL 占位符去掉 /v1 后缀,避免误导用户 ([#686](https://github.com/ArcReel/ArcReel/issues/686)) ([c40608c](https://github.com/ArcReel/ArcReel/commit/c40608c9fa3b8d3ced0979665d9455792132c38a))
* **generation:** 分镜图/视频统一遵循项目比例（比例优先、清晰度其次） ([#712](https://github.com/ArcReel/ArcReel/issues/712)) ([e9742c4](https://github.com/ArcReel/ArcReel/commit/e9742c4bf54ae8f0b8a22dd253f37b9863fe276a))
* **grid:** 分组超过 9 个分镜时宫格预览不显示 ([#662](https://github.com/ArcReel/ArcReel/issues/662)) ([eb0617b](https://github.com/ArcReel/ArcReel/commit/eb0617b73cfa651116884d3406da9682d6a01245))
* **reference-video:** 修正参考生视频的参考图数量上限，避免超出模型支持被供应商拒绝 ([#681](https://github.com/ArcReel/ArcReel/issues/681)) ([1c71c18](https://github.com/ArcReel/ArcReel/commit/1c71c18e9581544398645d080bf622b5c9ba4ca3))
* **settings:** 修复调用端点选择器无法滚动到底部,端点名称支持中文/越南语显示 ([#706](https://github.com/ArcReel/ArcReel/issues/706)) ([815b296](https://github.com/ArcReel/ArcReel/commit/815b29669d65c54b64d0747555ca37655beb583c))
* **settings:** 修复配置提醒没有即时显示的问题 ([#703](https://github.com/ArcReel/ArcReel/issues/703)) ([375e18f](https://github.com/ArcReel/ArcReel/commit/375e18f9051b388f1d37c5639f9cc499acbde476))
* **tasks:** worker 吸收 inflight 任务取消的 CancelledError，主循环不再退出 ([#679](https://github.com/ArcReel/ArcReel/issues/679)) ([f3a3b00](https://github.com/ArcReel/ArcReel/commit/f3a3b0085575eabbbba0642eec4c787948d644bd))
* **tasks:** 任务恢复防双扣费 + 调度器加固（[#647](https://github.com/ArcReel/ArcReel/issues/647) + 代码审查 15 项收敛） ([#663](https://github.com/ArcReel/ArcReel/issues/663)) ([ed9c359](https://github.com/ArcReel/ArcReel/commit/ed9c359ca417b3eca88a46062296c4f2a9515879))
* **video-backends:** 中转视频后端按 status_code 闸门重试,确定性 4xx 秒级失败 ([#688](https://github.com/ArcReel/ArcReel/issues/688)) ([a377d0d](https://github.com/ArcReel/ArcReel/commit/a377d0d26179f0e6314a858b30b5bd13858859f6))
* 编辑自定义供应商未改 apikey 时测试连接复用已存储凭证 ([#671](https://github.com/ArcReel/ArcReel/issues/671)) ([b592915](https://github.com/ArcReel/ArcReel/commit/b59291504248004a8016d8a484c7125598dfe83e))


### ⚡ 性能优化

* **reference-video:** 优化参考视频生成性能 ([#689](https://github.com/ArcReel/ArcReel/issues/689)) ([cbf7e8f](https://github.com/ArcReel/ArcReel/commit/cbf7e8fbf4af666bed24aba2661e4bfc9ad82f8d))


### ♻️ 重构

* **pricing:** 声明式定价重构——定价并进 ModelInfo、按 kind 派发 ([#682](https://github.com/ArcReel/ArcReel/issues/682)) ([b7efac2](https://github.com/ArcReel/ArcReel/commit/b7efac2a4be94c644ea904a3fa8d46762e7b1a43)), closes [#670](https://github.com/ArcReel/ArcReel/issues/670)


### 📚 文档

* **provider:** 视频 API 协议适配调研 + 凭证/定价 ADR + 术语表 ([#678](https://github.com/ArcReel/ArcReel/issues/678)) ([a5cbc7a](https://github.com/ArcReel/ArcReel/commit/a5cbc7aca1ca91bc43621a90d1b449c3a1af5e30))
* **tts:** 旁白配音设计记录与供应商调研(CONTEXT + ADR 0010) ([#705](https://github.com/ArcReel/ArcReel/issues/705)) ([0c40539](https://github.com/ArcReel/ArcReel/commit/0c40539c3637bfd90704bccc275108f8d0930239))

## [0.15.2](https://github.com/ArcReel/ArcReel/compare/v0.15.1...v0.15.2) (2026-05-26)


### 🐛 Bug 修复

* **assistant:** "/" 唤起 skills 列表识别 content_mode 变体文件 ([#625](https://github.com/ArcReel/ArcReel/issues/625)) ([4c541f0](https://github.com/ArcReel/ArcReel/commit/4c541f0ffa69cfa88edeb0e55f741ab07a6a5687))
* **project:** 中文标题不再塌成 slug 作为项目显示名 ([#641](https://github.com/ArcReel/ArcReel/issues/641)) ([5936c44](https://github.com/ArcReel/ArcReel/commit/5936c448b65fc64eb92c711c6c78162dab7a3888))
* **reference-video:** support wrapped asset mentions ([#596](https://github.com/ArcReel/ArcReel/issues/596)) ([48b2484](https://github.com/ArcReel/ArcReel/commit/48b24847ebda11d6f3d53eb65b910a8c4941aed5))
* **script:** 清理 schema 冗余字段,修复 novel 注入与 ShotList null 崩溃 ([#644](https://github.com/ArcReel/ArcReel/issues/644)) ([6662c75](https://github.com/ArcReel/ArcReel/commit/6662c75e59ebd5741fc1268e2c881db63e092509))
* **skill:** pr-ai-review-loop round_count 只在 HEAD 切换时计数 ([#627](https://github.com/ArcReel/ArcReel/issues/627)) ([2cf9173](https://github.com/ArcReel/ArcReel/commit/2cf9173ecbd95cd52ccb2f9f209c67d9bbc049c9))
* **tasks:** 任务队列死锁修复 ([#640](https://github.com/ArcReel/ArcReel/issues/640)) + 代码审查 8 处缺陷收敛 ([#646](https://github.com/ArcReel/ArcReel/issues/646)) ([387456a](https://github.com/ArcReel/ArcReel/commit/387456afbebb37503a0137067ea43a8e06ff667e))
* **video:** OpenAI 后端 resolution=None 时按 aspect_ratio 兜底 size ([#645](https://github.com/ArcReel/ArcReel/issues/645)) ([6926f59](https://github.com/ArcReel/ArcReel/commit/6926f59fc6d792530487095afc1b4e2d0c3d1b43))


### 📚 文档

* **adr:** 队列卡死与取消语义的设计决策（0006 + 0007） ([#628](https://github.com/ArcReel/ArcReel/issues/628)) ([f9455b1](https://github.com/ArcReel/ArcReel/commit/f9455b1227de3cc364cf7c52a44a821d69e04dc2))

## [0.15.1](https://github.com/ArcReel/ArcReel/compare/v0.15.0...v0.15.1) (2026-05-23)


### 🐛 Bug 修复

* **custom-providers:** classify vidu models by media type ([#597](https://github.com/ArcReel/ArcReel/issues/597)) ([4e4a5f0](https://github.com/ArcReel/ArcReel/commit/4e4a5f0e76e38295c202f719645545e0616b9a1d))
* **frontend:** 任务失败通知不再在切走再回项目时重弹 ([#619](https://github.com/ArcReel/ArcReel/issues/619)) ([4cfc3fa](https://github.com/ArcReel/ArcReel/commit/4cfc3fa3d6684f52df231a119c6702570303526c))
* **logging:** 日志目录搬出 projects 根 + 加固迁移与 agent 沙箱 ([#620](https://github.com/ArcReel/ArcReel/issues/620)) ([4b17958](https://github.com/ArcReel/ArcReel/commit/4b17958b6afb3b34002352a450629c69eab17d22))


### ♻️ 重构

* **project_manager:** 剧本保存校验单一守卫点（「不更坏」语义） ([#606](https://github.com/ArcReel/ArcReel/issues/606)) ([9a7486d](https://github.com/ArcReel/ArcReel/commit/9a7486d901b92c569abffa97fc3749dfb49ad1a7))
* **sse:** 把会话/项目事件流深化到 async 上下文管理器背后 ([#613](https://github.com/ArcReel/ArcReel/issues/613)) ([#617](https://github.com/ArcReel/ArcReel/issues/617)) ([46d8f22](https://github.com/ArcReel/ArcReel/commit/46d8f22dd55f0b927fa3d04f3619b4a44b62e8d8))
* 收敛 provider 解析为深模块 + legacy provider 名一次性迁移 ([#599](https://github.com/ArcReel/ArcReel/issues/599)) ([#600](https://github.com/ArcReel/ArcReel/issues/600)) ([dccf220](https://github.com/ArcReel/ArcReel/commit/dccf2207029f7cf77df412f15d4d3f2b134f523e))
* 收敛资源路径与剧本字段名形状常量到单一真相源 ([#611](https://github.com/ArcReel/ArcReel/issues/611)) ([#616](https://github.com/ArcReel/ArcReel/issues/616)) ([7a8be58](https://github.com/ArcReel/ArcReel/commit/7a8be58f4999c2351ca1bee61aeddc0239269443))


### 📚 文档

* **adr:** ADR-0002 不更坏语义 + ADR-0003 Agent JSON 工具 ([#605](https://github.com/ArcReel/ArcReel/issues/605)) ([65265d5](https://github.com/ArcReel/ArcReel/commit/65265d5d99e8f570377bcc0bdc928d9490f207d4))
* **adr:** ADR-0004 导入修复留在 archive + 统一入口术语替换 ([#610](https://github.com/ArcReel/ArcReel/issues/610)) ([f43fbf8](https://github.com/ArcReel/ArcReel/commit/f43fbf88eea9d1ef4367b5100f15c10a57033e43))
* **adr:** ADR-0005 SSE 流走 async 上下文管理器收清理 ([#614](https://github.com/ArcReel/ArcReel/issues/614)) ([148d539](https://github.com/ArcReel/ArcReel/commit/148d539c63a05b98f8cc236f6149a8b9c02d01b4))
* 新增 CONTEXT 术语表与 ADR-0001（provider 解析走查） ([b4c1286](https://github.com/ArcReel/ArcReel/commit/b4c12869389e68128ed2f65136ea728face726b4))
* 核实并清理过时设计文档 ([#595](https://github.com/ArcReel/ArcReel/issues/595)) ([7cae4cc](https://github.com/ArcReel/ArcReel/commit/7cae4ccd6fc963a891fa59497f035e4f65c34d54))

## [0.15.0](https://github.com/ArcReel/ArcReel/compare/v0.14.0...v0.15.0) (2026-05-20)

### 🌟 版本亮点

* **生成失败更容易发现和诊断：** 后台生成任务失败统一提供可点击通知，日志保留 7 天并支持下载。
* **火山方舟与生成质量升级：** 支持 Agent Plan、Coding Plan，优化图片和视频提示词，并开始追踪 Agent 使用费用。
* **脚本编辑与成片合成更可靠：** 修复跨集分镜覆盖、参考生视频并发冲突及多项 FFmpeg 合成问题。
* **生成费用覆盖更多场景：** 图片 token 正确计入，费用合计支持多币种。


### ✨ 新功能

* **ark:** 火山方舟支持 Agent Plan 和 Coding Plan 端点 ([#566](https://github.com/ArcReel/ArcReel/issues/566)) ([db4617f](https://github.com/ArcReel/ArcReel/commit/db4617fe5399c0e0f9def3cf0756e324c537e29c))
* **logs:** 日志持久化（7d） + 日志下载 ([#576](https://github.com/ArcReel/ArcReel/issues/576)) ([bc9424f](https://github.com/ArcReel/ArcReel/commit/bc9424f8984a8b8813b959a9747d641411d92f1f))
* **notification:** 后台任务失败统一可点击回跳通知 ([#399](https://github.com/ArcReel/ArcReel/issues/399)) ([#587](https://github.com/ArcReel/ArcReel/issues/587)) ([b8b9b1d](https://github.com/ArcReel/ArcReel/commit/b8b9b1d67a0976548334d0211e321b6e62fdb385))
* **script:** 提升剧本 image_prompt / video_prompt 输出质量 ([#581](https://github.com/ArcReel/ArcReel/issues/581)) ([74d1356](https://github.com/ArcReel/ArcReel/commit/74d1356c904021b2960d020ee804e7891335202a))
* **usage:** track assistant usage costs ([#593](https://github.com/ArcReel/ArcReel/issues/593)) ([8828121](https://github.com/ArcReel/ArcReel/commit/8828121a1f9fe21896f6e5b2d6cda5e668dabe4d))


### 🐛 Bug 修复

* agent_credential_repo delete 不存在 ID 时返回 404 ([#577](https://github.com/ArcReel/ArcReel/issues/577)) ([688da37](https://github.com/ArcReel/ArcReel/commit/688da37e1b39f2b14f31b40be8f221b4232a2352))
* **archive:** reference_video 导入对齐 narration 的引用资产自愈 ([#586](https://github.com/ArcReel/ArcReel/issues/586)) ([2d795bd](https://github.com/ArcReel/ArcReel/commit/2d795bd1a3723781283bdefcbd774ad66b2b3255))
* **archive:** 归档导入遍历 reference_video 的 video_units ([#333](https://github.com/ArcReel/ArcReel/issues/333)) ([#584](https://github.com/ArcReel/ArcReel/issues/584)) ([924f26e](https://github.com/ArcReel/ArcReel/commit/924f26e6cfb251606ae2285c576170f5baf08448))
* **ci:** lowercase GHCR image name + Codecov ([#567](https://github.com/ArcReel/ArcReel/issues/567)) ([82e8d3a](https://github.com/ArcReel/ArcReel/commit/82e8d3ad7e443bc5afbb1d09b398134fb62edc20))
* **compose-video:** 修复 ffmpeg 滤镜图与 fps fallback 多处问题 ([#578](https://github.com/ArcReel/ArcReel/issues/578)) ([c4294a7](https://github.com/ArcReel/ArcReel/commit/c4294a723ac00d0bb7ee071ba6dba041fbf50f9c))
* **concurrency:** 统一 ProjectManager 读-改-写锁语义（跨 script / project） ([#585](https://github.com/ArcReel/ArcReel/issues/585)) ([973adf6](https://github.com/ArcReel/ArcReel/commit/973adf6d63bcf0c6775f1745859ced62a7bf127a))
* issue [#589](https://github.com/ArcReel/ArcReel/issues/589) follow-up（reference_videos i18n + 两处既有行为修正） ([#590](https://github.com/ArcReel/ArcReel/issues/590)) ([be9c136](https://github.com/ArcReel/ArcReel/commit/be9c1362710b2e275b027058f591f29fae2eed9d))
* propagate image usage tokens ([#570](https://github.com/ArcReel/ArcReel/issues/570)) ([7e2eb8f](https://github.com/ArcReel/ArcReel/commit/7e2eb8f209bde44ad241c82f3a1e116227ddc301))
* **reference-videos:** 消除 episode↔script_file 绑定的跨锁竞态 ([#589](https://github.com/ArcReel/ArcReel/issues/589)) ([#591](https://github.com/ArcReel/ArcReel/issues/591)) ([825bb06](https://github.com/ArcReel/ArcReel/commit/825bb060868ddf18db33eaeb1607cee486451142))
* **script:** 注入 episode 到 prompt 并兜底重写 ID 前缀，避免跨集分镜覆盖 ([#574](https://github.com/ArcReel/ArcReel/issues/574)) ([#579](https://github.com/ArcReel/ArcReel/issues/579)) ([4929636](https://github.com/ArcReel/ArcReel/commit/49296360f2726d0cb47012c9dc3932853474d899))
* **timezone:** 容器/后端/前端时间统一为 TZ-aware ([#582](https://github.com/ArcReel/ArcReel/issues/582)) ([e3080a8](https://github.com/ArcReel/ArcReel/commit/e3080a8cee285fed0eae66dfbb59cdcb9bf25327))
* **usage:** support multi-currency cost totals ([#588](https://github.com/ArcReel/ArcReel/issues/588)) ([24cbd41](https://github.com/ArcReel/ArcReel/commit/24cbd41410abcbb780fb7076f55922cac16ed59f))
* 透传 Claude SDK stderr，让 Windows agent 启动失败可诊断 ([#573](https://github.com/ArcReel/ArcReel/issues/573)) ([8d24788](https://github.com/ArcReel/ArcReel/commit/8d24788e41ee66a9fd683589f903b31f441aac4a))


### ♻️ 重构

* **agent-runtime:** 拆分 _is_path_allowed 为 dispatch + 读/写 sub-check ([#583](https://github.com/ArcReel/ArcReel/issues/583)) ([18326bf](https://github.com/ArcReel/ArcReel/commit/18326bfbf17b2dc9bf547a3438c56aec115c5222))
* **project_manager:** update_project 返回迁移后 project，消除写后二次读 ([#589](https://github.com/ArcReel/ArcReel/issues/589)) ([#592](https://github.com/ArcReel/ArcReel/issues/592)) ([19771fa](https://github.com/ArcReel/ArcReel/commit/19771fac3234d45414807c01cc828e283aac746d))


### 📚 文档

* **changelog:** 0.14.0 加上沙箱升级须知 ([22f364c](https://github.com/ArcReel/ArcReel/commit/22f364cb0eb57bb540b0b1d92ab805d31972bd2f))
* 同步 README/getting-started/CLAUDE/AGENTS 反映 Vidu 与沙箱现状 ([#565](https://github.com/ArcReel/ArcReel/issues/565)) ([5a0067b](https://github.com/ArcReel/ArcReel/commit/5a0067b0bda180bcfc27a0fe6e2458dcd8abab20))

## [0.14.0](https://github.com/ArcReel/ArcReel/compare/v0.13.0...v0.14.0) (2026-05-18)

### 🌟 版本亮点

* **Agent 支持多套凭证：** 可配置多套 Agent 凭证并选择生效凭证，同时按项目创作类型物化对应的 Agent 运行 profile。
* **Agent Bash 默认运行在沙箱中：** 提高命令自由度的同时隔离宿主环境与供应商凭证；Docker 部署需按升级说明开放必要权限。
* **创作类型与生成模式正式分离：** 两个维度可以独立选择，项目级模型、比例和制作状态判定更加准确。
* **跨平台体验改善：** 修复 Windows 建项、系统 SOCKS 代理、Docker 构建及不同平台的 Agent 沙箱兼容问题。
* **首屏加载明显减小：** 国际化资源改为按需加载，首屏压缩体积减少约 56 KB。


### ⚠️ 升级须知（Breaking）

本版本默认启用 **Agent Bash 沙箱**（[#521](https://github.com/ArcReel/ArcReel/issues/521)），server 启动期会强制探测；缺依赖或宿主内核策略禁用 user namespace 时会以 `SANDBOX_UNAVAILABLE` / `SANDBOX_BWRAP_BROKEN` 启动失败，启动日志会直接打印对应修复命令。

**Docker 部署需要在 compose 放开沙箱所需的权限**：

```yaml
security_opt:
  - seccomp:unconfined
  - apparmor:unconfined
cap_add:
  - NET_ADMIN
```

Ubuntu 24.04+ 宿主还需在**宿主机**（不是容器内）关一次 AppArmor user namespace 限制：

```bash
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
echo "kernel.apparmor_restrict_unprivileged_userns=0" | sudo tee /etc/sysctl.d/60-arcreel-bwrap.conf
```

macOS 沿用系统 `sandbox-exec` 无需改动；Windows 原生自动降级到 Bash 命令白名单。


### ✨ 新功能

* **agent:** Agent 支持配置多供应商 + 预设默认供应商 ([#507](https://github.com/ArcReel/ArcReel/issues/507)) ([5e94cc2](https://github.com/ArcReel/ArcReel/commit/5e94cc2c121e9846765de1a10a1abd11a7f0ac73))
* **agent:** 启用 Agent Bash 沙箱隔离，安全加固并提高 bash 自由度 + provider secrets 下线 os.environ ([#521](https://github.com/ArcReel/ArcReel/issues/521)) ([3a9ed4f](https://github.com/ArcReel/ArcReel/commit/3a9ed4f47ff9983c52cfea204e8a1adc0ae9553a))
* **branding:** centralize product name via BRAND config + i18n placeholder ([#494](https://github.com/ArcReel/ArcReel/issues/494)) ([c93b0c9](https://github.com/ArcReel/ArcReel/commit/c93b0c9d33533096273c20c21bc8947949950a75))
* env-driven runtime configuration and graceful fallbacks ([#515](https://github.com/ArcReel/ArcReel/issues/515)) ([c042541](https://github.com/ArcReel/ArcReel/commit/c0425418c0df1a4d88c703994fea099c55d1f97b))
* **profile:** 按 content_mode 动态注入 agent 配置（narration/drama 变体） ([#546](https://github.com/ArcReel/ArcReel/issues/546)) ([1030a29](https://github.com/ArcReel/ArcReel/commit/1030a29b5ad0c6e1bffe0cf45d65552d5d2b28db))
* **thumbnail:** add extract_video_last_frame helper ([#539](https://github.com/ArcReel/ArcReel/issues/539)) ([06be4da](https://github.com/ArcReel/ArcReel/commit/06be4daba640c78d5d030efbbacc0c9ba5fde5de))


### 🐛 Bug 修复

* **agent-profile:** skill 脚本路径围栏 + 文档对齐 ([#548](https://github.com/ArcReel/ArcReel/issues/548)) ([b4f4dd2](https://github.com/ArcReel/ArcReel/commit/b4f4dd2aa6cd3b39a6c2ecf05316c0592da441e4))
* **agent:** bwrap sandbox 修复 + agent profile 同步机制（manifest+sha256） ([#535](https://github.com/ArcReel/ArcReel/issues/535)) ([3a17c12](https://github.com/ArcReel/ArcReel/commit/3a17c12fe772a39ff0f8f810d248e8e01dc51334))
* **agent:** normalize_drama_script 传入 project_name 让项目级文本后端生效 ([#529](https://github.com/ArcReel/ArcReel/issues/529)) ([f1aeddb](https://github.com/ArcReel/ArcReel/commit/f1aeddb37b9dfc12442ef8a68158501e7b4e6acb))
* **agent:** 配置 no-op WorktreeCreate hook 避免派发 subagent 报错 ([#533](https://github.com/ArcReel/ArcReel/issues/533)) ([0c9bff0](https://github.com/ArcReel/ArcReel/commit/0c9bff067a3b960e765645c2a05df0836aa0d50f))
* **ark:** 显式注入 Seedream size 参数，修复项目 aspect_ratio 失效 ([#514](https://github.com/ArcReel/ArcReel/issues/514)) ([a397a98](https://github.com/ArcReel/ArcReel/commit/a397a98d61a37c579bf595f030b00067ef28e3b6))
* **auth:** 前端根据 AUTH_ENABLED 状态判断是否跳过登录 ([#522](https://github.com/ArcReel/ArcReel/issues/522)) ([70c3394](https://github.com/ArcReel/ArcReel/commit/70c33942ad44de6a1d15bd1ff682e08eb0c6a34b))
* **compose-video:** zero-align concatenated episode output ([#537](https://github.com/ArcReel/ArcReel/issues/537)) ([efc79a3](https://github.com/ArcReel/ArcReel/commit/efc79a3233a85ae56777e3421387e85ade0b4de7))
* **copilot:** guard IME Enter in agent input ([#516](https://github.com/ArcReel/ArcReel/issues/516)) ([7c94a57](https://github.com/ArcReel/ArcReel/commit/7c94a57924e6d6109278f1f20cd2b0dd9f10f5ba))
* **deps:** 添加 socksio 以兼容系统 SOCKS 代理 ([#527](https://github.com/ArcReel/ArcReel/issues/527)) ([8183b40](https://github.com/ArcReel/ArcReel/commit/8183b40edef864a8dc3d13ac3cfbda6814830783))
* **docker:** skip corepack download prompt in non-TTY builds ([#513](https://github.com/ArcReel/ArcReel/issues/513)) ([06d234b](https://github.com/ArcReel/ArcReel/commit/06d234bae93bec9645e76039429c35be09e5bdd0))
* **env_init:** 沙箱内 .env 不可读时降级，不阻断 import lib ([#526](https://github.com/ArcReel/ArcReel/issues/526)) ([4f59796](https://github.com/ArcReel/ArcReel/commit/4f597969157dab6207a67ccfa55a2fe7bf561dca))
* **grid:** 修复宫格图重新生成后 UI 仍显示旧图 ([#524](https://github.com/ArcReel/ArcReel/issues/524)) ([7197fe1](https://github.com/ArcReel/ArcReel/commit/7197fe139838e2243302b3d94f50c48fc6f18ff8))
* **scenes:** drama PATCH 改用 script-scenes 路径，避开与项目场景资产 CRUD 撞车 ([#530](https://github.com/ArcReel/ArcReel/issues/530)) ([5e82fb2](https://github.com/ArcReel/ArcReel/commit/5e82fb2cf1c085fd7c7f7d8877ff85457a879cca))
* **skills:** clarify compose-video content mode ([#549](https://github.com/ArcReel/ArcReel/issues/549)) ([d141505](https://github.com/ArcReel/ArcReel/commit/d1415057b34fca72a46f05d1343d03b456902822))
* **status:** 按产物倒序判定阶段，overview 降级为软信号 ([#505](https://github.com/ArcReel/ArcReel/issues/505)) ([0bee4f7](https://github.com/ArcReel/ArcReel/commit/0bee4f7deb18f9dca6df4756bfb2975e121580e0))
* **storyboard:** 分镜详情面板恢复关联资产展示与编辑 ([#547](https://github.com/ArcReel/ArcReel/issues/547)) ([5f2d3e7](https://github.com/ArcReel/ArcReel/commit/5f2d3e747f33f7f85e2c9ae126a62d5f77198204))
* **ui:** 修复模型选择下拉被外部组件裁剪 ([#531](https://github.com/ArcReel/ArcReel/issues/531)) ([f95b4d3](https://github.com/ArcReel/ArcReel/commit/f95b4d3baac3437d696c4b0935d3ad9d5fc9ea8b))
* **windows:** 修复创建项目崩溃 + 清理 POSIX-only 假设 ([#560](https://github.com/ArcReel/ArcReel/issues/560)) ([e99d4d4](https://github.com/ArcReel/ArcReel/commit/e99d4d44d8b9a82ffb89ff33f632b87f80af49cb))


### ⚡ 性能优化

* **i18n:** 按需加载 i18n namespace，首屏 bundle -56KB gzip ([#489](https://github.com/ArcReel/ArcReel/issues/489)) ([#502](https://github.com/ArcReel/ArcReel/issues/502)) ([0fdbb5a](https://github.com/ArcReel/ArcReel/commit/0fdbb5a2040ef4fc87535532973df4d882efb789))


### ♻️ 重构

* **agent:** 技能脚本迁移到 SDK 进程内 MCP 工具，沙箱与路径收紧 ([#528](https://github.com/ArcReel/ArcReel/issues/528)) ([7629173](https://github.com/ArcReel/ArcReel/commit/7629173eeb1132d779f849432ab103c23340faa9))
* **content-mode:** 拆分 content_mode 与 generation_mode 两条独立维度 ([#542](https://github.com/ArcReel/ArcReel/issues/542)) ([#543](https://github.com/ArcReel/ArcReel/issues/543)) ([5059767](https://github.com/ArcReel/ArcReel/commit/505976714fe6cd5c72cd54e3a9176aff4e87c494))
* **env:** make vertex_keys + agent_profile paths env-configurable ([#523](https://github.com/ArcReel/ArcReel/issues/523)) ([046d0c0](https://github.com/ArcReel/ArcReel/commit/046d0c041031704cda3334f14790d4115894e381))
* **source_loader:** PDF 抽取由 PyMuPDF 迁移到 pdf_oxide ([#506](https://github.com/ArcReel/ArcReel/issues/506)) ([c0f77b7](https://github.com/ArcReel/ArcReel/commit/c0f77b7d989d2b88deecce14348f56bcb75c3c1d))
* **ui:** 抽 ModalShell + GlassModal/Popover 收拢 13 处弹窗 chrome ([#470](https://github.com/ArcReel/ArcReel/issues/470), [#487](https://github.com/ArcReel/ArcReel/issues/487)) ([#500](https://github.com/ArcReel/ArcReel/issues/500)) ([24f1816](https://github.com/ArcReel/ArcReel/commit/24f18169aa2cce5128bbed5cee159d09487238b1))


### 📚 文档

* **skills:** clarify MCP-only execution for migrated skills ([#540](https://github.com/ArcReel/ArcReel/issues/540)) ([fa97ca0](https://github.com/ArcReel/ArcReel/commit/fa97ca06a51b392b0f9fcb58263cbdba4faa34b6))

## [0.13.0](https://github.com/ArcReel/ArcReel/compare/v0.12.0...v0.13.0) (2026-05-10)

### 🌟 版本亮点

* **创作界面全面升级：** 项目大厅、建项向导、设置、全局资产库和工作台统一采用新的 Darkroom 设计。
* **新增越南语：** 界面正式支持中文、英文和越南文。
* **Vidu 成为内置供应商：** 可直接使用 Vidu 图片和视频生成能力，模型选择器也支持搜索。
* **Agent 与生成提示词升级：** 优化分集节奏、资产图、分镜图和视频提示词，并系统重设计视频可选时长。
* **工作台空间更灵活：** Agent 面板支持拖拽调宽，分镜状态、详情布局与视频全屏显示得到改善。


### ✨ 新功能

* **backends:** 调用 provider SDK 前打印生成参数日志 ([#461](https://github.com/ArcReel/ArcReel/issues/461)) ([ec86bb4](https://github.com/ArcReel/ArcReel/commit/ec86bb488132f3ae4280b29ace3f79aa1ac0d244))
* **i18n:** add Vietnamese (vi) language support ([#469](https://github.com/ArcReel/ArcReel/issues/469)) ([7337388](https://github.com/ArcReel/ArcReel/commit/7337388d512102ccda96bd39e196031a2ef863ac))
* **projects:** 项目大厅全新 ui 设计 ([#478](https://github.com/ArcReel/ArcReel/issues/478)) ([5942c68](https://github.com/ArcReel/ArcReel/commit/5942c6842f33321991721580d9e708d90b878130))
* **prompt:** agent / prompt 优化 — 拆分节奏 + 分镜视频提示词 + 资产提示词 ([#475](https://github.com/ArcReel/ArcReel/issues/475)) ([ee96c5e](https://github.com/ArcReel/ArcReel/commit/ee96c5ebe6fc644408016c75fc173007a2e276b3))
* SDK 0.1.73 eager session_store_flush + reconnect dedup 修复 ([#472](https://github.com/ArcReel/ArcReel/issues/472)) ([cd02afa](https://github.com/ArcReel/ArcReel/commit/cd02afa111840b2f3eefbc01020536003f410a3b))
* **sdk:** claude-agent-sdk 升级到 0.1.76 并适配部分新特性 ([#473](https://github.com/ArcReel/ArcReel/issues/473)) ([e8f529c](https://github.com/ArcReel/ArcReel/commit/e8f529cca0b5eb25ee46119bdbaf904949238fc7))
* **settings:** 全局设置页 / 项目设置页 / 新建项目向导 全新 Darkroom UI ([#483](https://github.com/ArcReel/ArcReel/issues/483)) ([ff19412](https://github.com/ArcReel/ArcReel/commit/ff1941218c491fe3d2f112ab709cb4cea29d57a9))
* **ui:** Agent 面板支持拖拽调宽 + 大厅 ui 优化 ([#492](https://github.com/ArcReel/ArcReel/issues/492)) ([f3a9ce9](https://github.com/ArcReel/ArcReel/commit/f3a9ce97a3ee47bfa6e34859e5d82464848e0973))
* **ui:** 资产库改版 + 前端 Darkroom UI 收尾 (v0.13.0 RC) ([#486](https://github.com/ArcReel/ArcReel/issues/486)) ([a84fdce](https://github.com/ArcReel/ArcReel/commit/a84fdcecd8795d0b418043257f34431640c3d136))
* **vidu:** 集成 Vidu 作为预置图片+视频供应商 ([#481](https://github.com/ArcReel/ArcReel/issues/481)) ([fc9deee](https://github.com/ArcReel/ArcReel/commit/fc9deee4b3bef3031cb707893ef735e72bcf004b))
* **workbench:** 项目工作台全新 UI ([#471](https://github.com/ArcReel/ArcReel/issues/471)) ([ff9ea3b](https://github.com/ArcReel/ArcReel/commit/ff9ea3b94a72bbc5f004be33ad63962e8f757c58))
* 模型选择器支持搜索 ([#458](https://github.com/ArcReel/ArcReel/issues/458)) ([713f8c4](https://github.com/ArcReel/ArcReel/commit/713f8c4fecc1f2f6705689ff6f69cd34c060176c))
* 视频可选时长 (supported_durations) 系统性重设计 ([#468](https://github.com/ArcReel/ArcReel/issues/468)) ([39c8feb](https://github.com/ArcReel/ArcReel/commit/39c8feb23aafc228c586b2399d922cdca7c27136))


### 🐛 Bug 修复

* **ci:** 用 packageManager 字段固定 pnpm 版本，修复 Docker 构建失败 ([#482](https://github.com/ArcReel/ArcReel/issues/482)) ([f7fbbae](https://github.com/ArcReel/ArcReel/commit/f7fbbae4e488ebfbcfdfe8f16634c63b82b530ec))
* **image-dual-select:** 渐进式渲染 + 按 capability 过滤选项 ([#459](https://github.com/ArcReel/ArcReel/issues/459)) ([911be8f](https://github.com/ArcReel/ArcReel/commit/911be8f2aea14a6c98c831a13f71c82aaca5e867))
* **openai-text:** 代理返回非 JSON 时降级到 Instructor ([#493](https://github.com/ArcReel/ArcReel/issues/493)) ([13a321c](https://github.com/ArcReel/ArcReel/commit/13a321c2646168f5902c06bc3448f2691e9addd5))
* **timeline:** 修正费用币种展示与视频全屏宽高比 ([#480](https://github.com/ArcReel/ArcReel/issues/480)) ([123a70f](https://github.com/ArcReel/ArcReel/commit/123a70f4f36a395a7163121a2bf8aed68de8088a))
* **timeline:** 分镜卡片状态独占首行 + ShotDetail 三栏修复溢出滚动 ([#491](https://github.com/ArcReel/ArcReel/issues/491)) ([e38905d](https://github.com/ArcReel/ArcReel/commit/e38905dba7c204a9d8f8248cfbecbfb1b89e3a24))
* **vidu:** 连接测试用数字 task id 避免 400 CODEC parse error ([#490](https://github.com/ArcReel/ArcReel/issues/490)) ([61486f4](https://github.com/ArcReel/ArcReel/commit/61486f48997ea9f9a5d6236eda8fc7815a5e5ccd))
* **workbench:** 修复新版工作台 SSE 项目事件后的自动定位 ([#477](https://github.com/ArcReel/ArcReel/issues/477)) ([ef83144](https://github.com/ArcReel/ArcReel/commit/ef83144f79b18c5260f692152f6161c461aa6480))

## [0.12.0](https://github.com/ArcReel/ArcReel/compare/v0.11.1...v0.12.0) (2026-05-02)

### 🌟 版本亮点

* **Agent 可以复用自定义供应商：** Agent 配置支持模型发现，并使用已有自定义供应商。
* **OpenAI 新模型与计费接入：** 新增 GPT-5.5、GPT Image 2，图片生成费用改按实际 token 计算。
* **会话历史更加可靠：** Agent 会话改存数据库，重启服务后仍可恢复。
* **图片模型选择按任务类型细分：** OpenAI 文生图和图生图可以分别配置模型。


### ✨ 新功能

* **agent-config:** 智能体配置支持模型发现与复用自定义供应商 ([#455](https://github.com/ArcReel/ArcReel/issues/455)) ([ce14ea5](https://github.com/ArcReel/ArcReel/commit/ce14ea51307fd1b6ca47107cb744cf14c936dac3))
* **cost:** OpenAI 图片改为 token-based 计费 ([#448](https://github.com/ArcReel/ArcReel/issues/448)) ([5939dcf](https://github.com/ArcReel/ArcReel/commit/5939dcf80f9b7e7e889eac30e2a26218e2efac55))
* **providers:** OpenAI 新增 GPT-5.5 与 GPT Image 2 ([#446](https://github.com/ArcReel/ArcReel/issues/446)) ([86211fe](https://github.com/ArcReel/ArcReel/commit/86211fe2d4399042324c4c51571baff77f27335a))
* **session-store:** 会话记录改为 DB 存储 ([#451](https://github.com/ArcReel/ArcReel/issues/451)) ([f9407f0](https://github.com/ArcReel/ArcReel/commit/f9407f07978245ec80c09023c51ff966aa5744a9))


### 🐛 Bug 修复

* **image-backends:** 处理 OpenAI/Ark 空 response.data 避免 IndexError ([#452](https://github.com/ArcReel/ArcReel/issues/452)) ([05702e2](https://github.com/ArcReel/ArcReel/commit/05702e288d920bb89d5199964a9f0e44038aff07))


### ♻️ 重构

* **custom-provider:** 收敛 endpoint 元数据为运行时 catalog API ([#450](https://github.com/ArcReel/ArcReel/issues/450)) ([2858e52](https://github.com/ArcReel/ArcReel/commit/2858e52d5be5c58e5aee3a397a73bedf892c41e9)), closes [#414](https://github.com/ArcReel/ArcReel/issues/414)
* **custom-provider:** 视频模型默认 endpoint 改为 openai-video ([#453](https://github.com/ArcReel/ArcReel/issues/453)) ([225c0b1](https://github.com/ArcReel/ArcReel/commit/225c0b170f457e795079833e8ccc3cdd6430896a))
* **images:** OpenAI 图像生成端点支持按文生图（T2I） / 图生图（I2I）分别配置 ([#454](https://github.com/ArcReel/ArcReel/issues/454)) ([66be8c6](https://github.com/ArcReel/ArcReel/commit/66be8c61c4f4b405b5a286809a00745cacfa06ba))


### 📚 文档

* 限定 uvicorn --reload-dir 避免扫描 node_modules ([d4aa6a2](https://github.com/ArcReel/ArcReel/commit/d4aa6a2554a185a074a55cc7e6971d14c9d8c964))

## [0.11.1](https://github.com/ArcReel/ArcReel/compare/v0.11.0...v0.11.1) (2026-04-28)


### 🐛 Bug 修复

* **generate:** 补充 prompt str 分支的空字符串校验 ([#443](https://github.com/ArcReel/ArcReel/issues/443)) ([5c9a40a](https://github.com/ArcReel/ArcReel/commit/5c9a40af5643dc88c46ab4fbe33064d8f22761cd))
* replace fcntl with portalocker for Windows compatibility ([#442](https://github.com/ArcReel/ArcReel/issues/442)) ([e5657b0](https://github.com/ArcReel/ArcReel/commit/e5657b0356846bb0b64b97f87e6b51e3d403ae52))
* **settings:** 自定义供应商编辑时 base_url 变更需重输 API Key 才能发现模型 ([#440](https://github.com/ArcReel/ArcReel/issues/440)) ([972298e](https://github.com/ArcReel/ArcReel/commit/972298e4ff896afc110bab1620d12e040bbfce3f)), closes [#439](https://github.com/ArcReel/ArcReel/issues/439)

## [0.11.0](https://github.com/ArcReel/ArcReel/compare/v0.10.0...v0.11.0) (2026-04-26)

### 🌟 版本亮点

* **自定义供应商可按模型选择调用端点：** 设置页提供重新设计的调用端点选择器，不同模型可以使用不同的图片或视频协议。
* **分镜引用可以直接编辑：** 分镜卡片支持修改角色、场景和道具引用，镜头类型与运镜名称也完整支持多语言。
* **版本信息触手可及：** 关于页面可查看当前版本并检查更新。
* **图片和视频兼容性提升：** 统一分辨率处理，并修复多宫格分镜生成视频、图片响应解析和异步视频任务状态判断问题。


### ✨ 新功能

* **custom-provider:** 自定义供应商支持按照模型设置 API 端点 ([#415](https://github.com/ArcReel/ArcReel/issues/415)) ([8c7fa75](https://github.com/ArcReel/ArcReel/commit/8c7fa756ef4b370b44b33503c234509f5ddbcc94))
* **settings:** 重设计自定义供应商端点选择器并打磨 UI ([#417](https://github.com/ArcReel/ArcReel/issues/417)) ([8244396](https://github.com/ArcReel/ArcReel/commit/82443964efe65e53e1d140572616ecdc4e648b1f))
* 分镜卡片支持编辑角色/场景/道具引用 ([#416](https://github.com/ArcReel/ArcReel/issues/416)) ([7a3e62c](https://github.com/ArcReel/ArcReel/commit/7a3e62c0b8def13b1164f6f7c3b01d92f875edac))
* 视频/图片 resolution 参数重构 (closes [#359](https://github.com/ArcReel/ArcReel/issues/359)) ([#402](https://github.com/ArcReel/ArcReel/issues/402)) ([9357973](https://github.com/ArcReel/ArcReel/commit/935797313fb13e0010b03c48f28f4986d24803f0))
* 设置-关于页面，支持查看当前版本和检查更新 ([#403](https://github.com/ArcReel/ArcReel/issues/403)) ([c6809fb](https://github.com/ArcReel/ArcReel/commit/c6809fb29da4b2c520bf77c9222c7f6773d583a9))


### 🐛 Bug 修复

* **frontend:** 分镜枚举接入 i18n（镜头类型 / 运镜） ([#396](https://github.com/ArcReel/ArcReel/issues/396)) ([9c244db](https://github.com/ArcReel/ArcReel/commit/9c244dbb4f3268754c17b12f16b5b89335eda02f)), closes [#352](https://github.com/ArcReel/ArcReel/issues/352)
* **frontend:** 项目设置页 header 与内容左对齐 ([#411](https://github.com/ArcReel/ArcReel/issues/411)) ([88b717b](https://github.com/ArcReel/ArcReel/commit/88b717b7b0efca456e4467a7c71949d5603259e6))
* **grid-mode:** 修复宫格生视频报错并清理首尾帧命名遗留 ([#412](https://github.com/ArcReel/ArcReel/issues/412)) ([e0ea46c](https://github.com/ArcReel/ArcReel/commit/e0ea46c768aef844180e3526833d709df8f6e014))
* **image-backends:** OpenAI/Ark 图片响应按 b64_json/url 降级解析 ([#404](https://github.com/ArcReel/ArcReel/issues/404)) ([2523736](https://github.com/ArcReel/ArcReel/commit/252373695511d7ff982f0c19307031fe4f89df00))
* **video:** 修复自定义供应商生成视频立即报 400 "Task is not completed yet" 的问题 ([#410](https://github.com/ArcReel/ArcReel/issues/410)) ([fe10c81](https://github.com/ArcReel/ArcReel/commit/fe10c814660dc7912bff7f337a8326ddb601e896))


### ♻️ 重构

* **notifications:** toast 与持久通知解耦 ([#351](https://github.com/ArcReel/ArcReel/issues/351)) ([#398](https://github.com/ArcReel/ArcReel/issues/398)) ([cdcb1d3](https://github.com/ArcReel/ArcReel/commit/cdcb1d315e1c5c9617a70008726a29a7edb3b325))

## [0.10.0](https://github.com/ArcReel/ArcReel/compare/v0.9.0...v0.10.0) (2026-04-22)


### 🌟 重点功能

* **参考生视频模式** — 全新工作流，支持以参考素材直接生成视频。本版本完成了从数据模型、后端 API/executor、前端模式选择器与 Canvas 编辑器、Agent 工作流、@ mention 交互到 UX 优化的完整链路，并覆盖四家供应商 SDK 验证与 E2E 测试 ([#328](https://github.com/ArcReel/ArcReel/issues/328), [#330](https://github.com/ArcReel/ArcReel/issues/330), [#332](https://github.com/ArcReel/ArcReel/issues/332), [#337](https://github.com/ArcReel/ArcReel/issues/337), [#338](https://github.com/ArcReel/ArcReel/issues/338), [#342](https://github.com/ArcReel/ArcReel/issues/342), [#349](https://github.com/ArcReel/ArcReel/issues/349), [#374](https://github.com/ArcReel/ArcReel/issues/374), [#393](https://github.com/ArcReel/ArcReel/issues/393))
* **全局资产库 + 线索重构** — 线索拆分为场景（scenes）与道具（props），新增跨项目的全局资产库 ([#307](https://github.com/ArcReel/ArcReel/issues/307))
* **源文件格式扩展** — 支持 `.txt` / `.md` / `.docx` / `.epub` / `.pdf` 统一规范化导入 ([#350](https://github.com/ArcReel/ArcReel/issues/350))
* **自定义供应商支持 NewAPI 格式**（统一视频端点） ([#305](https://github.com/ArcReel/ArcReel/issues/305))


### ✨ 其他新功能

* 引入 release-please 自动化版本管理 ([#312](https://github.com/ArcReel/ArcReel/issues/312)) ([dda244c](https://github.com/ArcReel/ArcReel/commit/dda244cff89472d4dc61d9f7a7a2fde3747751c0))


### 🐛 Bug 修复

* **reference-video:** 修复 @ 提及选单被裁切、生成按钮无反馈与项目封面缺失 ([#378](https://github.com/ArcReel/ArcReel/issues/378)) ([65e33d7](https://github.com/ArcReel/ArcReel/commit/65e33d718c0f56d7c5502d26501b45011f52ffb1))
* **reference-video:** 补 OUTPUT_PATTERNS 白名单修复生成视频 P0 失败 ([#373](https://github.com/ArcReel/ArcReel/issues/373)) ([8eec638](https://github.com/ArcReel/ArcReel/commit/8eec638cfbc0e78f508bd2739b65d09ac579f7ce))
* **reference-video:** Grok 生成默认 1080p 被 xai_sdk 拒绝 ([#387](https://github.com/ArcReel/ArcReel/issues/387)) ([79521da](https://github.com/ArcReel/ArcReel/commit/79521da748ac1b5611354a6da065d35c785bfecc))
* **script:** 剧本场景时长按视频模型能力匹配，修复被卡在 8 秒问题 ([#379](https://github.com/ArcReel/ArcReel/issues/379)) ([4d9c97b](https://github.com/ArcReel/ArcReel/commit/4d9c97b1c56693199c4b4b8b127e64483c939930))
* **script:** 修复 AI 生成剧本集号幻觉污染 `project.json` ([#363](https://github.com/ArcReel/ArcReel/issues/363)) ([5320e2d](https://github.com/ArcReel/ArcReel/commit/5320e2d2d16c619f398eb30dda1d2fa17382f5e9))
* **project-cover:** 合并 segments 与 video_units 遍历，修复封面误退到 scene_sheet ([#390](https://github.com/ArcReel/ArcReel/issues/390)) ([64d65c4](https://github.com/ArcReel/ArcReel/commit/64d65c4b0a68d4c2c5e9a43e029365d43dc07382))
* **assets:** 资产库返回按钮跟随来源页面 ([#389](https://github.com/ArcReel/ArcReel/issues/389)) ([b7e57be](https://github.com/ArcReel/ArcReel/commit/b7e57be923fb110b03c9323a070258e7fb6c3658))
* **cost-calculator:** 修正预设供应商文本模型定价 ([#388](https://github.com/ArcReel/ArcReel/issues/388)) ([559e748](https://github.com/ArcReel/ArcReel/commit/559e748646a0ea5513f71bf78573ea69881c451f))
* **popover:** 修复 ref 挂父节点时弹框定位到视窗左上角 ([#386](https://github.com/ArcReel/ArcReel/issues/386)) ([4247047](https://github.com/ArcReel/ArcReel/commit/42470478a702b9ff1d210420d2818e743a8219e5))
* **ark-video:** `content.image_url` 项必须带 `role` 字段 ([abe370c](https://github.com/ArcReel/ArcReel/commit/abe370c9e618a5f1a59d67be51889cd18828573e))
* **frontend:** 配置检测支持自定义供应商 ([1665b69](https://github.com/ArcReel/ArcReel/commit/1665b697b6ca4269de4ba7e44a2fc5625c38b4ec))
* **video:** seedance-2.0 模型不传 `service_tier` 参数 ([#325](https://github.com/ArcReel/ArcReel/issues/325)) ([66aa423](https://github.com/ArcReel/ArcReel/commit/66aa42394bc303473a4903fdbd815a5ac007a238))
* **frontend:** 重新生成 `pnpm-lock.yaml` 修复重复 key ([#331](https://github.com/ArcReel/ArcReel/issues/331)) ([a91fd8b](https://github.com/ArcReel/ArcReel/commit/a91fd8be1167a2f6e55eb3ad7210e810242b5312))
* **ci:** pin setup-uv to v7 in release-please workflow ([#315](https://github.com/ArcReel/ArcReel/issues/315)) ([b602779](https://github.com/ArcReel/ArcReel/commit/b602779aa5476061bc73cb118f52f15c332ad646))
* **docs,ci:** 回应 PR #310-314 review 反馈 ([#316](https://github.com/ArcReel/ArcReel/issues/316)) ([81ff8ce](https://github.com/ArcReel/ArcReel/commit/81ff8ce6b9ff8a3ff5c6f136d62e8a4cc66fc58f))


### ⚡ 性能与重构

* **backend:** 后端 AssetType 统一抽象（关闭 [#326](https://github.com/ArcReel/ArcReel/issues/326)） ([#336](https://github.com/ArcReel/ArcReel/issues/336)) ([9dcd221](https://github.com/ArcReel/ArcReel/commit/9dcd221d57bd1b3bf182ff3bc254813503b9acf6))
* **backend:** 消除 `_serialize_value` 对 Pydantic 的双遍历 ([#335](https://github.com/ArcReel/ArcReel/issues/335)) ([f945fad](https://github.com/ArcReel/ArcReel/commit/f945fad5c780dbd1531c55e0e87da0fdedcc3baa))
* PR [#307](https://github.com/ArcReel/ArcReel/issues/307) tech-debt follow-up（P1 + P2 低风险） ([#327](https://github.com/ArcReel/ArcReel/issues/327)) ([c23972a](https://github.com/ArcReel/ArcReel/commit/c23972a2f017b825aa09ffff86bcfccfaec7f23d))


### 📚 文档

* 新增 PR 模板、CODEOWNERS，扩展 CONTRIBUTING ([#308](https://github.com/ArcReel/ArcReel/issues/308)) ([4c0da4c](https://github.com/ArcReel/ArcReel/commit/4c0da4c9cbd2986589bf6cb14a4b2261705225aa))
