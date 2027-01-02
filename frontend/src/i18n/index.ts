import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import LanguageDetector from 'i18next-browser-languagedetector';
import resourcesToBackend from 'i18next-resources-to-backend';
import { BRAND } from '@/branding';

const loaders = import.meta.glob<Record<string, Record<string, unknown>>>('./{en,zh,vi,ru}.ts');

export const SUPPORTED_LANGUAGES = ['zh', 'en', 'vi', 'ru'] as const;
export type SupportedLanguage = typeof SUPPORTED_LANGUAGES[number];

export const LANGUAGE_DISPLAY_LABELS: Record<SupportedLanguage, string> = {
  zh: '中文',
  en: 'English',
  vi: 'Tiếng Việt',
  ru: 'Русский',
};

const I18N_NAMESPACES = [
  'common',
  'auth',
  'dashboard',
  'errors',
  'templates',
  'assets',
  'onboarding',
  'workflow',
] as const;

function applyBrandPlaceholders(value: unknown): unknown {
  if (typeof value === 'string') {
    // Function replacer avoids `$`-sequences in BRAND.name (e.g. "Product$1")
    // being interpreted as String.prototype.replace patterns.
    return value.replace(/\[\[\s*brand\s*\]\]/g, () => BRAND.name);
  }
  if (Array.isArray(value)) {
    return value.map(applyBrandPlaceholders);
  }
  if (value && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      out[k] = applyBrandPlaceholders(v);
    }
    return out;
  }
  return value;
}

// 初始化也会触发 languageChanged，文档语言跟随实际加载的译文。
i18n.on('languageChanged', (language) => {
  if (typeof document === 'undefined') return;
  const resolved = i18n.resolvedLanguage ?? language;
  document.documentElement.lang = resolved === 'zh' ? 'zh-CN' : resolved;
});

// 构建期 localeBundles 插件校验所有支持语言与 en 键集完全对齐，
// 因此已支持的完整语言无需再预加载 zh 兜底包；未知语言回退到 zh。
const COMPLETE_LOCALE_FALLBACKS: Record<string, string[]> = {
  zh: [],
  en: [],
  vi: [],
  ru: [],
  default: ['zh'],
};

export const i18nReady = i18n
  .use(
    resourcesToBackend(async (lang: string, ns: string) => {
      const loader = loaders[`./${lang}.ts`];
      if (!loader) {
        // LanguageDetector 可能解析出 zh-CN / en-GB 等带区域的 BCP47 代码，
        // i18next 会先按完整代码请求一次再 fallback 到 zh/en。这是预期路径，
        // 不应该升级成异常。返回空对象让 i18next 走 fallback 链。
        console.warn(`i18n: no resource for ${lang}/${ns}, falling back`);
        return {};
      }
      const mod = await loader();
      return applyBrandPlaceholders(mod[ns]) as Record<string, string>;
    }),
  )
  .use(LanguageDetector)
  .use(initReactI18next)
  .init({
    fallbackLng: COMPLETE_LOCALE_FALLBACKS,
    supportedLngs: SUPPORTED_LANGUAGES,
    load: 'languageOnly',
    debug: false,
    interpolation: { escapeValue: false },
    defaultNS: 'common',
    ns: I18N_NAMESPACES,
    partialBundledLanguages: true,
    returnEmptyString: true,
    react: { useSuspense: false },
  });

export default i18n;
