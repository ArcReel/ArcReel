import { useMemo, useState, type ReactNode } from "react";
import { ChevronRight, CircleAlert, type LucideIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { useAssistantStore } from "@/stores/assistant-store";
import { useItemLocations } from "@/stores/item-locations-store";
import { useProjectsStore } from "@/stores/projects-store";
import { findEpisodeItem } from "@/utils/episode-item";
import { TERMINAL_SESSION_STATUSES } from "./model/utils";
import { extractToolItemIds, toolLabel, type EpisodeRefs, type WorkLabel, type WorkStatus } from "./model/work-label";


const NO_EPISODES: EpisodeRefs = [];

export function useSessionDone(): boolean {
  const sessionStatus = useAssistantStore((s) => s.sessionStatus);
  return sessionStatus != null && TERMINAL_SESSION_STATUSES.has(sessionStatus);
}

export function useToolLabel(name: string, input: Record<string, unknown> | undefined): WorkLabel {
  const { t } = useTranslation("dashboard");
  const projectName = useProjectsStore((s) => s.currentProjectName);
  const episodes = useProjectsStore((s) => s.currentProjectData?.episodes) ?? NO_EPISODES;
  const scripts = useProjectsStore((s) => s.currentScripts);
  const unresolvedIds = useMemo(
    () => extractToolItemIds(name, input).filter((id) => !findEpisodeItem(scripts, id)),
    [name, input, scripts],
  );
  const locations = useItemLocations(projectName, unresolvedIds);
  return useMemo(
    () => toolLabel(name, input, t, episodes, scripts, locations),
    [name, input, t, episodes, scripts, locations],
  );
}

interface WorkRowProps {
  icon: LucideIcon;
  name: string;
  summary?: string;
  detail?: ReactNode;
  status: WorkStatus;
  children?: ReactNode;
  /** 提供时整行是进入详情的按钮（新工作台的只读子会话），不再原地展开。 */
  onOpen?: () => void;
}

export function WorkRow({ icon: Icon, name, summary, detail, status, children, onOpen }: WorkRowProps) {
  const failed = status === "error";
  const iconSize = children ? undefined : "size-3 shrink-0";
  const head = (
    <>
      <Icon data-icon="inline-start" aria-hidden className={cn(iconSize, failed && "text-destructive")} />
      <span className={cn("max-w-2/3 shrink-0 truncate", failed ? "text-destructive" : "text-subtle-foreground")}>
        {name}
      </span>
      {summary && <span className="min-w-0 truncate font-normal">{summary}</span>}
      <WorkStatusMark status={status} iconSize={iconSize} />
    </>
  );

  if (onOpen) {
    return (
      <Button variant="ghost" size="xs" className="h-auto max-w-full flex-col items-start gap-0 self-start py-0.5 text-muted-foreground" onClick={onOpen}>
        <span className="flex max-w-full items-center gap-1">
          {head}
          <ChevronRight data-icon="inline-end" aria-hidden />
        </span>
        {detail}
      </Button>
    );
  }

  if (!children) {
    return (
      <div className="flex h-6 max-w-full min-w-0 items-center gap-1 text-xs font-medium text-muted-foreground">
        {head}
      </div>
    );
  }

  return (
    <Collapsible render={<div className="min-w-0 text-muted-foreground" />}>
      <CollapsibleTrigger render={<Button variant="ghost" size="xs" className="-ml-2 max-w-full" />}>
        {head}
        <ChevronRight data-icon="inline-end" aria-hidden className="transition-transform group-aria-expanded/button:rotate-90" />
      </CollapsibleTrigger>
      <CollapsibleContent>
        <div className="mt-1 mb-1.5 ml-1.5 flex max-w-[40em] min-w-0 flex-col gap-2 border-l border-border pl-3">
          {children}
        </div>
      </CollapsibleContent>
    </Collapsible>
  );
}

function WorkStatusMark({ status, iconSize }: { status: WorkStatus; iconSize?: string }) {
  const { t } = useTranslation("dashboard");
  switch (status) {
    case "running":
      return (
        <>
          <span aria-hidden className="size-1.5 shrink-0 animate-breath rounded-full bg-primary" />
          <span className="sr-only">{t("work_status_running")}</span>
        </>
      );
    case "error":
      return (
        <>
          <CircleAlert aria-hidden className={cn(iconSize, "text-destructive")} />
          <span className="sr-only">{t("work_status_failed")}</span>
        </>
      );
    case "stopped":
      return <span className="shrink-0 font-normal">{t("work_status_stopped")}</span>;
    default:
      return null;
  }
}

const MAX_COLLAPSED_LINES = 10;
const MAX_COLLAPSED_CHARS = 800;

function collapsedText(text: string): string | null {
  const lines = text.split("\n");
  let head = lines.length > MAX_COLLAPSED_LINES ? lines.slice(0, MAX_COLLAPSED_LINES).join("\n") : text;
  if (head.length > MAX_COLLAPSED_CHARS) head = head.slice(0, MAX_COLLAPSED_CHARS);
  return head === text ? null : `${head.trimEnd()}…`;
}

export function WorkDetail({ label, text, error = false }: { label: string; text: string; error?: boolean }) {
  const { t } = useTranslation("dashboard");
  const [showAll, setShowAll] = useState(false);
  const collapsed = useMemo(() => collapsedText(text), [text]);

  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <p className="text-xs text-muted-foreground">{label}</p>
      <pre
        className={cn(
          "font-mono text-xs/relaxed break-all whitespace-pre-wrap",
          error ? "text-destructive" : "text-subtle-foreground",
        )}
      >
        {collapsed && !showAll ? collapsed : text}
      </pre>
      {collapsed && (
        <div>
          <Button variant="ghost" size="xs" className="-ml-2" onClick={() => setShowAll((value) => !value)}>
            {showAll ? t("work_show_less") : t("work_show_all")}
          </Button>
        </div>
      )}
    </div>
  );
}

export function WorkDetails({ input, output, error }: { input: string; output: string; error: boolean }) {
  const { t } = useTranslation("dashboard");
  return <>
    {input && <WorkDetail label={t("tool_call_input_label")} text={input} />}
    {output && <WorkDetail label={t("tool_call_result_label")} text={output} error={error} />}
  </>;
}
