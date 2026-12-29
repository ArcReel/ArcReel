<h1 align="center">
  <br>
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-animated-light.svg">
    <source media="(prefers-color-scheme: dark)" srcset="frontend/public/logo-animated.svg">
    <img src="docs/assets/logo-animated-light.svg" alt="ArcReel Logo" width="128">
  </picture>
  <br>
  ArcReel
  <br>
</h1>

<p align="center">
  <strong>Agent 驱动的开源 AI 视频创作工作台</strong>
  <br>
  将小说、剧本、商品素材或一句灵感转化为角色一致、过程可控、成本可追踪且可继续编辑的短视频。
</p>

<p align="center">
  <a href="README.md"><img src="https://img.shields.io/badge/lang-中文-red?style=flat-square" alt="中文"></a>
  <a href="README.en.md"><img src="https://img.shields.io/badge/lang-English-blue?style=flat-square" alt="English"></a>
</p>

<p align="center">
  <a href="https://github.com/ArcReel/ArcReel/releases/latest"><img src="https://img.shields.io/github/v/release/ArcReel/ArcReel?style=flat-square&label=release" alt="Release"></a>
  <a href="https://hub.docker.com/r/arcreel/arcreel"><img src="https://img.shields.io/docker/pulls/arcreel/arcreel?style=flat-square&logo=docker&logoColor=white&label=docker%20pulls" alt="Docker"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-2ea44f?style=flat-square" alt="License"></a>
  <a href="https://github.com/ArcReel/ArcReel"><img src="https://img.shields.io/github/stars/ArcReel/ArcReel?style=flat-square" alt="Stars"></a>
</p>

<p align="center">
  <a href="https://arc-reel.com"><strong>官网 / 桌面版下载</strong></a>
  ·
  <a href="#快速开始">快速开始</a>
  ·
  <a href="https://docs.arc-reel.com/guide/getting-started">入门教程</a>
  ·
  <a href="https://docs.arc-reel.com/">完整文档</a>
  ·
  <a href="#交流群">加入社区</a>
</p>

<p align="center">
  <img src="docs/assets/screenshots/hero.webp" alt="ArcReel 工作台" width="900">
</p>

## 赞助商

> [想出现在这里？](mailto:support@arc-reel.com)

<table>
  <tr>
    <td width="200" align="center" valign="top">
      <a href="https://metaso.cn/minimax-h3/?s=arc"><img src="docs/assets/sponsors/metaso.png" alt="秘塔科技" width="180"></a>
    </td>
    <td valign="top">
      <strong>视频生成 API｜秘塔科技</strong><br>
      【MiniMax H3】视频生成 1 分钱一秒，我们准备了 8000 张 GPU 支撑服务：<strong>768P 低至 0.01 元/秒，1080P 低至 0.016 元/秒</strong>。支持直出 <strong>30 秒视频</strong>、API 兼容 <strong>OpenAI 协议</strong>、<strong>ComfyUI</strong>，比本地部署还便宜。<br>
      【HappyWan】限时折扣：<strong>5.8 折</strong>！<br>
      🎁 通过 <a href="https://metaso.cn/minimax-h3/?s=arc">ArcReel 专属链接注册</a>，即可领取赠送额度及专属优惠。
    </td>
  </tr>
  <tr>
    <td width="200" align="center" valign="top">
      <a href="https://go.apimart.ai/tw-arcreel"><img src="docs/assets/sponsors/apimart.webp" alt="APIMart" width="180"></a>
    </td>
    <td valign="top">
      <strong>APIMart：AI 图片/视频生成低价 API</strong><br>
      感谢 APIMart 赞助了本项目！APIMart 是专注 AI 图片/视频生成的低价 API 平台，<strong>GPT-Image-2 低至 $0.0085/张，1 美元可出图 115+ 张</strong>。<strong>Nano Banana 2 低至 $0.012/张，1 美元可出图 80+ 张</strong>，出图速度快且长期稳定。图片、视频一套异步 API 通吃，提交任务拿 ID、回调取结果，跑批万张不超时、换模型不改代码。按量付费、无月费，通过<a href="https://go.apimart.ai/tw-arcreel">此注册链接</a>注册即可开用。
    </td>
  </tr>
  <tr>
    <td width="200" align="center" valign="top">
      <a href="https://www.compshare.cn/video-studio?ytag=GPU_YY_YX_git_ArcReel"><img src="docs/assets/sponsors/compshare.png" alt="优云智算" width="180"></a>
    </td>
    <td valign="top">
      <strong>H3 视频生成服务｜优云智算</strong><br>
      优云智算提供高性价比 H3 视频生成服务，涵盖文生视频、首尾帧及全能参考。支持最长 <strong>30s 视频、4K 画质，768P 仅 0.08 元/秒</strong>。支持 API 调用、企业高并发、自助开票。<br>
      🎁 通过 <a href="https://www.compshare.cn/video-studio?ytag=GPU_YY_YX_git_ArcReel">ArcReel 专属链接注册</a>，即可领取免费赠送额度。
    </td>
  </tr>
  <tr>
    <td width="200" align="center" valign="top">
      <a href="https://modelgo.ai/?utm_source=arcreel&utm_medium=sponsorship&utm_content=readme&campaign_id=arcreel&ad_group_id=readme">
        <picture>
          <source media="(prefers-color-scheme: light)" srcset="docs/assets/sponsors/modelgo-light.svg">
          <source media="(prefers-color-scheme: dark)" srcset="docs/assets/sponsors/modelgo-dark.svg">
          <img src="docs/assets/sponsors/modelgo-light.svg" alt="ModelGo" width="180">
        </picture>
      </a>
    </td>
    <td valign="top">
      <strong>ModelGo｜一个 API Key 调用多款 AI 模型。</strong><br>
      🎁 新用户充值最高赠 25 美金！5 折享 DeepSeek V4.1 Flash 1214 版。<br>
      🎨 GPT-Image-2、Nano Banana 3、Seedream 5.5 等图片模型可选，文生图、参考图改图都能做。<br>
      🎬 用 Seedance 2.5、MiniMax H3 等视频模型，生成创意视频片段。<br>
      💡 Seedream 5.0 Flash 文生图限时 &#36;0.0105/张，&#36;1 约出 95 张图。<br>
      💰 Seedance 2.0 Mini 限时 3.2 折，720P 视频素材约 0.02 &#36;/秒，5 秒约 0.01 &#36;。<br>
      🧧 支持企业开票；支持微信、支付宝等支付方式。<br>
      <strong>🔔 立即体验：<a href="https://modelgo.ai/?utm_source=arcreel&utm_medium=sponsorship&utm_content=readme&campaign_id=arcreel&ad_group_id=readme">ModelGo官网</a></strong>
    </td>
  </tr>
</table>

## 界面一览

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/script.webp" alt="分集脚本与镜头节奏"></td>
    <td width="50%"><img src="docs/assets/screenshots/assets.webp" alt="项目资产与造型检查器"></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/edit.webp" alt="多轨剪辑工作台"></td>
    <td width="50%"><img src="docs/assets/screenshots/ad-mode.webp" alt="广告创作工作台"></td>
  </tr>
</table>

## 案例

<div align="center">
  <video src="https://github.com/user-attachments/assets/fcc4ceb2-64dd-44a0-a32c-e0c00b2f9796" width="100%" controls></video>
</div>

> 《入职地府后投诉鬼都是我老客户》第 1 集

<div align="center">
  <video src="https://github.com/user-attachments/assets/d6bfe589-a5c0-4961-8bfe-b7b59be3bb8a" width="100%" controls></video>
</div>

> 《入职地府后投诉鬼都是我老客户》第 2 集

<div align="center">
  <video src="https://github.com/user-attachments/assets/1e580769-80f7-4d14-b46d-68569b6e7e4c" width="100%" controls></video>
</div>

> 《入职地府后投诉鬼都是我老客户》第 3 集

## ArcReel 是什么

ArcReel 支持旁白、剧情和广告三类创作。创作者可以让 Agent 编排脚本、资产、分镜与剪辑全流程，也可以随时在工作台审核、修改或单独重做任一阶段的结果。

- 跨镜头复用角色、造型、场景、道具和商品素材，支持多候选对比与版本回滚。
- 自由接入内嵌 Agent、外部 `/mcp` 工具与创作技能，内嵌会话支持按权限档位控制审批（外部 `/mcp` 由宿主决定授权）。
- 统一管理文本、图像、视频和配音供应商，生成前查看费用预估，调用后追踪实际用量。
- 在工作台内完成多轨剪辑并导出 MP4 成片，或导出中国大陆版剪映草稿继续精修。CapCut 兼容性尚未验证。

## 从输入到成片

可以导入小说、剧本或商品素材，也可以从一句灵感或空白项目开始。编写各集正式脚本（广告项目只有一集），在资产页准备并核对角色、场景、道具等参考图，再通过分镜图生视频或参考生视频生成镜头与配音。最后在剪辑页整理时间线，输出成片或剪映草稿。创作类型、生成方式和审核流程见[创作流程与模式](https://docs.arc-reel.com/guide/workflows)。

## 快速开始

### 桌面版

从 [GitHub Releases](https://github.com/ArcReel/ArcReel/releases/latest) 或[官网](https://arc-reel.com)下载安装包，无需安装 Docker：

- **macOS**：仅支持 Apple Silicon（`arm64`），下载 `.dmg`。应用已签名并经过 Apple 公证。
- **Windows**：支持 x64，下载 `-x64-setup.exe`。安装包暂未签名，首次运行时 Windows SmartScreen 可能弹出警告。

桌面版目前处于 Beta 阶段。安装步骤和数据目录见[安装桌面版](https://docs.arc-reel.com/guide/getting-started#install-desktop)。已有 Docker 或源码部署时，见[迁移到桌面版](https://docs.arc-reel.com/ops/deployment#migrate-to-desktop)。

### Docker 自托管

准备好 Docker 和 Docker Compose 后，执行以下命令：

```bash
git clone https://github.com/ArcReel/ArcReel.git
cd ArcReel/deploy

cp .env.example .env
docker compose up -d
```

如果拉取镜像失败，可改用 `ghcr.io` 镜像、配置代理或本地构建，见[镜像拉取失败时的替代方案](https://docs.arc-reel.com/ops/deployment#image-pull-alternatives)。

打开浏览器访问 <http://localhost:1241>，使用默认用户名 `admin` 登录。如果 `AUTH_PASSWORD` 留空，首次启动时会自动生成随机密码并写回 `deploy/.env`。

> 默认的 Compose 配置会将 `1241` 端口发布到宿主机的所有网络接口。如需远程访问，请先配置认证，并通过 HTTPS 反向代理、VPN 或安全隧道接入。详见[反向代理与 HTTPS](https://docs.arc-reel.com/ops/deployment#reverse-proxy-and-https)。

### 首次配置

进入 **设置** 页面，配置 ArcReel Agent 以及文本、图像、视频等生成能力，随后即可创建项目开始制作。

完整的首次使用流程见 [完整入门教程](https://docs.arc-reel.com/guide/getting-started)；生产部署、升级、备份和反向代理见 [部署与运维](https://docs.arc-reel.com/ops/deployment)。

## 文档

- [入门教程](https://docs.arc-reel.com/guide/getting-started)和[文档首页](https://docs.arc-reel.com/)提供创作说明和主题索引。
- [部署与运维](https://docs.arc-reel.com/ops/deployment)说明部署、升级与备份。
- [贡献指南](CONTRIBUTING.md)和[架构说明](https://docs.arc-reel.com/dev/architecture)面向开发者。

## 交流群

扫码加入飞书交流群，获取使用帮助、版本动态和创作经验：

<p align="center">
  <img src="docs/assets/feishu-qr.png" alt="ArcReel 飞书交流群二维码" width="220">
</p>

遇到可复现的 Bug 或明确的功能需求，也可以直接提交 [GitHub Issue](https://github.com/ArcReel/ArcReel/issues)。

## 贡献

欢迎贡献代码、文档、测试、供应商适配和问题复现。

本地开发环境、测试方法与提交流程请见[贡献指南](CONTRIBUTING.md)。

## Star History

<a href="https://www.star-history.com/?repos=arcreel%2Farcreel&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=arcreel/arcreel&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=arcreel/arcreel&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=arcreel/arcreel&type=date&legend=top-left" />
 </picture>
</a>

## 许可证与商业使用

ArcReel 采用 [GNU Affero General Public License v3.0](LICENSE)，附加条款见 [NOTICE](NOTICE)。

如果你的组织无法采用 AGPL-3.0，或者希望在不承担 AGPL 开源义务的情况下进行商业部署、白标或再分发，请联系：

**support@arc-reel.com**

Copyright © 2026 Pollo3470 and ArcReel contributors

---

<p align="center">
  如果 ArcReel 对你有帮助，欢迎点亮一个 ⭐ Star。
</p>
