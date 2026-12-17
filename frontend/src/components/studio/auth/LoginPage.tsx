import { useState, type FormEvent } from "react";
import { ExternalLink, Loader2 } from "lucide-react";
import { useStudioGlassReduced } from "@/studio-glass";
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
  const { t, i18n } = useTranslation(["common", "auth"]);
  const reduced = useStudioGlassReduced("motion");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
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
    <main data-testid="login-page" className="surface-canvas flex h-dvh overflow-y-auto p-4">
      <div className="surface-island m-auto flex w-full max-w-md flex-col gap-7 p-6 sm:p-10">
        <div className="flex flex-col items-center gap-1.5 text-center">
          <h1 className="flex flex-col items-center gap-3 font-editorial text-4xl tracking-tight">
            <img src={reduced ? "/logo-light.svg" : "/logo-animated-light.svg"} alt="" className="size-14 dark:hidden" />
            <img src={reduced ? "/logo.svg" : "/logo-animated.svg"} alt="" className="hidden size-14 dark:block" />
            <span>{BRAND.name}</span>
          </h1>
          <p className="text-sm text-muted-foreground">{t("auth:login_subtitle")}</p>
        </div>

        <form onSubmit={voidPromise(handleSubmit)} className="flex flex-col gap-4">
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
            <Input
              id="login-password"
              type="password"
              className="h-10"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </div>

          {error && (
            <p role="alert" aria-live="polite" className="rounded-xl bg-(--sg-err-soft) p-3 text-sm text-destructive">
              {error}
            </p>
          )}

          <Button type="submit" size="lg" className="mt-1 h-10 rounded-full" disabled={loading}>
            {loading && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {loading ? t("auth:logging_in") : t("auth:login")}
          </Button>
        </form>

        <a
          href={getDocsPageUrl(i18n.language, "guide/faq#default-login")}
          target="_blank"
          rel="noopener noreferrer"
          className="focus-ring -mt-2 inline-flex items-center gap-1 self-center rounded-sm text-center text-xs text-muted-foreground underline-offset-4 transition-colors hover:text-foreground hover:underline"
        >
          {t("auth:first_login_help")}
          <ExternalLink className="size-3" aria-hidden />
        </a>
      </div>
    </main>
  );
}
