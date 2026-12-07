import { CheckCircle, KeyRound, Loader2, Pencil, PlayCircle, Trash2, UserCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { TruncatedText } from "@/components/shared/TruncatedText";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { CatalogEntryHit } from "@/types";
import type { AgentConnection, AgentConnectionTier, TestConnectionResponse } from "@/types/agent-connection";

import { CredentialTierPricing } from "./CredentialTierPricing";
import { PresetIcon } from "./PresetIcon";
import { TestResultPanel } from "./TestResultPanel";

interface Props {
  credentials: AgentConnection[];
  busyId?: number | null;
  testedId?: number | null;
  testResult?: TestConnectionResponse | null;
  onActivate: (id: number) => void;
  onTest: (id: number) => void;
  onEdit: (conn: AgentConnection) => void;
  onDelete: (conn: AgentConnection) => void;
  tierBusyIds?: ReadonlySet<number>;
  onBindTier: (id: number, tier: AgentConnectionTier, entry: CatalogEntryHit) => void;
  onUnbindTier: (id: number, tier: AgentConnectionTier) => void;
}

const NO_BUSY_IDS: ReadonlySet<number> = new Set();

export function CredentialList({
  credentials,
  busyId = null,
  testedId = null,
  testResult = null,
  onActivate,
  onTest,
  onEdit,
  onDelete,
  tierBusyIds = NO_BUSY_IDS,
  onBindTier,
  onUnbindTier,
}: Props) {
  const { t } = useTranslation("dashboard");

  if (credentials.length === 0) {
    return (
      <p className="rounded-lg border border-dashed border-border px-4 py-8 text-center text-sm text-muted-foreground">
        {t("cred_list_empty")}
      </p>
    );
  }

  return (
    <ul className="flex flex-col gap-3">
      {credentials.map((c) => {
        const busy = busyId === c.id;
        const isSubscription = c.auth_mode === "subscription";
        return (
          <li
            key={c.id}
            aria-label={c.display_name}
            className={cn(
              "flex flex-col gap-3 rounded-lg border bg-card p-4",
              c.is_active ? "border-primary/50" : "border-border",
            )}
          >
            <div className="flex items-start gap-3">
              <PresetIcon iconKey={c.icon_key} size={28} />
              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <TruncatedText text={c.display_name} className="text-sm font-medium" />
                  {c.is_active && (
                    <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-primary/15 px-1.5 py-0.5 text-xs text-primary">
                      <CheckCircle aria-hidden className="size-3" />
                      {t("is_active")}
                    </span>
                  )}
                  <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">
                    {isSubscription ? (
                      <UserCheck aria-hidden className="size-3" />
                    ) : (
                      <KeyRound aria-hidden className="size-3" />
                    )}
                    {t(isSubscription ? "agent_auth_mode_subscription" : "agent_auth_mode_api_key")}
                  </span>
                  <span className="inline-flex shrink-0 items-center rounded-md bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">
                    {t(
                      c.billing_mode === "subscription"
                        ? "agent_billing_mode_subscription"
                        : "agent_billing_mode_metered",
                    )}
                  </span>
                </div>
                {isSubscription ? (
                  <TruncatedText
                    text={
                      [
                        c.account_label,
                        c.plan_tier,
                        !c.account_label && c.cli_path
                          ? [c.cli_path, ...(c.cli_args ?? [])].join(" ")
                          : null,
                      ]
                        .filter(Boolean)
                        .join(" · ") || c.engine_kind
                    }
                    className="text-xs text-muted-foreground"
                  />
                ) : (
                  <TruncatedText text={c.base_url ?? ""} className="font-mono text-xs text-muted-foreground" />
                )}
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <Button variant="outline" size="sm" onClick={() => onTest(c.id)} disabled={busy} aria-busy={busy}>
                  {busy ? (
                    <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
                  ) : (
                    <PlayCircle aria-hidden data-icon="inline-start" />
                  )}
                  {busy ? t("cred_testing") : t("cred_test_label")}
                </Button>
                {!c.is_active && (
                  <Button variant="outline" size="sm" onClick={() => onActivate(c.id)} disabled={busy}>
                    {t("cred_activate_label")}
                  </Button>
                )}
                <Button variant="ghost" size="icon-sm" onClick={() => onEdit(c)} aria-label={t("cred_edit_label")}>
                  <Pencil aria-hidden />
                </Button>
                {c.is_active ? (
                  <span className="inline-flex cursor-not-allowed opacity-50">
                    <Tooltip>
                      <TooltipTrigger
                        render={
                          <Button
                            variant="ghost"
                            size="icon-sm"
                            disabled
                            focusableWhenDisabled
                            aria-label={t("cred_delete_label")}
                            aria-describedby={`cred-delete-blocked-${c.id}`}
                          />
                        }
                      >
                        <Trash2 aria-hidden />
                      </TooltipTrigger>
                      <TooltipContent>{t("cred_delete_active_blocked")}</TooltipContent>
                    </Tooltip>
                    <span id={`cred-delete-blocked-${c.id}`} className="sr-only">
                      {t("cred_delete_active_blocked")}
                    </span>
                  </span>
                ) : (
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    onClick={() => onDelete(c)}
                    disabled={busy}
                    aria-label={t("cred_delete_label")}
                  >
                    <Trash2 aria-hidden />
                  </Button>
                )}
              </div>
            </div>
            {!isSubscription && (
              <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 border-t border-border pt-3 text-xs @md/page:grid-cols-[auto_minmax(0,1fr)_auto_minmax(0,1fr)]">
                <dt className="text-muted-foreground">{t("agent_auth_mode_api_key")}</dt>
                <dd className="min-w-0">
                  <TruncatedText text={c.api_key_masked ?? "—"} className="font-mono" />
                </dd>
                <dt className="text-muted-foreground">{t("cred_multiplier_label")}</dt>
                <dd className="tabular-nums">×{c.multiplier}</dd>
              </dl>
            )}
            {c.billing_mode === "metered" && (
              <CredentialTierPricing
                tiers={c.tiers}
                busy={tierBusyIds.has(c.id)}
                onBind={(tier, entry) => onBindTier(c.id, tier, entry)}
                onUnbind={(tier) => onUnbindTier(c.id, tier)}
              />
            )}
            {testedId === c.id && testResult && <TestResultPanel result={testResult} />}
          </li>
        );
      })}
    </ul>
  );
}
