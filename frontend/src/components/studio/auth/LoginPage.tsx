import { useState, type FormEvent } from "react";
import { ExternalLink, Eye, EyeOff, Loader2, Moon, Sun } from "lucide-react";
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
import { Label } from "@/components/ui/label";

export function LoginPage() {
  const { t, i18n } = useTranslation(["common", "auth", "dashboard"]);
  const reduced = useStudioGlassReduced("motion");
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

  return (
    <main data-testid="login-page" className="surface-canvas relative flex min-h-dvh items-center justify-center overflow-y-auto p-4 sm:p-6">
      <Button
        type="button"
        variant="ghost"
        size="icon"
        className="absolute top-2 right-3 z-10 rounded-full text-muted-foreground"
        aria-label={t("dashboard:settings_theme")}
        onClick={() => setThemePreference(document.documentElement.classList.contains("dark") ? "light" : "dark")}
      >
        <Moon className="dark:hidden" aria-hidden />
        <Sun className="hidden dark:block" aria-hidden />
      </Button>

      <div className="surface-island my-6 grid w-full max-w-[880px] overflow-hidden md:grid-cols-[1.08fr_1fr]">
        <div className="m-2 flex flex-col items-center justify-center gap-6 overflow-hidden rounded-xl bg-muted/45 p-8 text-center ring-1 ring-border/50 sm:p-10 dark:bg-muted/30">
          <div className="relative size-[128px] sm:size-[160px]">
            <div className="absolute inset-0 rounded-full bg-primary/12 blur-3xl" />
            <img src={reduced ? "/logo-light.svg" : "/logo-animated-light.svg"} alt="" className="relative size-full dark:hidden" />
            <img src={reduced ? "/logo.svg" : "/logo-animated.svg"} alt="" className="relative hidden size-full dark:block" />
          </div>
          <div className="space-y-1.5">
            <div className="font-editorial text-3xl font-semibold tracking-tight text-foreground sm:text-4xl">{BRAND.name}</div>
            <p className="text-sm text-muted-foreground">{t("auth:login_brand_tagline")}</p>
          </div>
        </div>

        <form onSubmit={voidPromise(handleSubmit)} className="flex flex-col justify-center gap-6 p-6 sm:p-10">
          <div className="space-y-1.5">
            <h1 className="text-2xl font-semibold tracking-tight">{t("auth:login")}</h1>
            <p className="text-sm text-muted-foreground">{t("auth:login_subtitle")}</p>
          </div>

          <div className="flex flex-col gap-2">
            <Label htmlFor="login-username">{t("auth:username")}</Label>
            <Input
              id="login-username"
              type="text"
              className="h-10"
              autoComplete="username"
              spellCheck={false}
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              ref={usernameRef}
              required
            />
          </div>

          <div className="flex flex-col gap-2">
            <Label htmlFor="login-password">{t("auth:password")}</Label>
            <div className="relative">
              <Input
                id="login-password"
                type={visible ? "text" : "password"}
                className="h-10 pr-12"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
              />
              <Button
                type="button"
                variant="ghost"
                size="icon"
                className="absolute top-1 right-1 text-muted-foreground"
                aria-label={t(visible ? "hide" : "show")}
                aria-controls="login-password"
                onClick={() => setVisible(!visible)}
              >
                {visible ? <EyeOff aria-hidden /> : <Eye aria-hidden />}
              </Button>
            </div>
          </div>

          {error && (
            <p role="alert" aria-live="polite" className="rounded-xl bg-(--sg-err-soft) p-3 text-sm text-destructive">
              {error}
            </p>
          )}

          <Button type="submit" size="lg" className="mt-1 h-10 w-full rounded-full sg-press" disabled={loading}>
            {loading && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {t("auth:login")}
          </Button>

          <a
            href={getDocsPageUrl(i18n.language, "guide/faq#default-login")}
            target="_blank"
            rel="noopener noreferrer"
            className="focus-ring -mt-2 inline-flex items-center gap-1 self-center rounded-sm text-center text-xs text-muted-foreground underline-offset-4 transition-colors hover:text-foreground hover:underline"
          >
            {t("auth:first_login_help")}
            <ExternalLink className="size-3" aria-hidden />
          </a>
        </form>
      </div>
    </main>
  );
}
