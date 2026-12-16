import { useId, type ComponentType, type SVGProps } from "react";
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

function ModelGoLogo(props: SVGProps<SVGSVGElement>) {
  const id = useId();
  return (
    <svg viewBox="-5 -13 63 63" fill="none" aria-hidden="true" {...props}>
      <path
        d="M10.7927 8.61695C13.5902 4.60534 19.1102 3.62125 23.1218 6.41871C27.1331 9.21619 28.1173 14.7353 25.3201 18.7468L16.1199 31.9412C13.3224 35.9525 7.8023 36.9367 3.79078 34.1394C-0.220836 31.342 -1.20492 25.8219 1.59254 21.8103L10.7927 8.61695ZM22.238 12.4587C20.6573 9.15782 16.0948 8.80762 14.0291 11.8289L4.77906 25.3582C3.624 27.0479 4.04641 29.3534 5.72535 30.5242L6.00464 30.7185C7.68324 31.889 9.99186 31.4893 11.1785 29.822L22.5789 13.8015C22.6902 13.6451 22.7076 13.4405 22.6248 13.2673L22.238 12.4587Z"
        fill={`url(#${id}-p0)`}
      />
      <path
        d="M40.6717 8.62475C37.8742 4.61318 32.3542 3.62906 28.3426 6.42651C24.3312 9.22404 23.347 14.7441 26.1443 18.7556L36.2254 33.2107C39.0228 37.2222 44.5419 38.2063 48.5535 35.4089C52.565 32.6116 53.5498 27.0924 50.7527 23.0808L40.6717 8.62475ZM29.4656 12.948C31.0463 9.64691 35.6089 9.29679 37.6746 12.3181L46.9246 25.8474C48.0796 27.537 47.6579 29.8416 45.9793 31.0124L45.7 31.2078C44.0214 32.3784 41.7128 31.9777 40.5262 30.3103L29.1248 14.2898C29.0137 14.1334 28.996 13.9287 29.0789 13.7556L29.4656 12.948Z"
        fill={`url(#${id}-p1)`}
      />
      <path
        d="M36.0445 17.4938C40.0713 14.6642 45.63 15.635 48.4596 19.6617L50.7838 22.9703C53.6131 26.9971 52.6425 32.5549 48.6158 35.3844C44.5891 38.2138 39.0313 37.2431 36.2018 33.2164L33.8766 29.9088C31.0471 25.8821 32.0178 20.3233 36.0445 17.4938ZM44.567 23.6334C43.2026 21.6918 40.5224 21.2234 38.5807 22.5875L36.8658 23.7926C36.5405 24.0212 36.4616 24.4702 36.69 24.7955L40.6021 30.3619C41.7314 31.969 43.9492 32.3564 45.5562 31.2272C47.1633 30.0979 47.5506 27.8801 46.4215 26.2731L44.567 23.6334Z"
        fill={`url(#${id}-p2)`}
      />
      <path
        d="M26.3091 8.38397C29.1212 4.38259 34.6447 3.41857 38.6461 6.23058C40.5996 7.60355 41.8284 9.62267 42.248 11.7955L33.8996 10.3774L33.8367 10.7463C32.3558 10.6871 30.8415 11.3282 29.8734 12.73L20.54 26.2479C19.4499 27.8269 19.8364 29.9895 21.4062 31.0928C22.9759 32.1959 25.1422 31.8279 26.2588 30.2677L33.3746 20.4674C34.0033 19.3825 34.8684 18.4161 35.9503 17.6515L38.9749 20.2866L39.3116 20.3434L39.2095 20.4915L39.264 20.5386L38.5242 21.4929L30.6669 32.9859C27.8549 36.9872 22.3313 37.9512 18.3299 35.1393C14.3286 32.3273 13.3645 26.8037 16.1765 22.8023L26.3091 8.38397Z"
        fill={`url(#${id}-p3)`}
      />
      <path d="M26.736 19.5942L25.9199 18.4422L28.9681 14.0742L29.7361 15.1542L26.736 19.5942Z" fill="#016084" />
      <path d="M34.1038 30.1517L33.3838 29.0715L36.5038 24.5117L37.2238 25.4715L34.1038 30.1517Z" fill="#0DAA5C" />
      <path
        d="M28.9443 5.94528C32.9198 3.45025 38.1963 4.49324 40.9102 8.38473L50.9902 22.8398C53.7131 26.7444 52.8523 32.0771 49.1055 34.9384L46.3418 30.9648C47.4995 29.7149 47.6832 27.7907 46.6826 26.3271L37.4326 12.7978C36.2298 11.0391 34.181 10.4245 32.3672 10.8681L28.9443 5.94528Z"
        fill={`url(#${id}-p4)`}
      />
      <g filter={`url(#${id}-f0)`}>
        <ellipse
          cx="14.7105"
          cy="8.81654"
          rx="6.2113"
          ry="2.29879"
          transform="rotate(-34.7901 14.7105 8.81654)"
          fill="#DBEAFE"
          fillOpacity="0.2"
        />
      </g>
      <g filter={`url(#${id}-f1)`}>
        <ellipse
          cx="14.6912"
          cy="8.27106"
          rx="1.55994"
          ry="0.84666"
          transform="rotate(-30.9643 14.6912 8.27106)"
          fill="white"
          fillOpacity="0.25"
        />
      </g>
      <defs>
        <filter
          id={`${id}-f0`}
          x="4.64238"
          y="0.000781059"
          width="20.1361"
          height="17.6313"
          filterUnits="userSpaceOnUse"
          colorInterpolationFilters="sRGB"
        >
          <feFlood floodOpacity="0" result="BackgroundImageFix" />
          <feBlend mode="normal" in="SourceGraphic" in2="BackgroundImageFix" result="shape" />
          <feGaussianBlur stdDeviation="2.4" result="effect1_foregroundBlur" />
        </filter>
        <filter
          id={`${id}-f1`}
          x="10.8842"
          y="4.78945"
          width="7.61445"
          height="6.96406"
          filterUnits="userSpaceOnUse"
          colorInterpolationFilters="sRGB"
        >
          <feFlood floodOpacity="0" result="BackgroundImageFix" />
          <feBlend mode="normal" in="SourceGraphic" in2="BackgroundImageFix" result="shape" />
          <feGaussianBlur stdDeviation="1.2" result="effect1_foregroundBlur" />
        </filter>
        <linearGradient
          id={`${id}-p0`}
          x1="21.7998"
          y1="5.7482"
          x2="2.47965"
          y2="34.308"
          gradientUnits="userSpaceOnUse"
        >
          <stop stopColor="#385AFF" />
          <stop offset="0.2" stopColor="#577BFF" />
          <stop offset="0.6" stopColor="#0410FF" />
        </linearGradient>
        <linearGradient
          id={`${id}-p1`}
          x1="25.5047"
          y1="13.3531"
          x2="43.8717"
          y2="36.9938"
          gradientUnits="userSpaceOnUse"
        >
          <stop offset="0.025898" stopColor="#004ACB" />
          <stop offset="0.331731" stopColor="#21C497" />
          <stop offset="1" stopColor="#7322A5" />
        </linearGradient>
        <linearGradient
          id={`${id}-p2`}
          x1="39.8159"
          y1="16.7124"
          x2="45.936"
          y2="36.9926"
          gradientUnits="userSpaceOnUse"
        >
          <stop stopColor="#24D880" />
          <stop offset="0.286647" stopColor="#24D681" />
          <stop offset="0.758498" stopColor="#0EC969" />
          <stop offset="1" stopColor="#0CC265" />
        </linearGradient>
        <linearGradient
          id={`${id}-p3`}
          x1="38.7833"
          y1="20.6591"
          x2="19.9351"
          y2="36.1293"
          gradientUnits="userSpaceOnUse"
        >
          <stop stopColor="#24D97E" />
          <stop offset="0.757282" stopColor="#188DDA" />
          <stop offset="1" stopColor="#247DC6" />
        </linearGradient>
        <linearGradient
          id={`${id}-p4`}
          x1="28.1043"
          y1="6.51327"
          x2="44.1096"
          y2="36.7542"
          gradientUnits="userSpaceOnUse"
        >
          <stop offset="0.025898" stopColor="#13DA74" />
          <stop offset="0.163462" stopColor="#13DA74" />
          <stop offset="0.390141" stopColor="#13DA74" />
          <stop offset="0.612591" stopColor="#13DA74" />
          <stop offset="1" stopColor="#0BC264" />
        </linearGradient>
      </defs>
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
    {
      name: "ModelGo",
      Logo: ModelGoLogo,
      url: "https://modelgo.ai/?utm_source=arcreel&utm_medium=sponsorship&utm_content=docs&campaign_id=arcreel&ad_group_id=docs",
      description: translate({
        id: "sponsors.modelgo.description",
        message: "一个 API Key 调用多款 AI 模型，涵盖图片与视频生成，新用户充值最高赠 25 美金，支持企业开票。",
        description: "ModelGo description in the navbar sponsor card",
      }),
    },
  ];
}

export const BECOME_SPONSOR_URL = "mailto:support@arc-reel.com";
