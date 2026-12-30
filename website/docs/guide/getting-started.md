---
id: getting-started
title: 快速开始
description: 安装或部署 ArcReel，完成首次模型与 Agent 配置，创建项目并导出第一条视频。
sidebar_position: 1
---

# 快速开始 {#getting-started}

本教程带你安装或部署 ArcReel，配置模型和 Agent，创建一个短项目，生成第一镜画面，并在剪辑阶段预览和导出视频。

打开界面、浏览示例和编写脚本不产生费用。调用第三方模型生成文本、图片、视频或配音时，费用由对应供应商按其计费规则收取。首次体验建议先做一两镜验证效果。

## 1. 安装或部署 ArcReel {#install-arcreel}

根据使用环境选择安装方式。两种方式都需要能访问所选模型供应商的网络和足够的磁盘空间。使用云端 API 时不要求本机配备 GPU。

| 安装方式 | 支持系统 | 前置要求 |
|---|---|---|
| 桌面版 | macOS（仅 Apple Silicon，`arm64`）或 Windows（x64） | 内置运行环境，无需 Docker |
| Docker 自托管 | Linux、macOS，或 Windows（WSL2 或 Docker Desktop） | Docker 与 Docker Compose，建议至少 2 GB 可用内存 |

### 安装桌面版 {#install-desktop}

桌面版目前处于 Beta 阶段，适合个人本机使用。前往 [GitHub Releases](https://github.com/ArcReel/ArcReel/releases/latest) 或 [arc-reel.com](https://arc-reel.com) 下载安装包。

- **macOS（Apple Silicon）**。下载 `ArcReel-<版本>-arm64.dmg`（不支持 Intel Mac），打开后拖入应用程序文件夹并启动。应用已签名并通过 Apple 公证。
- **Windows（x64）**。下载 `ArcReel-<版本>-x64-setup.exe`。安装包暂未签名，首次运行出现 SmartScreen 提示时，确认下载来源后依次点击**更多信息**和**仍要运行**，按向导安装并启动。

如需校验文件完整性，用 `shasum -a 256 <文件>`（macOS）或 `Get-FileHash <文件>`（Windows PowerShell）比对同一 Release 中的 `SHA256SUMS.txt`。

桌面版默认以「本机模式」运行，无需登录，启动后直接进入项目大厅。项目与数据库默认保存在 macOS 的 `~/Library/Application Support/ArcReel/data` 或 Windows 的 `%LOCALAPPDATA%\ArcReel\data`。更改数据目录或连接远程实例见[桌面版说明](../ops/deployment.md#desktop-app)；已有 Docker 或源码部署时，先阅读[迁移到桌面版](../ops/deployment.md#migrate-to-desktop)。如需从源码自行打包 Windows `.exe` 或 macOS `.dmg` 安装包，见[贡献指南的桌面端打包说明](../dev/contributing.md#desktop-packaging)。

### Docker 快速启动 {#docker-quick-start}

服务器长期运行，或使用 Intel Mac、Linux 时，使用 Docker 部署。

```bash
git clone https://github.com/ArcReel/ArcReel.git
cd ArcReel/deploy
cp .env.example .env
```

`.env` 中的认证变量说明如下：

- `AUTH_USERNAME` 默认为 `admin`。
- `AUTH_PASSWORD` 可留空，首次启动时会自动生成强密码并回写到 `.env`（不会打印到日志），也可以先手动填写。
- `AUTH_TOKEN_SECRET` 为可选项。留空时会自动生成并保存到 `projects/runtime/auth-token-secret`，重启后登录状态保持有效。

启动服务并检查健康状态：

```bash
docker compose up -d
curl http://localhost:1241/health
```

如果拉取 Docker Hub 镜像失败，将 `docker-compose.yml` 中的 `image` 改为 `ghcr.io/arcreel/arcreel:latest`，完整方案见[镜像拉取失败时的替代方案](../ops/deployment.md#image-pull-alternatives)。健康检查返回成功后，在浏览器打开 `http://localhost:1241`，用 `.env` 中的账号密码登录。

ArcReel 面向单名可信操作者在本地或私有网络内使用，不支持直接暴露到公网或多人共享实例。远程访问前，请开启认证并通过 HTTPS 反向代理、VPN 或安全隧道接入，详见[远程访问](../ops/remote-access.md)与[反向代理与 HTTPS](../ops/deployment.md#reverse-proxy-and-https)。需要 PostgreSQL 生产部署见[部署与运维](../ops/deployment.md)。

## 2. 完成首次配置 {#first-time-setup}

首次进入项目大厅时，右下角的「快速上手」清单展示三个里程碑：

1. 「配置图像或视频供应商」
2. 「配置创作 Agent」
3. 「创建项目并开始首次创作」

每项完成后会自动勾选。你可以点「隐藏引导」收起清单，在工作台左侧栏点击「快速上手」重新展开，或日后在「全局设置 → 关于」点击「重看引导」再次打开。

如果想先了解工作台界面，在空大厅点击「打开示例项目」。示例项目是一部可编辑的剧情短片，包含 1 个角色设定图、1 个场景设定图、3 个带分镜图的镜头（不含视频）和一条预演时间线。浏览项目和修改台词不消耗额度，只有主动发起模型生成时才会按供应商计费。

开始实际创作前，完成以下两项配置：

1. **配置模型供应商与默认模型**。打开「全局设置 → 供应商与模型」，添加内置或自定义供应商的 API 密钥并启用所需图像、视频、文本或配音模型，然后在「默认模型」中选定新项目默认使用的模型。各供应商接入与计费说明见[供应商与模型配置](./providers.md)。
2. **配置创作 Agent**。打开「全局设置 → Agent → 我的 Agent」，添加你要使用的 Agent。桌面版和默认 Docker 镜像已预装 Pi Harness，只要启用了受支持的文本模型 API 密钥即可直接使用。你也可以连接 Claude Code、Codex、Antigravity 订阅账号或本地 ACP 程序，详见[Harness、MCP 与记忆](./agent-engines.md)。

## 3. 创建第一个项目 {#create-first-project}

在项目大厅点击「新建项目」，在左侧选择起点：

- **「小说」**或**「已有剧本」**。上传或粘贴 `.txt`、`.md`、`.docx`、`.epub`、`.pdf` 原文，创建后进入「原文与分集」切分分集。
- **「一句灵感」**。需先配置好 Agent。创建后会在第 1 集的新会话里预填灵感，由 Agent 提问并协助整理故事稿。
- **「空白项目」**。直接进入第 1 集的「脚本」草稿，可手写镜头或稍后补充原文。
- **「从备份导入」**。导入之前导出的项目 ZIP。如果项目 ID 已存在，选「自动重命名导入」可同时保留原项目。

弹窗打开时，无论选择哪个起点，默认都选中「剧情演绎」、`9:16` 画幅和「分镜图生视频」，切换起点不会自动更改当前已选的创作类型。请按作品目标手动确认创作类型、画幅和生成方式后再创建。其中「广告」为单集项目，只能配合「一句灵感」或「空白项目」使用。

创作类型和生成方式在项目创建后不能更改。拿不准时，先对照[模式选择表](./workflows.md#mode-selection-table)。

## 4. 生成第一镜 {#generate-first-shot}

进入第 1 集后，工作台按「脚本」「分镜」「剪辑」顺序推进，侧栏的「项目资产」由全项目共用。

1. **准备脚本**。在「脚本」中点击「直接手写第一镜」写一两个镜头，或在侧栏打开「Agent 会话」，让 Agent 先只写一小场戏，不急着出图。触发生成前，可在[权限档位](./agent-engines.md#permissions)确认 Agent 的授权方式。
2. **确认设定图**。打开侧栏「项目资产」，核对角色与场景描述，提交生成设定图，或点击「上传设定图」使用已有图片。
3. **生成第一张分镜图与视频**。切换到「分镜」，选中第一镜，检查提示词、引用资产和按钮上的费用估算，点击「生成分镜图」。确认画面后再点击「生成视频」试跑一段。参考生视频项目会跳过分镜图，直接在检查器中用 `@` 引用资产并生成视频。

确认单镜画质、动作和耗时符合预期后，再批量制作其余镜头。角色造型、场景变体、宫格联合图和批量生成操作见[资产与分镜制作](./assets-and-storyboard.md)。

## 5. 预览、导出与核对费用 {#tasks-and-cost}

打开顶栏的「下一步」，可以查看按阶段分组的「待处理清单」，点击任意条目直接跳转到缺口位置。

1. **剪辑与导出**。切换到「剪辑」，按当前脚本建立剪辑时间线并试播效果，点击「导出」选择「成片 MP4」「预演 MP4」或「剪映草稿」。时间线编辑、配音、字幕与背景音乐说明见[剪辑、配音与导出](./editing-and-export.md)，剪映导入步骤见[剪映草稿导出](./jianying-export.md)。
2. **查看任务**。在项目侧栏打开「任务」查看排队、运行和失败记录。排队中的任务可点「取消任务」或「全部取消」，已开始运行的任务会继续跑完以避免浪费额度。如果视频已在供应商侧生成完成但下载失败，点击「重试下载」取回文件，不会重复提交和计费。
3. **核对用量与费用**。在「全局设置 → 用量与费用」按项目、模型和时间查看估算费用与订阅调用次数，计费规则见[计费与费用估算](./providers.md#billing)。

## 6. 下一步 {#next-steps}

- 阅读[创作流程与模式](./workflows.md)，理解三种创作类型、两种生成方式和审核节点。
- 阅读[资产与分镜制作](./assets-and-storyboard.md)，掌握角色造型、场景变体、合并资产、宫格分镜和批量队列。
- 阅读[剪辑、配音与导出](./editing-and-export.md)，完成多轨道剪辑、旁白配音与成片交付。
- 阅读[部署与运维](../ops/deployment.md)与[常见问题](./faq.md)，配置备份升级或排查异常。
