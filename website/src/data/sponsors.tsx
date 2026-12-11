import type { ComponentType, SVGProps } from "react";
import { translate } from "@docusaurus/Translate";

export interface Sponsor {
  name: string;
  Logo: ComponentType<SVGProps<SVGSVGElement>>;
  url: string;
  description: string;
}

function ApimartLogo(props: SVGProps<SVGSVGElement>) {
  return (
    <svg viewBox="280 271 1500 1500" fill="currentColor" aria-hidden="true" {...props}>
      <path d="M 508 528 L 509 1514 L 586 1514 L 588 1512 L 587 610 L 589 607 L 670 607 L 1022 1009 L 1027 1007 L 1388 607 L 1467 607 L 1469 609 L 1470 738 L 1469 1513 L 1551 1513 L 1551 528 L 1350 528 L 1026 901 L 841 687 L 707 528 Z" />
      <path d="M 627 646 L 626 1513 L 699 1513 L 700 785 L 1008 1131 L 1025 1147 L 1359 781 L 1360 1513 L 1434 1514 L 1435 646 L 1394 647 L 1240 821 L 1024 1059 L 1009 1045 L 789 795 L 661 646 Z" />
      <path d="M 732 872 L 732 1513 L 802 1514 L 805 1512 L 805 1052 L 808 1053 L 888 1145 L 1024 1293 L 1250 1047 L 1250 1513 L 1322 1514 L 1324 1512 L 1323 872 L 1304 890 L 1026 1196 L 1021 1195 Z" />
    </svg>
  );
}

function CompShareLogo(props: SVGProps<SVGSVGElement>) {
  return (
    <svg viewBox="0 0 100 100" aria-hidden="true" {...props}>
      <path
        d="M34.4 32 L50 41 L34.4 50 L18.8 41 Z M65.6 14 L81.2 23 L65.6 32 L50 23 Z M65.6 50 L81.2 59 L65.6 68 L50 59 Z"
        fill="#9EA8FF"
      />
      <path
        d="M18.8 41 L34.4 50 L34.4 68 L18.8 59 Z M50 23 L65.6 32 L65.6 50 L50 41 Z M50 59 L65.6 68 L65.6 86 L50 77 Z"
        fill="#6370FF"
      />
      <path
        d="M34.4 50 L50 41 L50 59 L34.4 68 Z M65.6 32 L81.2 23 L81.2 41 L65.6 50 Z M65.6 68 L81.2 59 L81.2 77 L65.6 86 Z"
        fill="#404BFF"
      />
    </svg>
  );
}

// translate() 须在渲染期调用才能取到当前 locale 的译文，所以用函数而不是模块级常量。
export function getSponsors(): Sponsor[] {
  return [
    {
      name: "APIMart",
      Logo: ApimartLogo,
      url: "https://go.apimart.ai/tw-arcreel",
      description: translate({
        id: "sponsors.apimart.description",
        message: "专注 AI 图片/视频生成的低价 API 平台，GPT-Image-2 低至 $0.006/张，一套异步 API 通吃图片与视频。",
        description: "APIMart description in the navbar sponsor card",
      }),
    },
    {
      name: translate({
        id: "sponsors.compshare.name",
        message: "优云智算",
        description: "CompShare sponsor name in the navbar",
      }),
      Logo: CompShareLogo,
      url: "https://www.compshare.cn/video-studio?ytag=GPU_YY_YX_git_ArcReel",
      description: translate({
        id: "sponsors.compshare.description",
        message: "高性价比 H3 视频生成服务，支持最长 30s、4K 画质，768P 仅 0.08 元/秒，支持 API 与企业高并发。",
        description: "CompShare description in the navbar sponsor card",
      }),
    },
  ];
}

export const BECOME_SPONSOR_URL = "mailto:support@arc-reel.com";
