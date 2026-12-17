import { useEffect, useId, useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { scrollIntoViewUntilSettled } from "@/utils/scroll-into-view";
import { AccessTokensSection } from "./AccessTokensSection";
import { CopyableValue } from "./CopyableValue";

const MCP_ENDPOINT = `${window.location.origin}/mcp`;
const INSTALL_COMMAND = "npx skills add ArcReel/skills";
const SETUP_SKILL = "setup-arcreel-skills";
const INSTALL_GUIDE_URL = `${window.location.origin}/agent-installation-guide.md`;

export function ExternalAgentSection({ focusTokens }: { focusTokens: boolean }) {
  const { t } = useTranslation("dashboard");
  const tokens = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!focusTokens || !tokens.current) return;
    tokens.current.focus({ preventScroll: true });
    return scrollIntoViewUntilSettled(tokens.current, { block: "start" }, "blur");
  }, [focusTokens]);
  const stepsLabelId = useId();
  const agentPrompt = t("ext_agent_prompt", { guideUrl: INSTALL_GUIDE_URL });

  return (
    <div className="flex flex-col gap-8">
      <div className="flex flex-col gap-1">
        <h2 className="text-xl font-semibold tracking-tight">{t("settings_external_agent")}</h2>
        <p className="max-w-[40em] text-sm text-muted-foreground">{t("ext_agent_desc")}</p>
      </div>

      <section className="flex flex-col gap-3">
        <div className="flex flex-col gap-1">
          <h3 className="text-sm font-medium">{t("ext_agent_prompt_title")}</h3>
          <p className="max-w-[40em] text-sm text-muted-foreground">{t("ext_agent_prompt_desc")}</p>
        </div>
        <CopyableValue value={agentPrompt} copyLabel={t("ext_agent_copy_prompt")} multiline />
      </section>

      <section aria-labelledby={stepsLabelId} className="flex flex-col gap-3">
        <h3 id={stepsLabelId} className="sr-only">
          {t("ext_agent_steps")}
        </h3>
        <ol className="flex flex-col divide-y divide-border surface-raised ring-1 ring-border/60">
          <Step index={1} title={t("ext_agent_step_skills_title")} description={t("ext_agent_step_skills_desc")}>
            <CopyableValue
              label={t("ext_agent_install_command")}
              value={INSTALL_COMMAND}
              copyLabel={t("ext_agent_copy_install_command")}
            />
          </Step>
          <Step index={2} title={t("ext_agent_step_mcp_title")} description={t("ext_agent_step_mcp_desc")}>
            <CopyableValue
              label={t("ext_agent_setup_skill")}
              value={SETUP_SKILL}
              copyLabel={t("ext_agent_copy_setup_skill")}
            />
            <CopyableValue
              label={t("ext_agent_mcp_endpoint")}
              value={MCP_ENDPOINT}
              copyLabel={t("ext_agent_copy_mcp_endpoint")}
            />
          </Step>
        </ol>
      </section>

      <div ref={tokens} tabIndex={-1}><AccessTokensSection /></div>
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
          <h4 className="text-sm font-medium">{title}</h4>
          <p className="text-sm text-muted-foreground">{description}</p>
        </div>
        {children}
      </div>
    </li>
  );
}
