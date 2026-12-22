# arcreel-market-core

ArcReel 的市场源工具与端点定义校验器。ArcReel 应用、市场源仓库的 CI 与官方服务共用同一套实现，确保同一份定义在三处得到完全一致的判定。关于市场源及端点定义的架构取舍，见 [ADR 0026](../../docs/adr/0026-market-distribution.md)、[ADR 0014](../../docs/adr/0014-portable-endpoint-definitions.md)。

## 与 `arcreel-market` 的关系

[`ArcReel/arcreel-market`](https://github.com/ArcReel/arcreel-market) 是官方市场源仓库，条目以
`endpoints/<slug>/definition.json` 或 `skills/<slug>/SKILL.md` 的目录约定存放，根目录的
`arcreel-market.json` 是由这些目录生成的索引。本包负责：

- 按目录结构生成索引（`generate`）；
- 按全部规则校验市场源目录（`check`）：包括索引结构、slug、旁置文件与图标、条目定义、索引条目与定义 `meta` 的投影一致性，以及版本门槛格式；本地 `generate` / `check` 与远程抓取共用同一严格 UTF-8 JSON 解码边界（拒绝 `NaN` / `Infinity` 等非标准常量，且容器嵌套深度上限为 `MAX_JSON_DEPTH = 32`）；
- 为客户端提供市场源地址解析、索引解析与远程抓取边界。

索引上限为 1 MiB（1,048,576 字节）。`generate` 按 UTF-8 编码后的实际大小检查，计入缩进和末尾换行。`check` 检查磁盘文件大小，客户端下载时也执行同一上限。超限时请减少清单中的文件或拆分市场源。

市场源仓库本身不维护任何校验逻辑。它的 PR 校验与索引发布直接调用 ArcReel 主仓的两条可复用工作流（`market-validate.yml`、`market-publish-index.yml`）：工作流安装本包后，通过主仓的 `scripts.market` 注入应用翻译并运行上述两个命令。第三方市场源（fork 或自建）也采用相同方式接入。

## 创作技能

索引 1.1.0 支持混合发布技能和端点。1.0 客户端忽略技能，新客户端仍能读取 1.0 端点。所有条目共用源内唯一的 slug。

在 `skills/dialogue/SKILL.md` 中填写 YAML 头和正文。名称须与目录名相同。作者和版本也可以写在 `metadata` 中，省略时分别取 `Anonymous` 和 `1.0.0`。更新内容时请递增版本。可选的 `homepage` 和 `min_app_version` 沿用端点的格式。

```markdown
---
name: dialogue
description: 精简剧本对白
author: Writer
version: 1.0.0
---

保留人物语气，删掉重复的解释。
```

`generate` 将 `path` 写为 `skills/dialogue`，将目录内所有文件按相对路径排序写入 `files`。每项包含 `path` 与原始字节的十六进制 `sha256`。存在 `scripts/` 时 `has_scripts` 为真。可选的根目录图标为正方形的 `icon.png`、`icon.webp` 或 `icon.svg`，上限 64 KiB。每个技能最多 256 个文件、合计 32 MiB，`SKILL.md` 最多 512 KiB。禁止链接、越界路径和明文凭证。提交前运行 `check`，确认文件、摘要和元数据与索引一致。

## 为什么包含视频后端契约等叶子模块

端点定义校验器分为两层：`schema.json` 负责结构校验，语义层负责检查占位符、取值路径、状态映射与能力声明。由于语义层依赖若干与市场无关的叶子模块，本包将它们一并收录：

| 模块 | 校验器用它做什么 |
|---|---|
| `video_backend_contract` | 供应商任务状态的四档归一、参考音频模式及其与数量的一致性判定 |
| `aspect_size` | 模板引擎按画幅与分辨率档位推导宽高 |
| `auth_section` | 两种 `kind` 共用的 `auth` 节模板原语与检查 |
| `definition_diagnostics`、`definition_schema_errors` | 诊断载体与 jsonschema 报错的归一 |
| `comfyui` | `kind: comfyui` 定义的结构契约与语义判定 |
| `validation_messages` | locale-neutral 的消息载体 |

这些模块只依赖标准库与本包的第三方依赖，不依赖 ArcReel 应用的任何部分；ArcReel 应用在运行时直接导入它们，不再另存副本。

## 诊断与翻译

诊断一律是稳定码加参数（`ValidationMessage(key, params)`），本包不携带翻译目录。渲染由调用方传入
translator；没有翻译目录的边界（本包的 CLI、异常文本）用 `code_translator` 输出键名与参数本身。
本包能产出的全部消息键见 `arcreel_market_core.message_keys.MESSAGE_KEYS`，ArcReel 应用的
zh / en / ru / vi 目录覆盖其中每一个键，由应用侧的一致性测试保护。

## 使用

命令行：

```bash
python -m arcreel_market_core generate <市场源目录> [--name ...] [--default-name ...] [--dry-run]
python -m arcreel_market_core check <市场源目录>
```

退出码非零即表示校验不通过，诊断信息逐行输出为 `文件:定位: [code] key(params)`，汇总同样输出键名与参数。
在 ArcReel 仓库内需要自然语言诊断输出时，可使用与工作流相同的入口：

```bash
python -m scripts.market [--locale zh|en|vi] check <市场源目录>
python -m scripts.market [--locale zh|en|vi] generate <市场源目录>
```

默认输出中文；`arcreel_market_core.market.cli.main` 也接受 `translate=` 参数，可由宿主注入自定义 translator。

作为依赖引入（以 git tag 固定版本）：

```bash
pip install "arcreel-market-core @ git+https://github.com/ArcReel/ArcReel@<tag>#subdirectory=packages/arcreel-market-core"
```

```python
from arcreel_market_core.endpoint_definition import validate_definition
from arcreel_market_core.market import check_source

diagnostics = validate_definition(definition)
payload = diagnostics.to_payload(translate)  # {"errors": [{"path", "code", "message"}], "warnings": [...]}
```

## 开发

本包是 ArcReel 仓库 uv workspace 的成员，测试位于本目录的 `tests/` 下，与应用测试分开运行：

```bash
uv run python -m pytest packages/arcreel-market-core/tests
```
