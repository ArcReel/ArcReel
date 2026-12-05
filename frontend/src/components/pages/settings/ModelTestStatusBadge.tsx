import { AlertTriangle, Ban, CheckCircle2, Clock, Loader2, Square } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { CONNECTIVITY_ERROR_CODE_LABEL_KEY } from "./ConnectivityDiagnosticCard";
import type { ModelTestRowState } from "./useModelConnectionTests";

interface Props {
  state: ModelTestRowState | undefined;
  className?: string;
}

export function ModelTestStatusBadge({ state, className }: Props) {
  const { t } = useTranslation(["dashboard", "common"]);

  if (!state || state.status === "idle") return null;

  if (state.status === "queued" || state.status === "running") {
    return (
      <div
        role="status"
        aria-live="polite"
        className={cn(
          "flex flex-wrap items-center gap-x-2 gap-y-1 rounded-md border border-border bg-muted/40 px-2.5 py-1.5 text-xs text-muted-foreground",
          className,
        )}
      >
        {state.status === "running" ? (
          <Loader2 aria-hidden className="size-3 shrink-0 animate-spin text-primary" />
        ) : (
          <Clock aria-hidden className="size-3 shrink-0" />
        )}
        <span>{state.status === "running" ? t("pm_test_status_running") : t("pm_test_status_queued")}</span>
      </div>
    );
  }

  const isOk = state.status === "succeeded";
  const isNeutral = state.status === "cancelled" || state.status === "unsupported";
  const statusLabel = (() => {
    if (isOk) return t("connectivity_status_ok");
    if (state.status === "busy") return t("pm_test_status_busy");
    if (state.status === "cancelled") return t("pm_test_status_cancelled");
    if (state.status === "unsupported") return t("connectivity_code_unsupported");
    if (state.errorCode) return t(CONNECTIVITY_ERROR_CODE_LABEL_KEY[state.errorCode]);
    return t("connectivity_status_failed");
  })();

  const defaultMessage = state.status === "busy" ? t("pm_test_busy_hint") : null;
  const displayMessage = (state.message ?? defaultMessage)?.trim() || "";
  const showMessage = Boolean(displayMessage) && displayMessage !== statusLabel;

  return (
    <div
      role="status"
      aria-live="polite"
      className={cn(
        "flex flex-col gap-1 rounded-md border px-2.5 py-1.5 text-xs",
        isOk
          ? "border-good/40 bg-good/5"
          : isNeutral
            ? "border-border bg-muted/40"
            : "border-warn/40 bg-warn/5",
        className,
      )}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span
          className={cn(
            "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-medium",
            isOk
              ? "border-good/40 bg-good/10 text-good"
              : isNeutral
                ? "border-border bg-muted text-subtle-foreground"
                : "border-warn/40 bg-warn/10 text-warn",
          )}
        >
          {isOk ? (
            <CheckCircle2 aria-hidden className="size-3" />
          ) : state.status === "cancelled" ? (
            <Square aria-hidden className="size-3" />
          ) : state.status === "unsupported" ? (
            <Ban aria-hidden className="size-3" />
          ) : (
            <AlertTriangle aria-hidden className="size-3" />
          )}
          {statusLabel}
        </span>
        {state.latencyMs !== null && (
          <span className="font-mono text-muted-foreground tabular-nums">
            {t("connectivity_latency_ms", { ms: state.latencyMs })}
          </span>
        )}
      </div>
      {showMessage && (
        <p className={cn("min-w-0 wrap-break-word", isOk ? "text-subtle-foreground" : "text-foreground")}>
          {displayMessage}
        </p>
      )}
    </div>
  );
}
