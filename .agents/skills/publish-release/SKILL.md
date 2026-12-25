---
name: publish-release
description: 发版：合并 Release PR，起草版本亮点，确认后写入 Changelog 与 GitHub Release。
disable-model-invocation: true
---

# 发版

参数为空时从「合并 Release PR」开始；参数带版本号时该版本已经发布，从「亮点草案」开始。

## 合并 Release PR

调用本 skill 即授权在闸门通过时合并。

release-please 在 `release-please--branches--main--components--arcreel` 分支上创建草稿 PR，避免每次合入 `main` 都触发全量 CI。

1. 等待 release-please 完成对 `origin/main` 最新提交的处理。只有 Changelog 变化时它才重建发布分支，因此 PR 可以落后于不进 Changelog 的提交。
2. 如果 PR 仍是草稿，运行 `gh pr ready <PR>` 将其标记为可评审。
3. 确认最新 PR 提交的全量 Tests、CodeQL 和 macOS、Windows 桌面冒烟测试均已运行，所有检查通过后再合并。草稿阶段跳过的检查不算通过。检查失败时将修复合入 `main`，等待 release-please 更新后重新核对。

切入 `v1.0.0` 正式版时，在实际切版提交的 commit footer 中一次性写入 `Release-As: 1.0.0` 触发目标版本，不在 `.release-please-config.json` 中常驻 `release-as` 字段。

完成判据：`gh release view v<版本>` 返回已发布的 Release。tag 触发的 Docker Release 在后台运行即可，无需等待，随即进入「亮点草案」。

## 亮点草案

版本亮点是 Changelog 明细之上的**导读**，写给**创作者**（`PRODUCT.md`「Users」）：他们据此判断这一版值不值得升级、升级后先试什么。

1. 运行本 skill 目录下的 `scripts/release_notes.py themes [版本]`，获取按 Spec 归并的 Changelog 条目以及最近一版的亮点作为参考。
2. 按 `GLOSSARY.md` 与 `tech-doc-style-chinese` 起草，把握下面四点：
   - **主题来自 Spec**：先读每个 Spec 的 Problem Statement 与 Solution，再定主题，写创作者原来的问题和现在能做的事。无 Spec 归属的条目按同一标准取舍。Changelog 条目用来核对事实。
   - **导读要取舍**：只留创作者会为之升级或主动去试的主题，篇幅与分量相称。最近一版亮点是篇幅与语气的参照。
   - **界面词**：功能、模型和供应商都用创作者在界面上看到的叫法（`frontend/src/i18n/zh/`、模型目录的 `display_name`），实现写成结果。
   - **升级提示**：升级后会改变创作者现有数据、设置或使用前提的变化，不写进亮点条目，在亮点列表之后用引用块单列，每项一条；所属主题未入选时同样列在这里。没有这类变化时省略引用块。
3. 向用户展示完整草案和一行未入选清单，然后结束当前回合。格式：

   ```markdown
   ### 🌟 版本亮点

   * **名称：** 创作者得到的结果。

   > **升级提示**
   >
   > * 变化本身，以及创作者需要做什么。
   ```

完成判据：每个入选主题都写出了创作者原来的问题和现在能做的事，每句话都有 Changelog、Spec 或 issue 原文支持；全部 Changelog 条目都核对过是否需要升级提示；用户已明确确认完整草案。

## 发布亮点

草案完成判据满足后，把确认稿原样存成文件，运行 `scripts/release_notes.py apply <版本> <文件>`。脚本自行提交 `CHANGELOG.md`、推送 `main` 并写入 GitHub Release，当前分支保持原样；已有亮点时原位替换。

完成判据：脚本输出两行校验通过。
