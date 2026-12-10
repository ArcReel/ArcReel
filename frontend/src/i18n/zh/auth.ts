import type enAuth from '../en/auth';

export default {
  'login': '登录',
  'logging_in': '登录中…',
  'login_failed': '登录失败',
  'username': '用户名',
  'password': '密码',
  'login_subtitle': '使用账号登录',
  'first_login_help': '如何获取默认账号与密码',
} satisfies Record<keyof typeof enAuth, string>;
