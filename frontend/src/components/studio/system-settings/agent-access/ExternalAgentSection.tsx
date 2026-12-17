import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { scrollIntoViewUntilSettled } from "@/utils/scroll-into-view";
import { Check, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { AccessTokensSection, useAccessTokens } from "./AccessTokensSection";
import { CopyableValue } from "./CopyableValue";

const MCP_ENDPOINT = `${window.location.origin}/mcp`;
const INSTALL_COMMAND = "npx skills add ArcReel/skills";
const SETUP_SKILL = "setup-arcreel-skills";
const INSTALL_GUIDE_URL = `${window.location.origin}/agent-installation-guide.md`;

export function ExternalAgentSection({ focusTokens }: { focusTokens: boolean }) {
  const { t } = useTranslation("dashboard");
  const [mode, setMode] = useState<"auto" | "manual">("auto");
  const access = useAccessTokens();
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
          {mode === "auto" ? <>
            <Step index={1} title={t("ext_agent_token_title")} description={t("ext_agent_token_desc")}>
              {access.load.status === "loading" && <span className="text-sm text-muted-foreground">{t("common:loading")}</span>}
              {access.load.status === "ready" && (
                <div className="flex flex-wrap items-center gap-3">
                  {access.active > 0 && <span role="status" className="flex items-center gap-1.5 text-sm text-good">
                    <Check className="size-4" aria-hidden />{t("ext_agent_active", { total: access.active })}
                  </span>}
                  <Button size="sm" variant={access.active ? "outline" : "default"} onClick={access.openCreate}>
                    <Plus aria-hidden />{t(access.active ? "ext_agent_new_token" : "access_token_create")}
                  </Button>
                </div>
              )}
            </Step>
            <Step index={2} title={t("ext_agent_prompt_title")} description={t("ext_agent_prompt_desc")}>
              <CopyableValue value={t("ext_agent_prompt", { guideUrl: INSTALL_GUIDE_URL })}
                copyLabel={t("ext_agent_copy_prompt")} multiline />
            </Step>
          </> : <>
            <Step index={1} title={t("ext_agent_step_skills_title")} description={t("ext_agent_step_skills_desc")}>
              <CopyableValue value={INSTALL_COMMAND} copyLabel={t("ext_agent_copy_install_command")} />
            </Step>
            <Step index={2} title={t("ext_agent_step_mcp_title")} description={t("ext_agent_step_mcp_desc")}>
              <CopyableValue value={MCP_ENDPOINT} copyLabel={t("ext_agent_copy_mcp_endpoint")} />
              <CopyableValue className="sm:flex-row sm:items-center" label={t("ext_agent_setup_skill")}
                value={SETUP_SKILL} copyLabel={t("ext_agent_copy_setup_skill")} />
            </Step>
          </>}
        </ol>
      </div>
      <div ref={tokens} tabIndex={-1} role="region" aria-label={t("settings_access_tokens")}><AccessTokensSection access={access} /></div>
    </div>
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
  description: string;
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
          <p className="text-sm text-muted-foreground">{description}</p>
        </div>
        {children}
      </div>
    </li>
  );
}
