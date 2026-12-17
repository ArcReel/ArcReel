import type enAuth from '../en/auth';

export default {
  'login': '登录',
  'login_brand_tagline': 'AI 视频创作工作台',
  'login_failed': '登录失败',
  'username': '用户名',
  'password': '密码',
  'logging_in': '登录中…',
  'first_login_help': '如何获取默认账号与密码',
} satisfies Record<keyof typeof enAuth, string>;
