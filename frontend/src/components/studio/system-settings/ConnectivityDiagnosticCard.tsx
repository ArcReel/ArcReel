import { AlertTriangle, CheckCircle2, Loader2, RotateCw } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import type { ConnectivityCheckResult, ConnectivityErrorCode, ConnectivityOperation } from "@/types";

export const CONNECTIVITY_OPERATION_LABEL_KEY: Record<ConnectivityOperation, string> = {
  list_models: "connectivity_op_list_models",
  list_tasks: "connectivity_op_list_tasks",
  query_task: "connectivity_op_query_task",
  account_costs: "connectivity_op_account_costs",
  system_stats: "connectivity_op_system_stats",
};

export const CONNECTIVITY_ERROR_CODE_LABEL_KEY: Record<ConnectivityErrorCode, string> = {
  auth_failed: "connectivity_code_auth_failed",
  permission_denied: "connectivity_code_permission_denied",
  insufficient_balance: "connectivity_code_insufficient_balance",
  rate_limited: "connectivity_code_rate_limited",
  invalid_config: "connectivity_code_invalid_config",
  invalid_endpoint: "connectivity_code_invalid_endpoint",
  network_error: "connectivity_code_network_error",
  timeout: "connectivity_code_timeout",
  unsupported: "connectivity_code_unsupported",
  unknown: "connectivity_code_unknown",
};

interface Props {
  checking?: boolean;
  autoVerifying?: boolean;
  result: ConnectivityCheckResult | null;
  onRetry?: () => void;
  className?: string;
}

export function ConnectivityDiagnosticCard({
  checking = false,
  autoVerifying = false,
  result,
  onRetry,
  className,
}: Props) {
  const { t } = useTranslation(["dashboard", "common"]);

  if (checking) {
    return (
      <div
        role="status"
        aria-live="polite"
        aria-label={t("connectivity_check")}
        className={cn(
          "flex items-center gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground",
          className,
        )}
      >
        <Loader2 aria-hidden className="size-3.5 shrink-0 animate-spin text-primary" />
        <span>{autoVerifying ? t("connectivity_verifying") : t("connectivity_checking")}</span>
      </div>
    );
  }

  if (!result) return null;

  const ok = result.success;
  const statusLabel = ok
    ? t("connectivity_status_ok")
    : result.error_code
      ? t(CONNECTIVITY_ERROR_CODE_LABEL_KEY[result.error_code])
      : t("connectivity_status_failed");
  const operationLabel = result.operation ? t(CONNECTIVITY_OPERATION_LABEL_KEY[result.operation]) : null;

  const showMessage = Boolean(result.message.trim()) && result.message.trim() !== statusLabel;

  return (
    <div
      role="status"
      aria-live="polite"
      aria-label={t("connectivity_check")}
      className={cn(
        "flex flex-col gap-1.5 rounded-md border px-3 py-2 text-xs",
        ok ? "border-good/40 bg-good/5" : "border-warn/40 bg-warn/5",
        className,
      )}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span
          className={cn(
            "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-medium",
            ok ? "border-good/40 bg-good/10 text-good" : "border-warn/40 bg-warn/10 text-warn",
          )}
        >
          {ok ? <CheckCircle2 aria-hidden className="size-3" /> : <AlertTriangle aria-hidden className="size-3" />}
          {statusLabel}
        </span>
        {operationLabel && (
          <span className="text-muted-foreground">
            {t("connectivity_operation_label", { operation: operationLabel })}
          </span>
        )}
        {result.latency_ms !== null && (
          <span className="font-mono text-muted-foreground tabular-nums">
            {t("connectivity_latency_ms", { ms: result.latency_ms })}
          </span>
        )}
        {!ok && onRetry && (
          <Button variant="outline" size="xs" className="ml-auto" onClick={onRetry}>
            <RotateCw aria-hidden data-icon="inline-start" />
            {t("common:retry")}
          </Button>
        )}
      </div>
      {showMessage && (
        <p className={cn("min-w-0 wrap-break-word", ok ? "text-subtle-foreground" : "text-foreground")}>
          {result.message}
        </p>
      )}
    </div>
  );
}
