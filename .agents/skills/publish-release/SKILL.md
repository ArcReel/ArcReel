---
name: publish-release
description: 发版：合并 Release PR，起草版本亮点，确认后写入 Changelog 与 GitHub Release。
disable-model-invocation: true
---

# 发版

参数为空时从「合并 Release PR」开始；参数带版本号时该版本已发布，直接从「亮点草案」开始。

## 合并 Release PR

调用本 skill 即授权在闸门通过时 squash 合并。

- Release PR 分支为 `release-please--branches--main--components--arcreel`。
- 闸门：`release-please` 针对 `origin/main` 最新提交的运行已完成，且全部检查通过（`release-please` 仅在 Changelog 有变化时重建分支，head 可落后于不进 Changelog 的提交）。闸门不过时修复合入 `main`，等待分支重建。
- 需手动指定版本号时，在对应提交的 commit footer 一次性写入 `Release-As: <版本>`，不在 `.release-please-config.json` 常驻 `release-as`。

完成判据：`gh release view v<版本>` 返回已发布的 Release。tag 触发的后台构建（Docker、桌面端等）无需等待，随即进入「亮点草案」。

## 亮点草案

运行本 skill 目录下的 `scripts/release_notes.py themes [版本]` 获取本版变更条目与最近一版亮点。

版本亮点是写给**准备升级的创作者**的产品导读，帮他们快速判断值不值得升级、升级后先试什么。遵循 `GLOSSARY.md` 与 `tech-doc-style-chinese`，把握四条原则：

- **创作者视角与优先级**：按升级后对创作者的实际价值排序、合并与取舍，而非按代码改动量或实现结构。用创作者在界面上看到的名称（可对照 `frontend/src/i18n/zh/` 与模型目录）陈述结果，仅在必须借旧行为才说得清时简短对比。
- **克制、自然、可一屏扫完**：以最近一版已发布亮点为篇幅与平实书面口吻的参照，只讲核心体验，不展开实现细节，也不写成宣传文案或口语。
- **高信噪比升级提示**：仅列出不看会影响存量项目/用法、或需要创作者手动处理的破坏性与迁移变化；在亮点列表后用引用块单列，无则省略。
- **事实有据**：每处陈述均以本版真实变更（Changelog、PR、议题或代码）为依据。

向用户展示完整草案与一行未入选清单，然后结束回合等待确认。格式：

```markdown
### 🌟 版本亮点

* **主题名：** 创作者得到的产品结果。

> **升级提示**
>
> * 变化本身，以及创作者需要做什么。
```

完成判据：用户明确确认完整草案。

## 发布亮点

将确认稿原样存成临时文件，运行 `scripts/release_notes.py apply <版本> <文件>`（脚本自动提交 `CHANGELOG.md`、推送 `main` 并更新 GitHub Release，不改动当前分支；已有亮点时原位替换）。

完成判据：脚本输出两行校验通过。
