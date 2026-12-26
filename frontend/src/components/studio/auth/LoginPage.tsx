import { DesktopDragStrip } from "@/desktop/DesktopWindowBridge";
import { useWindowChrome } from "@/desktop/host";
import { useState, type FormEvent } from "react";
import { ExternalLink, Eye, EyeOff, Globe, Lock, Moon, Sun, User } from "lucide-react";
import { useStudioGlassReduced } from "@/studio-glass";
import { setThemePreference } from "@/theme";
import { useAutoFocus } from "@/hooks/useAutoFocus";
import { errMsg, voidPromise } from "@/utils/async";
import { ROUTE_APP_STUDIO } from "@/app-routes";
import { useLocation, useRouter } from "wouter";
import { useTranslation } from "react-i18next";
import { useAuthStore } from "@/stores/auth-store";
import { safeReturnPath } from "@/utils/safe-url";
import { BRAND, getDocsPageUrl } from "@/branding";
import type { LoginResponse, ErrorResponse } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { LANGUAGE_DISPLAY_LABELS, SUPPORTED_LANGUAGES } from "@/i18n";

const secondary = "light-dark(#425e64, #b5cdd3)";
const glass = {
  background: "linear-gradient(165deg, light-dark(rgba(255,255,255,0.62), rgba(26,52,66,0.52)), light-dark(rgba(255,255,255,0.34), rgba(12,26,35,0.44)))",
  backdropFilter: "blur(28px) saturate(160%)",
  border: "1px solid light-dark(rgba(255,255,255,0.72), rgba(190,240,248,0.14))",
  boxShadow: "0 6px 18px -6px light-dark(#1c555f24, #00000059), inset 0 1px 0 light-dark(#ffffffcc, #e6fdff1f)",
};
const field = {
  height: "3.125rem",
  fontSize: "max(1rem, 16px)",
  paddingInlineStart: "2.75rem",
  paddingInlineEnd: "1rem",
  borderRadius: "0.9375rem",
  background: "light-dark(#ffffff8a, #03141e66)",
  borderColor: "light-dark(#23475122, #beeef61f)",
};

export function LoginPage() {
  const { t, i18n } = useTranslation(["common", "auth", "dashboard"]);
  const chrome = useWindowChrome();
  const reduced = useStudioGlassReduced("motion");
  const opaque = useStudioGlassReduced("transparency");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [, setLocation] = useLocation();
  const router = useRouter();
  const useRawSearch = router.searchHook;
  const search = useRawSearch(router);
  const login = useAuthStore((s) => s.login);
  const usernameRef = useAutoFocus<HTMLInputElement>();

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    setLoading(true);

    try {
      const body = new URLSearchParams({
        username,
        password,
        grant_type: "password",
      });
      const resp = await fetch("/api/v1/auth/token", {
        method: "POST",
        headers: {
          "Accept-Language": i18n.language || "zh",
        },
        body,
      });

      if (!resp.ok) {
        const data = await resp.json().catch(() => ({})) as Partial<ErrorResponse>;
        const detail = data.detail;
        throw new Error(typeof detail === "string" ? detail : t("auth:login_failed"));
      }

      const data = await resp.json() as LoginResponse;
      login(data.access_token, username);
      const returnTo = safeReturnPath(new URLSearchParams(search).get("from"));
      setLocation(returnTo ?? ROUTE_APP_STUDIO, { replace: true });
    } catch (err) {
      setError(errMsg(err, t("auth:login_failed")));
    } finally {
      setLoading(false);
    }
  };

  const surface = opaque ? "surface-island" : "";
  const surfaceStyle = opaque ? undefined : glass;

  return (
    <main
      data-testid="login-page"
      className="relative isolate flex min-h-dvh flex-col items-center justify-center"
      style={{
        padding: "calc(4.875rem + var(--safe-top)) 1.125rem calc(clamp(1.875rem, 6vh, 3.625rem) + var(--safe-bottom))",
        color: "light-dark(#112f37, #eefbfc)",
      }}
    >
      <DesktopDragStrip />
      <div aria-hidden className="pointer-events-none fixed inset-0 overflow-hidden" style={{ zIndex: -1 }}>
        <div
          className="absolute inset-0"
          style={{ animation: reduced ? "none" : "login-drift 19s ease-in-out infinite alternate" }}
        >
          <div className="size-full dark:hidden" style={{ background: "url(/login-light.webp) center / 100% 100%" }} />
          <div className="hidden size-full dark:block" style={{ background: "url(/login-dark.webp) center / 100% 100%" }} />
        </div>
        <div className="absolute inset-0" style={{ background: "url(/login-grain.webp) 0 0 / 80px", opacity: 0.055 }} />
      </div>

      <div className="absolute flex gap-3" style={{
        top: chrome ? "52px" : "calc(var(--safe-top) + min(4vw, 1.625rem))",
        right: "calc(var(--safe-right) + min(4vw, 2rem))",
      }}>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className={`${surface} rounded-full`}
          style={{ ...surfaceStyle, width: "2.375rem", height: "2.375rem" }}
          aria-label={t("dashboard:settings_theme")}
          onClick={() => setThemePreference(document.documentElement.classList.contains("dark") ? "light" : "dark")}
        >
          <Moon className="size-5 dark:hidden" aria-hidden />
          <Sun className="hidden size-5 dark:block" aria-hidden />
        </Button>
        <div className="relative flex items-center">
          <Globe aria-hidden size="1.125rem" className="pointer-events-none absolute left-4 z-10" />
          <select
            aria-label={t("dashboard:settings_interface_language")}
            className={`${surface} focus-ring h-full cursor-pointer appearance-none rounded-full pr-4`}
            style={{ ...surfaceStyle, fontSize: "0.8125rem", paddingLeft: "2.5625rem", fieldSizing: "content" }}
            value={i18n.resolvedLanguage}
            onChange={(e) => void i18n.changeLanguage(e.target.value)}
          >
            {SUPPORTED_LANGUAGES.map((lang) => (
              <option key={lang} value={lang}>{LANGUAGE_DISPLAY_LABELS[lang]}</option>
            ))}
          </select>
        </div>
      </div>

      <div style={{ width: "clamp(6.875rem, min(25vw, 18dvh), 8.75rem)", aspectRatio: 1 }}>
        <img src={reduced ? "/logo-light.svg" : "/logo-animated-light.svg"} alt="" className="w-full dark:hidden" />
        <img src={reduced ? "/logo.svg" : "/logo-animated.svg"} alt="" className="hidden w-full dark:block" />
      </div>
      <h1
        className="text-center"
        style={{
          fontFamily: 'Georgia, "Noto Serif SC", serif',
          fontWeight: 500,
          fontSize: "clamp(2.875rem, 6.3dvh, 3.5rem)",
          letterSpacing: "-0.04em",
          lineHeight: 1.06,
          margin: "0.4375rem 0 0.625rem",
        }}
      >
        {BRAND.name}
      </h1>
      <p className="text-center" style={{ color: secondary, fontSize: "1rem", letterSpacing: "0.08em" }}>
        {t("auth:login_brand_tagline")}
      </p>

      <form
        onSubmit={voidPromise(handleSubmit)}
        className={`${surface} flex w-full flex-col gap-6`}
        style={{
          ...surfaceStyle,
          boxShadow: opaque ? undefined : "0 28px 64px -16px light-dark(#1c555f28, #00000080), 0 8px 20px -8px light-dark(#1c555f18, #0000004d), inset 0 1px 0 light-dark(#ffffffd9, #e6fdff22)",
          borderRadius: "2rem",
          color: "inherit",
          maxWidth: "25rem",
          marginTop: "min(4dvh, 2.125rem)",
          padding: "min(6vw, 1.875rem) min(6vw, 2rem) 1.625rem",
        }}
      >
        <div className="flex flex-col gap-2">
          <label className="px-1 font-medium" htmlFor="login-username">{t("auth:username")}</label>
          <div className="relative flex items-center">
            <User aria-hidden size="1.125rem" color={secondary} className="pointer-events-none absolute left-4 z-10" />
            <Input
              id="login-username"
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              style={field}
              autoComplete="username"
              spellCheck={false}
              ref={usernameRef}
              required
            />
          </div>
        </div>

        <div className="flex flex-col gap-2">
          <label className="px-1 font-medium" htmlFor="login-password">{t("auth:password")}</label>
          <div className="relative flex items-center">
            <Lock aria-hidden size="1.125rem" color={secondary} className="pointer-events-none absolute left-4 z-10" />
            <Input
              id="login-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              type={visible ? "text" : "password"}
              style={{ ...field, paddingInlineEnd: "3.5rem" }}
              autoComplete="current-password"
              required
            />
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="absolute right-1 size-10 rounded-full"
              style={{ color: secondary }}
              aria-label={t(visible ? "hide" : "show")}
              aria-controls="login-password"
              onClick={() => setVisible(!visible)}
            >
              {visible ? <EyeOff aria-hidden className="size-5" /> : <Eye aria-hidden className="size-5" />}
            </Button>
          </div>
        </div>

        {error && (
          <p role="alert" className="rounded-xl bg-(--sg-err-soft) p-3 text-sm text-destructive">
            {error}
          </p>
        )}

        <Button
          type="submit"
          className="mt-1 w-full rounded-full font-semibold"
          style={{ height: "3.0625rem", fontSize: "1rem", boxShadow: "inset 0 1px 2px #fff6, 0 5px 15px #06505d20" }}
          disabled={loading}
        >
          {t(loading ? "auth:logging_in" : "auth:login")}
        </Button>

        <a
          href={getDocsPageUrl(i18n.language, "guide/faq#default-login")}
          target="_blank"
          rel="noopener noreferrer"
          className="focus-ring inline-flex items-center gap-1 self-center rounded-sm text-center underline-offset-4 hover:underline"
          style={{ color: secondary, fontSize: "0.8125rem" }}
        >
          {t("auth:first_login_help")}
          <ExternalLink className="size-4 shrink-0" aria-hidden />
        </a>
      </form>
    </main>
  );
}
