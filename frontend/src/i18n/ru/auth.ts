import type enAuth from '../en/auth';

export default {
  'login': 'Войти',
  'logging_in': 'Вход…',
  'login_failed': 'Не удалось войти',
  'username': 'Имя пользователя',
  'password': 'Пароль',
  'login_subtitle': 'Войдите в свою учётную запись',
  'first_login_hint': 'Для первого входа регистрация не нужна: имя пользователя по умолчанию — <code>admin</code>, пароль — значение <code>AUTH_PASSWORD</code> в файле <code>.env</code> каталога развёртывания.',
  'first_login_help': 'Справка по первому входу',
} satisfies Record<keyof typeof enAuth, string> & Record<string, string>;
