import type enOnboarding from '@/i18n/en/onboarding';
export default {
  'welcome_title': '欢迎使用 [[brand]]',
  'welcome_body': '从脚本开始，整理资产、制作分镜，再到剪辑中预览和导出。你可以手动写稿，也可以在左侧会话中请 Agent 协助。',
  'lobby_create_title': '新建项目',
  'lobby_create_body': '选择小说、已有剧本、一句灵感或空白项目，也可以从备份导入。手动写稿无需配置模型。需要生成图片时，在「设置 → 供应商与模型」选择图像模型。',
  'settings_providers_title': '配置供应商',
  'next': '下一步',
  'prev': '上一步',
  'done': '完成',
  'skip': '跳过',
  'replay_title': '使用引导',
  'replay_desc': '重看首次使用引导，了解主要界面和基本流程。',
  'replay_action': '重看引导',
} satisfies Record<keyof typeof enOnboarding, string>;
