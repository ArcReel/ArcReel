import type enAuth from "@/i18n/en/auth";

export default {
  'login': 'Đăng nhập',
  'logging_in': 'Đang đăng nhập...',
  'login_failed': 'Đăng nhập thất bại',
  'username': 'Tên đăng nhập',
  'password': 'Mật khẩu',
  'login_subtitle': 'Đăng nhập bằng tài khoản của bạn',
  'first_login_hint': 'Lần đăng nhập đầu tiên không cần đăng ký: tên đăng nhập mặc định là <code>admin</code>, mật khẩu là giá trị <code>AUTH_PASSWORD</code> trong tệp <code>.env</code> của thư mục triển khai.',
  'first_login_help': 'Hướng dẫn đăng nhập lần đầu',
} satisfies Record<keyof typeof enAuth, string>;
