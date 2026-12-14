# Chinese Tech Doc Style

这是一份中文技术写作 Skill，适用于技术文档、产品介绍、API 文档和界面文案的撰写、改写、校对与审阅。

写作时保留原文的事实、条件和作者口吻，减少空话、重复表达和生硬的翻译腔，统一技术术语与中文排版。

项目还提供两个仅依赖 Python 标准库的工具，用于检查中文文案、自动调整排版和处理 Markdown 段落换行。

如果需要一套适合中文技术文档的基础写作规范，这份 Skill 可以直接拿来使用，或是作为参考。

[安装](#安装与使用) · [验证](#验证安装) · [改写示例](#改写前后对照) · [写作规则](#核心规则概览) · [项目配置](#项目级配置) · [自动检查](#自动检查工具)

## 安装与使用

选择安装方式：[Codex](#codex) · [Claude Code](#claude-code) · [Google Antigravity](#google-antigravity) · [Gemini CLI](#gemini-cli) · [本地源码](#从本地源码安装)

以下终端命令适用于 macOS 和 Linux。使用 `npx` 需要 Node.js，使用 `git clone` 时目标目录应为空或尚未创建。

### Codex

在项目根目录执行以下命令。加上 `-g` 可安装到用户级目录，供所有项目使用。

```bash
npx skills add https://github.com/Fenng/Tech-Doc-Style-Chinese -a codex
```

团队如需固定版本，可直接安装 [v0.4.0](https://github.com/Fenng/Tech-Doc-Style-Chinese/releases/tag/v0.4.0) 到用户级目录。

```bash
skill_dir="${CODEX_HOME:-$HOME/.codex}/skills/tech-doc-style-chinese"
git clone --depth 1 --branch v0.4.0 https://github.com/Fenng/Tech-Doc-Style-Chinese.git "$skill_dir"
```

在 Codex 中输入 `$tech-doc-style-chinese` 可直接调用。

### Claude Code

在项目根目录执行以下命令。默认安装到当前项目，加上 `-g` 可安装到用户级目录。

```bash
npx skills add https://github.com/Fenng/Tech-Doc-Style-Chinese -a claude-code
```

也可以请 Claude Code 直接安装，说明希望使用的安装范围。

```text
请将 https://github.com/Fenng/Tech-Doc-Style-Chinese 中的 Skill 安装到当前项目。
```

### Google Antigravity

Antigravity App、CLI 和 IDE 共用以下用户级目录。只需安装一次。

```bash
skill_dir="$HOME/.gemini/config/skills/tech-doc-style-chinese"
git clone --depth 1 --branch v0.4.0 https://github.com/Fenng/Tech-Doc-Style-Chinese.git "$skill_dir"
```

仅在当前项目使用时，将完整的 Skill 目录放在项目根目录下的 `.agents/skills/tech-doc-style-chinese/`。IDE 也兼容旧目录 `~/.gemini/antigravity/skills/`。

在 Antigravity App 或 CLI 中输入 `/tech-doc-style-chinese` 可直接调用。若 CLI 已在运行，先执行 `/skills reload`。

### Gemini CLI

在终端执行以下命令，按提示确认安装。默认安装到用户级目录。仅在当前项目使用时，在项目根目录执行并加上 `--scope workspace`。

```bash
gemini skills install https://github.com/Fenng/Tech-Doc-Style-Chinese.git
```

在 Gemini CLI 交互会话中依次执行以下命令，确认列表中出现 `tech-doc-style-chinese`。项目级 Skill 需要在受信任的工作区中加载。

```text
/skills reload
/skills list
```

**官方文档**

- [Google Antigravity 的 Agent Skills](https://antigravity.google/docs/skills/)
- [Gemini CLI 的 Agent Skills](https://geminicli.com/docs/cli/skills/)

### 从本地源码安装

在本仓库根目录执行以下命令。按需选择一个目标目录，已有的同名文件会被覆盖。

```bash
# Codex
skill_dir="${CODEX_HOME:-$HOME/.codex}/skills/tech-doc-style-chinese"
# Claude Code
# skill_dir="$HOME/.claude/skills/tech-doc-style-chinese"
# Google Antigravity
# skill_dir="$HOME/.gemini/config/skills/tech-doc-style-chinese"
# Gemini CLI
# skill_dir="$HOME/.gemini/skills/tech-doc-style-chinese"

mkdir -p "$skill_dir" && cp -R SKILL.md agents references scripts "$skill_dir/"
```

手动升级时请复制整个 `scripts/` 目录，两个检查工具共用其中的模块。

## 验证安装

先在所用工具中确认已加载 `tech-doc-style-chinese`，再尝试以下校对任务。

```text
请用 tech-doc-style-chinese 校对以下句子，只调整排版。
使用API获取数据，等待3秒。
```

预期结果为「使用 API 获取数据，等待 3 秒。」

如需检查文件是否完整，请在已安装的 Skill 根目录（包含 `SKILL.md`）运行以下命令。需要 Python 3.10 或更高版本。两项检查均输出 `PASS` 表示规则文件和脚本通过本地检查。

```bash
(test -s SKILL.md &&
  test -s references/terminology-and-typography.md &&
  test -s references/controlled-technical-chinese.md &&
  test -s references/api-status-copy.md &&
  test -s references/project-overrides-example.md &&
  test -s references/natural-chinese.md &&
  test -s scripts/typography.py &&
  python3 -B scripts/lint_copy_rules.py SKILL.md references &&
  python3 -B scripts/unwrap_md_paragraphs.py --check SKILL.md references)
```

## 改写前后对照

### 去 AI 味，保留作者口吻

**改写前**　值得注意的是，这次升级不仅仅是一次简单的功能迭代，更是一次用户体验的全面提升。通过引入批量导出能力，用户可以更加高效、便捷地完成多个报表的导出操作。

**改写后**　本次升级增加了批量导出功能，可以一次导出多份报表。

写更新说明时，直接告诉读者现在能做什么。写个人体验时，保留作者自己的判断。

**改写前**　总的来说，我在这台旧电脑上试了两次，感觉还是旧版快一点。

**改写后**　我在这台旧电脑上试了两次，感觉还是旧版快一点。

「在这台旧电脑上」「试了两次」说明了测试条件，「感觉」表明这是个人判断。模型结合上下文决定哪些话可以删，文案检查器不判定文本来源。

### 区分预计耗时和承诺时限

**原文**　请求成功后，任务进入队列，通常在 5 分钟内完成。

**不恰当的改写**　请求成功后，任务将在 5 分钟内完成。

**推荐改写**　请求成功后，任务进入队列。任务通常在 5 分钟内完成。

「进入队列」说明请求成功时任务所处的状态。删掉「通常」，就把预计耗时写成了对完成时间的承诺。

### 中文排版

**改写前**　`点击“保存”后，等待3秒再调用API。`

**改写后**　`点击「保存」后，等待 3 秒再调用 API。`

上例同时调整了引号和空格。自动排版脚本只调整空格，对引号仅提供建议。运行 `python3 scripts/lint_copy_rules.py --fix --diff example.md` 可预览改动：

```diff
-使用API获取数据，每次请求最多返回100条记录。
+使用 API 获取数据，每次请求最多返回 100 条记录。

-文件大小不能超过10GB，超时时间为200ms。
+文件大小不能超过 10 GB，超时时间为 200 ms。

-运行`npm install`安装依赖。
+运行 `npm install` 安装依赖。
```

### 技术文案

**改写前**　`通过该平台，开发者被赋能以实现对多个服务日志的一站式检索。`

**改写后**　开发者可以在平台上集中搜索多个服务的日志。

### 操作步骤与风险提示

**改写前**　选择备份文件并点击「恢复」，操作前需暂停写入，因为恢复会覆盖现有数据。

**改写后**

> **警告**　恢复备份会覆盖现有数据。

1. 暂停写入。
2. 选择备份文件。
3. 点击「恢复」。

## 适用场景

- 文档首页、落地页、首屏文案
- 接口文档、参数说明、错误码说明、更新日志
- 操作手册、安装与部署步骤、多步骤 API 调用流程
- 故障排查、运维 Runbook、安全说明
- 产品介绍、功能说明、解决方案
- 界面文案、按钮文案、导航标签、提示信息

改写和排版时，代码字面量、JSON 键名、URL、API 路径、数据库字段名和其他机器可读标识符保持原样。

## 核心规则概览

- 改写时保留事实、限制、条件和确定程度
- 中文引号统一使用直角引号 `「」`
- 默认避免直接称呼读者，具体语气遵循项目约定
- 在可见正文中处理中文与英文、数字之间的留白
- 中文段落在源文件中保持一段一行，不做硬换行
- 避免机械直译 `Success`、`Invalid`、`Bad Request` 等英文状态词
- 避免高频互联网黑话，如 `赋能`、`抓手`、`闭环`、`打通`
- 减少机械对比、空泛总结和多余分段，保留作者的口吻和判断
- 操作手册、故障排查和运维文档采用受控中文写作方法

**详细规范**

- [SKILL.md](./SKILL.md)
- [公开说明稿](./NoCode-Skill.md)

## 借鉴 STE 的技术写作方法

本项目借鉴 ASD-STE100（Simplified Technical English，简称 STE）的受控语言方法，减少中文技术文档中的歧义。

- 同一概念使用一致的术语。
- 每个步骤只写一个主要动作。
- 在操作前说明前置条件和风险。
- 写清谁来操作、操作什么，以及预期结果。
- 保留原文中的限制、例外和警告，不添加原文没有的信息。

这些规则主要适用于操作手册、部署说明、故障排查和运维文档。产品介绍和界面文案可按需选用。

STE 面向英文技术文档。本项目借鉴其中适用于中文的方法，不代表输出符合该标准。

**延伸阅读**

- [受控中文技术写作](./references/controlled-technical-chinese.md)
- [ASD-STE100 官方说明](https://www.asd-ste100.org/about_STE.html)

## 项目级配置

这份 Skill 只放通用规则，不把某个项目的版本展示、品牌语气、术语表或信息架构硬编码到核心规范里。

如果项目存在自己的约定，在目标项目中建立单独的覆盖文件。可以从以下模板开始：

- `references/project-overrides-example.md`

这类覆盖文件适合放：

- 版本展示约定
- 品牌或术语偏好
- 文档结构偏好
- 当前项目特有示例

模板本身不包含默认生效的业务术语。不要把示例文件当成目标项目约定。

## 自动检查工具

### 文案检查与 CI

**v0.4.0 升级提醒**　从 v0.3.3 升级后，`--strict` 会同时检查文案和中文排版。原先通过的 CI 可能因缺少空格或需要人工确认的排版提示而返回退出码 2。升级前可用新版脚本运行 `python3 scripts/lint_copy_rules.py --typography .` 查看新增提示，不会修改文件。未启用严格模式的默认文案检查不变。

仓库内置了一个零依赖校验脚本，用于检查高频规则。结果分为：

- `error`：高度确定的错误，检查器默认返回非零退出码
- `warning`：需要结合上下文判断的表达
- `style`：项目风格和术语偏好

检查器会保护代码块、行内代码、URL、Markdown 链接目标和单段或多段 API 路径。`截止日期`、`登陆月球`、`配制溶液`、`H5` 等语境项不再作为确定错误。

本地执行：

```bash
python scripts/lint_copy_rules.py
```

仅检查指定文件或目录：

```bash
python scripts/lint_copy_rules.py SKILL.md NoCode-Skill.md references/
```

将警告和风格提示也作为失败处理：

```bash
python scripts/lint_copy_rules.py --strict SKILL.md references/
```

忽略单行检查：

```markdown
需要保留的原文 <!-- copy-lint-disable-line -->
```

运行回归测试：

```bash
python -m unittest discover -s tests -v
```

GitHub Actions 配置文件为 `.github/workflows/skill-lint.yml`，会在 `pull_request` 和 `main` 分支 `push` 时自动运行。

### 中文自动排版

中文自动排版需要 Python 3.10 或更高版本，无需安装第三方库。

```bash
# 只检查排版，不改文件
python3 scripts/lint_copy_rules.py --typography docs/

# 预览差异，不改文件
python3 scripts/lint_copy_rules.py --fix --diff docs/

# 核对差异后，写回指定文件
python3 scripts/lint_copy_rules.py --fix docs/guide.md

# 保护项目专名，整行跳过。预览和写回时使用相同参数
python3 scripts/lint_copy_rules.py --fix --diff --keep '示例App' docs/
```

| 规则 | 处理方式 |
| --- | --- |
| T001 至 T003 | 调整中文与英文、数字、行内代码之间的空格 |
| T004、T005 | 清理中文全角标点旁的空格，合并正文中的部分重复空格 |
| T006、T007 | 调整常见单位和符号的留白，如 `10 GB`、`200 ms`、`50%`、`90°` |
| T008 至 T010 | 提示复核引号、省略号和半角标点，保留原文 |
| T011 | 发现疑似命令参数时跳过整行，提示人工确认 |

本项目默认写作 `50%`。按国际单位制（SI）排版时应写作 `50 %`，可用 `--keep ' %'` 跳过包含该写法的行。详见[单位与百分号](./references/terminology-and-typography.md#数字单位与日期)。

普通正文中的 `200ms` 会改为 `200 ms`。命令参数如 `--timeout 200ms` 应用反引号包住，方便脚本继续处理同一行的正文。数字之间的 `%` 可能表示取模，保留原有间距。裸 URL 中的中文标点可能属于地址，脚本会保留到下一个空白字符或行尾。

`--typography --strict` 只检查排版。有未解决的提示时，严格模式返回 2。修复模式只处理排版，必须明确指定文件或目录。`--diff` 仅显示拟写入的差异，人工复核提示输出到标准错误。

工具处理可识别的中文段落和列表正文，跳过代码块、表格、标题、引用块及部分复杂标记。简单链接仅调整外侧留白。专名和未标记的技术字面量可能无法自动识别，建议先预览，用行内代码保护字面量，或使用 `--keep` 和单行忽略标记。写回前检查所有目标的编码和重复执行结果，逐文件替换，不提供整批回滚。

### 展开段落硬换行

段落中间的手动断行会增加阅读和审阅 Markdown 源文件的难度。在中英文交界处断行，还可能导致部分渲染器多加或漏掉空格。

脚本将段落和列表项还原为「一段一行」。阅读时可开启编辑器的自动换行。

检查是否存在硬换行，不改动文件：

```bash
python scripts/unwrap_md_paragraphs.py --check .
```

展开指定文件或目录，直接写回：

```bash
python scripts/unwrap_md_paragraphs.py docs/ README.md
```

只查看结果，不写回文件：

```bash
python scripts/unwrap_md_paragraphs.py --stdout docs/guide.md
```

拼接边界按中西文留白规则处理：中文与中文之间不加空格，中文与半角英文、数字之间加一个空格，全角标点两侧不加空格。

脚本先扫描结构再拼接段落，因此以下内容按整块保留，不只保护起始行：front matter、围栏代码块（包括写在列表标记之后的 `- ```sh`）、缩进代码块（包括列表项内的缩进代码）、表格行、标题、分隔线、多行 HTML 块（`<pre>`、`<script>`、`<style>`、`<textarea>` 和注释）、链接引用定义、引用块，以及行尾两个空格或反斜杠表示的显式换行。

需要整份文件跳过时，在代码块之外单独用一行写出标记：

```markdown
<!-- unwrap-disable-file -->
```

标记只在独立成行且不在代码块、HTML 块内时生效，因此上面这段代码示例不会让本文件免检。

脚本只处理拼接边界，不修改段落内部已有的留白、标点和措辞。展开后仍需人工复查一遍边界留白和列表、表格结构。

## 仓库结构

- `SKILL.md`：正式技能入口，供 Codex、Claude Code 等 Agent 使用
- `NoCode-Skill.md`：对外说明稿，适合公开阅读和分享
- `README.md`：GitHub 仓库首页说明
- `agents/openai.yaml`：技能展示元数据
- `references/`：按任务读取的详细规则和项目覆盖模板
- `scripts/lint_copy_rules.py`：轻量检查器
- `scripts/markdown_structure.py` 和 `scripts/typography.py` 提供结构识别和中文排版规则。手动安装时请复制整个 `scripts/` 目录。
- `scripts/unwrap_md_paragraphs.py`：展开段落硬换行的工具
- `tests/`：检查器、技能结构和硬换行工具的回归测试

## 发布建议

如果只是公开分享规范内容：

- 保留 `NoCode-Skill.md`
- 用 `README.md` 做仓库首页说明

如果希望别人能直接安装使用：

- 保留 `SKILL.md`
- 保留 `agents/openai.yaml`
- 在仓库里明确目录结构和安装方式

<!-- 作者：Fenng（GitHub：@Fenng） -->

## License

本项目采用 MIT License。  
详见 [LICENSE](./LICENSE)。
