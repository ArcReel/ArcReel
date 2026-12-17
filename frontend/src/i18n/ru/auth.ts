import type enAuth from '../en/auth';

export default {
  'login': 'Войти',
  'login_brand_tagline': 'Студия создания AI-видео',
  'login_failed': 'Не удалось войти',
  'username': 'Имя пользователя',
  'password': 'Пароль',
  'logging_in': 'Вход…',
  'first_login_help': 'Как найти логин и пароль по умолчанию',
} satisfies Record<keyof typeof enAuth, string> & Record<string, string>;
