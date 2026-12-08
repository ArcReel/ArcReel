import { CheckCircle, Loader2, Pencil, PlayCircle, Terminal, Trash2, UserCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { TruncatedText } from "@/components/shared/TruncatedText";
import { Button } from "@/components/ui/button";
import type { AgentConnection, TestConnectionResponse } from "@/types/agent/agent-connection";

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
}

function directEngineBadge(conn: AgentConnection, t: (key: string) => string): string {
  if (conn.engine_kind === "claude_code") return t("agent_engine_name_claude_code");
  if (conn.engine_kind === "codex") return t("agent_engine_name_codex");
  if (conn.engine_kind === "acp") {
    return conn.preset_id === "antigravity"
      ? t("agent_engine_antigravity_option")
      : t("agent_engine_acp_local_option");
  }
  return conn.engine_kind;
}

export function CredentialList({
  credentials,
  busyId = null,
  testedId = null,
  testResult = null,
  onActivate,
  onTest,
  onEdit,
  onDelete,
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
        const isLocalAcp = c.auth_mode === "local_acp";
        const Icon = isLocalAcp ? Terminal : UserCheck;
        const subtitle = isLocalAcp
          ? [c.cli_path ? [c.cli_path, ...(c.cli_args ?? [])].join(" ") : null, c.model]
              .filter(Boolean)
              .join(" · ") || directEngineBadge(c, t)
          : [c.account_label, c.plan_tier, c.model].filter(Boolean).join(" · ") || directEngineBadge(c, t);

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
              <span
                aria-hidden
                className="flex size-8 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground"
              >
                <Icon className="size-4" />
              </span>
              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <TruncatedText text={c.display_name} className="text-sm font-medium" />
                  {c.is_active && (
                    <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-primary/15 px-1.5 py-0.5 text-xs text-primary">
                      <CheckCircle aria-hidden className="size-3" />
                      {t("is_active")}
                    </span>
                  )}
                  <span className="inline-flex shrink-0 items-center rounded-md bg-muted px-1.5 py-0.5 text-xs text-foreground">
                    {directEngineBadge(c, t)}
                  </span>
                  <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">
                    {t(isLocalAcp ? "agent_auth_mode_local_acp" : "agent_auth_mode_oauth")}
                  </span>
                </div>
                <TruncatedText
                  text={subtitle}
                  className={cn("text-xs text-muted-foreground", isLocalAcp && "font-mono")}
                />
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
                <Button
                  variant="ghost"
                  size="icon-sm"
                  onClick={() => onDelete(c)}
                  disabled={busy}
                  aria-label={t("cred_delete_label")}
                >
                  <Trash2 aria-hidden />
                </Button>
              </div>
            </div>
            {testedId === c.id && testResult && <TestResultPanel result={testResult} />}
          </li>
        );
      })}
    </ul>
  );
}
