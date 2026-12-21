import { useDesktopHost } from "@/desktop/host";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { scrollIntoViewUntilSettled } from "@/utils/scroll-into-view";
import { Check, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { AccessTokensSection, useAccessTokens } from "./AccessTokensSection";
import { CopyableValue } from "./CopyableValue";

export function ExternalAgentSection({ focusTokens }: { focusTokens: boolean }) {
  const { t } = useTranslation("dashboard");
  const desktop = useDesktopHost();
  const baseOrigin = desktop?.capabilities.externalAgentLoopback && desktop.target.loopbackUrl
    ? desktop.target.loopbackUrl : window.location.origin;
  const MCP_ENDPOINT = `${baseOrigin}/mcp`;
  const INSTALL_GUIDE_URL = `${baseOrigin}/agent-installation-guide.md`;
  const [mode, setMode] = useState<"auto" | "manual">("auto");
  const [fresh, setFresh] = useState<{ id: number; key: string }>();
  const access = useAccessTokens(
    (id, key) => setFresh(key ? { id, key } : undefined),
    (id) => setFresh((current) => current?.id === id ? undefined : current),
  );
  const tokens = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!focusTokens || !tokens.current) return;
    tokens.current.focus({ preventScroll: true });
    return scrollIntoViewUntilSettled(tokens.current, { block: "start" }, "blur");
  }, [focusTokens]);

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-1">
        <h2 className="text-xl font-semibold tracking-tight">{t("settings_external_agent")}</h2>
        <p className="text-sm text-muted-foreground">{t("ext_agent_desc")}</p>
      </div>
      <div className="flex flex-col gap-3">
        <div className="overflow-x-auto">
          <SegmentedControl label={t("agent_auth_mode_label")} value={mode} onChange={setMode} options={[
            { value: "auto", label: t("ext_agent_auto") },
            { value: "manual", label: t("ext_agent_manual") },
          ] as const} />
        </div>
        <ol key={mode} aria-label={t("ext_agent_steps")}
          className="sg-settings-enter surface-raised flex flex-col divide-y divide-border ring-1 ring-border/60">
          <Step index={1} title={t(mode === "auto" ? "ext_agent_token_title" : "ext_agent_endpoint_title")}
            description={t("ext_agent_token_desc")}>
            {access.load.status === "loading" && <span className="text-sm text-muted-foreground">{t("common:loading")}</span>}
            {access.load.status === "ready" && (
              <div className="flex flex-wrap items-center gap-3">
                {access.active > 0 && <span role="status" className="flex items-center gap-1.5 rounded-full bg-good/10 px-2 py-1 text-sm text-good">
                  <Check className="size-4" aria-hidden />{t("ext_agent_active", { total: access.active })}
                </span>}
                <Button size="sm" variant={access.active ? "outline" : "default"} onClick={access.openCreate}>
                  <Plus aria-hidden />{t(access.active ? "ext_agent_new_token" : "access_token_create")}
                </Button>
              </div>
            )}
            {mode === "manual" && (
              <CopyableValue value={MCP_ENDPOINT} copyLabel={t("ext_agent_copy_mcp_endpoint")} />
            )}
          </Step>
          {mode === "auto" ? (
            <Step index={2} title={t("ext_agent_prompt_title")} description={t("ext_agent_prompt_desc")}>
              <CopyableValue value={t("ext_agent_prompt", { guideUrl: INSTALL_GUIDE_URL })}
                copyLabel={t("ext_agent_copy_prompt")} multiline />
            </Step>
          ) : <ManualSetup endpoint={MCP_ENDPOINT} secret={fresh?.key} clear={() => setFresh(undefined)} />}
        </ol>
      </div>
      <div ref={tokens} tabIndex={-1} role="region" aria-label={t("settings_access_tokens")}><AccessTokensSection access={access} /></div>
    </div>
  );
}

function mcpJson(endpoint: string, includeType: boolean) {
  return JSON.stringify({
    mcpServers: {
      arcreel: {
        type: includeType ? "http" : undefined,
        url: endpoint,
        headers: { Authorization: "Bearer <YOUR_ARC_TOKEN>" },
      },
    },
  }, null, 2);
}

const makeSnippets = (MCP_ENDPOINT: string) => ({
  claude: `claude mcp add --transport http arcreel ${MCP_ENDPOINT} --header "Authorization: Bearer <YOUR_ARC_TOKEN>"`,
  codex: `[mcp_servers.arcreel]
url = "${MCP_ENDPOINT}"
`,
  cursor: mcpJson(MCP_ENDPOINT, false),
  json: mcpJson(MCP_ENDPOINT, true),
});

function ManualSetup({ endpoint, secret, clear }: { endpoint: string; secret?: string; clear: () => void }) {
  const { t } = useTranslation("dashboard");
  const snippets = makeSnippets(endpoint);
  const [client, setClient] = useState<keyof typeof snippets>("claude");
  const value = client === "codex"
    ? snippets.codex + (secret ? `http_headers = { Authorization = "Bearer ${secret}" }` : 'bearer_token_env_var = "ARCREEL_API_KEY"')
    : secret ? snippets[client].replace("<YOUR_ARC_TOKEN>", secret) : snippets[client];
  return (
    <Step index={2} title={t("ext_agent_step_mcp_title")}>
      <div className="overflow-x-auto">
        <SegmentedControl label={t("ext_agent_client")} value={client} onChange={setClient} options={[
          { value: "claude", label: "Claude Code" },
          { value: "codex", label: "Codex" },
          { value: "cursor", label: "Cursor" },
          { value: "json", label: t("ext_agent_generic_json") },
        ] as const} />
      </div>
      {secret ? (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          {t("ext_agent_filled")}
          <Button size="sm" variant="link" onClick={clear}>{t("ext_agent_hide")}</Button>
        </div>
      ) : client !== "codex" && <p className="text-xs text-muted-foreground">{t("ext_agent_replace")}</p>}
      <CopyableValue key={client + !!secret}
        label={client === "codex" && !secret ? t("ext_agent_codex_env") : t(`ext_agent_hint_${client}`)} value={value}
        copyLabel={t("ext_agent_copy_config")} multiline />
    </Step>
  );
}

function Step({
  index,
  title,
  description,
  children,
}: {
  index: number;
  title: string;
  description?: string;
  children: ReactNode;
}) {
  return (
    <li className="flex gap-4 p-4">
      <span
        aria-hidden
        className="grid size-6 shrink-0 place-items-center rounded-full border border-primary/40 bg-primary/10 text-xs font-medium text-primary tabular-nums"
      >
        {index}
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-3">
        <div className="flex flex-col gap-1">
          <h3 className="text-sm font-medium">{title}</h3>
          {description && <p className="text-sm text-muted-foreground">{description}</p>}
        </div>
        {children}
      </div>
    </li>
  );
}
