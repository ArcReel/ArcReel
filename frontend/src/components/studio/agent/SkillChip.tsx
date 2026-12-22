import { useTranslation } from "react-i18next";
import { useAssistantStore } from "@/stores/assistant-store";
import { WorkDetail, WorkRow, useSessionDone } from "./WorkRow";
import { SKILL_ICON } from "./model/work-label";


interface SkillChipProps {
  name?: string;
  args?: string;
  pending?: boolean;
  failed?: boolean;
  result?: string;
}

export function SkillChip({ name, args, pending = false, failed = false, result }: SkillChipProps) {
  const { t } = useTranslation("dashboard");
  const scope = useAssistantStore(s => s.skills.find(skill => skill.name === name)?.scope);
  const label = scope && scope !== "builtin" && scope !== "user" ? t(`skills_scope_${scope}`) : "";
  const sessionDone = useSessionDone();
  const status = failed ? "error" : !pending ? "ok" : sessionDone ? "stopped" : "running";
  const input = args?.trim() ? args : "";
  const output = result?.trim() ? result : "";

  return (
    <WorkRow icon={SKILL_ICON} name={`/${name || t("skill_chip_unknown")}`} summary={[label, args].filter(Boolean).join(" · ")} status={status}>
      {(input || output) && (
        <>
          {input && <WorkDetail label={t("tool_call_input_label")} text={input} />}
          {output && <WorkDetail label={t("tool_call_result_label")} text={output} error={status === "error"} />}
        </>
      )}
    </WorkRow>
  );
}
