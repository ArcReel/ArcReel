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
  <strong>An Agent-driven, open-source AI video creation workspace</strong>
  <br>
  Turn novels, screenplays, product assets, or a story idea into character-consistent, controllable, cost-trackable short videos that remain editable.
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
  <a href="https://arc-reel.com"><strong>Website / Desktop Download</strong></a>
  ·
  <a href="#quick-start">Quick Start</a>
  ·
  <a href="https://docs.arc-reel.com/en/guide/getting-started">Getting Started</a>
  ·
  <a href="https://docs.arc-reel.com/en/">Documentation</a>
  ·
  <a href="#community">Community</a>
</p>

<p align="center">
  <img src="docs/assets/screenshots/hero.webp" alt="ArcReel Workspace" width="900">
</p>

## Sponsors

> [Want to appear here?](mailto:support@arc-reel.com)

<table>
  <tr>
    <td width="200" align="center" valign="top">
      <a href="https://metaso.cn/minimax-h3/?s=arc"><img src="docs/assets/sponsors/metaso.png" alt="Metaso" width="180"></a>
    </td>
    <td valign="top">
      <strong>Video Generation API | Metaso</strong><br>
      [MiniMax H3] Backed by 8,000 GPUs — <strong>from CNY 0.01/sec at 768P and CNY 0.016/sec at 1080P</strong>. Supports direct <strong>30-second video</strong> output, an API compatible with the <strong>OpenAI protocol</strong>, and <strong>ComfyUI</strong> — cheaper than local deployment.<br>
      [HappyWan] Limited-time offer: <strong>42% off</strong>!<br>
      🎁 <a href="https://metaso.cn/minimax-h3/?s=arc">Sign up via ArcReel's exclusive link</a> to claim bonus credits and an exclusive discount.
    </td>
  </tr>
  <tr>
    <td width="200" align="center" valign="top">
      <a href="https://go.apimart.ai/tw-arcreel"><img src="docs/assets/sponsors/apimart.webp" alt="APIMart" width="180"></a>
    </td>
    <td valign="top">
      <strong>APIMart: Low-cost API for AI image & video generation</strong><br>
      Thanks to APIMart for sponsoring this project! APIMart is a low-cost API platform for AI image and video generation. <strong>GPT-Image-2 starts at $0.0085 per image, or 115+ images per dollar.</strong> <strong>Nano Banana 2 starts at $0.012 per image, or 80+ images per dollar</strong>, with fast generation and long-term stability. One async API covers both image and video: submit a task, get an ID, and fetch results via callback. Batch tens of thousands of images without timeouts, and switch models without changing code. Pay as you go, with no monthly fee — sign up through <a href="https://go.apimart.ai/tw-arcreel">this registration link</a> to get started.
    </td>
  </tr>
  <tr>
    <td width="200" align="center" valign="top">
      <a href="https://www.compshare.cn/video-studio?ytag=GPU_YY_YX_git_ArcReel"><img src="docs/assets/sponsors/compshare.png" alt="CompShare (UCloud)" width="180"></a>
    </td>
    <td valign="top">
      <strong>H3 Video Generation Service | CompShare (UCloud)</strong><br>
      CompShare by UCloud provides cost-effective H3 video generation covering text-to-video, first/last frame, and multi-reference generation. Supports up to <strong>30s video, 4K resolution, and CNY 0.08/sec at 768P</strong>, with API access, enterprise high concurrency, and self-service invoicing.<br>
      🎁 <a href="https://www.compshare.cn/video-studio?ytag=GPU_YY_YX_git_ArcReel">Sign up via ArcReel's exclusive link</a> to claim free bonus credits.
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
      <strong>ModelGo | One API Key for Multiple AI Models.</strong><br>
      🎁 Up to &#36;25 bonus on first top-up for new users! 50% off DeepSeek V4.1 Flash 1214.<br>
      🎨 Image models including GPT-Image-2, Nano Banana 3, and Seedream 5.5 for text-to-image and reference-image editing.<br>
      🎬 Video models including Seedance 2.5 and MiniMax H3 for creative video clips.<br>
      💡 Seedream 5.0 Flash text-to-image limited-time offer: &#36;0.0105/image (~95 images per &#36;1).<br>
      💰 Seedance 2.0 Mini limited-time 68% off: 720P video clips at ~&#36;0.02/sec (~&#36;0.01 for 5s).<br>
      🧧 Enterprise invoicing supported, with WeChat Pay, Alipay, and more.<br>
      <strong>🔔 Try now: <a href="https://modelgo.ai/?utm_source=arcreel&utm_medium=sponsorship&utm_content=readme&campaign_id=arcreel&ad_group_id=readme">ModelGo Website</a></strong>
    </td>
  </tr>
</table>

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/script.webp" alt="Episode script and shot pacing"></td>
    <td width="50%"><img src="docs/assets/screenshots/assets.webp" alt="Project assets and look inspector"></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/edit.webp" alt="Multi-track editing workspace"></td>
    <td width="50%"><img src="docs/assets/screenshots/ad-mode.webp" alt="Ad creation workspace"></td>
  </tr>
</table>

## Showcase

<div align="center">
  <video src="https://github.com/user-attachments/assets/fcc4ceb2-64dd-44a0-a32c-e0c00b2f9796" width="100%" controls></video>
</div>

> 《入职地府后投诉鬼都是我老客户》Episode 1

<div align="center">
  <video src="https://github.com/user-attachments/assets/d6bfe589-a5c0-4961-8bfe-b7b59be3bb8a" width="100%" controls></video>
</div>

> 《入职地府后投诉鬼都是我老客户》Episode 2

<div align="center">
  <video src="https://github.com/user-attachments/assets/1e580769-80f7-4d14-b46d-68569b6e7e4c" width="100%" controls></video>
</div>

> 《入职地府后投诉鬼都是我老客户》Episode 3

## What ArcReel is

ArcReel supports narration, drama, and ad creation. Creators can let an Agent orchestrate scripting, assets, storyboarding, and editing, while reviewing, editing, or regenerating any stage in the workspace.

- Reuse character, look, scene, prop, and product references across shots, compare multiple candidates, and restore earlier versions.
- Connect embedded Agents, external `/mcp` clients, and reusable creative skills, with configurable approval tiers for embedded sessions (external `/mcp` hosts control their own approvals).
- Configure text, image, video, and voice providers in one place, check cost estimates before generation, and track actual usage after calls.
- Edit multi-track timelines inside the studio and export playable MP4 videos or editable drafts for the mainland-China edition of Jianying. CapCut compatibility has yet to be verified.

## From source to final video

Import a novel, screenplay, or product assets, or start from a story idea or a blank project. Write formal episode scripts (Ad projects have a single episode), prepare and review reference sheets for characters, scenes, and props in Assets, then generate shots and voiceover using storyboard-to-video or reference-to-video mode. Arrange the timeline in Edit and export a final video or Jianying draft. For content types, generation modes, and review checkpoints, see [Workflows and Modes](https://docs.arc-reel.com/en/guide/workflows).

## Quick Start

### Desktop app

Download the installer from [GitHub Releases](https://github.com/ArcReel/ArcReel/releases/latest) or the [ArcReel website](https://arc-reel.com). Docker is not required.

- **macOS**: Apple Silicon (`arm64`) only. Download the `.dmg` file. The app is signed and notarized by Apple.
- **Windows**: x64. Download the `-x64-setup.exe` file. The installer is currently unsigned, so Windows SmartScreen may show a warning on first run.

The desktop app is in beta. For installation steps and data folders, see [Install the desktop app](https://docs.arc-reel.com/en/guide/getting-started#install-desktop). If you already run ArcReel with Docker or from source, see [Move to the desktop app](https://docs.arc-reel.com/en/ops/deployment#migrate-to-desktop).

### Self-host with Docker

Install Docker and Docker Compose, then run:

```bash
git clone https://github.com/ArcReel/ArcReel.git
cd ArcReel/deploy

cp .env.example .env
docker compose up -d
```

If the image pull fails, use the `ghcr.io` image, configure a proxy, or build locally. See [Alternatives When Image Pulls Fail](https://docs.arc-reel.com/en/ops/deployment#image-pull-alternatives).

Open <http://localhost:1241> in your browser and sign in as `admin`. If `AUTH_PASSWORD` is empty, ArcReel generates a random password on first startup and writes it back to `deploy/.env`.

> Default Compose publishes port `1241` on all host interfaces. Before enabling remote access, configure authentication and connect through an HTTPS reverse proxy, a VPN, or a secure tunnel. See [Reverse Proxy and HTTPS](https://docs.arc-reel.com/en/ops/deployment#reverse-proxy-and-https).

### Initial setup

Open **Settings**, configure the ArcReel Agent and the text, image, video, and other generation capabilities, then create a project.

For the complete first-run workflow, see [Getting Started](https://docs.arc-reel.com/en/guide/getting-started). For production deployment, upgrades, backups, and reverse proxies, see [Deployment and Operations](https://docs.arc-reel.com/en/ops/deployment).

## Documentation

- [Getting Started](https://docs.arc-reel.com/en/guide/getting-started) and the [documentation home](https://docs.arc-reel.com/en/) cover the creative workflow and link to topic guides.
- [Deployment and Operations](https://docs.arc-reel.com/en/ops/deployment) covers setup, upgrades, and backups.
- The [contributing guide](https://docs.arc-reel.com/en/dev/contributing) and [architecture overview](https://docs.arc-reel.com/en/dev/architecture) are for developers.

## Community

Scan the QR code to join the ArcReel Feishu community for help, release updates, and workflow discussions:

<p align="center">
  <img src="docs/assets/feishu-qr.png" alt="ArcReel Feishu Community QR Code" width="220">
</p>

Reproducible bugs and focused feature requests are welcome in [GitHub Issues](https://github.com/ArcReel/ArcReel/issues).

## Contributing

Contributions to code, documentation, tests, provider adapters, and reproducible bug reports are welcome.

See the [contributing guide](https://docs.arc-reel.com/en/dev/contributing) for local development, testing, and submitting changes.

## Star History

<a href="https://www.star-history.com/?repos=arcreel%2Farcreel&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=arcreel/arcreel&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=arcreel/arcreel&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=arcreel/arcreel&type=date&legend=top-left" />
 </picture>
</a>

## License and commercial use

ArcReel is licensed under the [GNU Affero General Public License v3.0](LICENSE). Additional terms are available in [NOTICE](NOTICE).

For organizations that cannot use AGPL-3.0, or need commercial deployment, white-labeling, or redistribution without AGPL obligations, contact:

**support@arc-reel.com**

Copyright © 2026 Pollo3470 and ArcReel contributors

---

<p align="center">
  If ArcReel helps your work, consider giving the project a ⭐ Star.
</p>
