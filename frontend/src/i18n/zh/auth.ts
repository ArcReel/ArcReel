import type enAuth from '../en/auth';

export default {
  'login': '登录',
  'logging_in': '登录中…',
  'login_failed': '登录失败',
  'username': '用户名',
  'password': '密码',
  'login_subtitle': '使用账号登录',
  'first_login_hint': '首次登录无需注册：默认用户名为 <code>admin</code>，密码见部署目录 <code>.env</code> 文件中的 <code>AUTH_PASSWORD</code>。',
  'first_login_help': '首次登录说明',
} satisfies Record<keyof typeof enAuth, string>;
