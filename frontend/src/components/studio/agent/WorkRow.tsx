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
  beside?: ReactNode;
  trailing?: ReactNode;
  detail?: ReactNode;
  status: WorkStatus | "warning";
  shimmer?: boolean;
  children?: ReactNode;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  onOpen?: () => void;
  testId?: string;
}

export function WorkRow({
  icon: Icon, name, summary, beside, trailing, detail, status, shimmer, children,
  open, onOpenChange, onOpen, testId,
}: WorkRowProps) {
  const [expanded, setExpanded] = useState(false);
  const isOpen = open ?? expanded;
  const tone = status === "error" ? "text-destructive" : status === "warning" ? "text-warn" : undefined;
  const interactive = Boolean(onOpen || children);
  const className = cn(
    "group/work flex w-full min-w-0 flex-col rounded-md px-1 text-left text-xs text-muted-foreground",
    interactive && "cursor-pointer hover:bg-muted/50 focus-visible:outline-2 focus-visible:outline-ring",
  );
  const head = (
    <>
      <span className="flex min-h-[24px] w-full min-w-0 items-center gap-1">
        <Icon aria-hidden className={cn("size-4 shrink-0", tone)} />
        <span className={cn("truncate font-medium", summary && "max-w-2/3 shrink-0", tone ?? "text-subtle-foreground", shimmer && !tone && "sg-live-shimmer")}>
          {name}
        </span>
        {summary && <span className={cn("min-w-0 truncate", shimmer && "sg-live-shimmer")}>{summary}</span>}
        {beside}
        <WorkStatusMark status={status} shimmer={shimmer} />
        {trailing}
        {interactive && (
          <ChevronRight aria-hidden className="size-3.5 shrink-0 opacity-70 transition-transform group-aria-expanded/work:rotate-90" />
        )}
      </span>
      {detail && <span className="block w-full min-w-0 pb-1 pl-5">{detail}</span>}
    </>
  );

  if (onOpen) return <button type="button" data-testid={testId} className={className} onClick={onOpen}>{head}</button>;
  if (!children) return <div data-testid={testId} className={className}>{head}</div>;
  return (
    <Collapsible data-testid={testId} open={isOpen} onOpenChange={onOpenChange ?? setExpanded} className="min-w-0">
      <CollapsibleTrigger className={className}>{head}</CollapsibleTrigger>
      {isOpen && (
        <CollapsibleContent className="sg-agent-fold">
          <div className="min-h-0 overflow-hidden">
            <div className="my-1 ml-3 flex min-w-0 flex-col gap-1 border-l border-border pl-2">
              {children}
            </div>
          </div>
        </CollapsibleContent>
      )}
    </Collapsible>
  );
}

function WorkStatusMark({ status, shimmer }: Pick<WorkRowProps, "status" | "shimmer">) {
  const { t } = useTranslation("dashboard");
  switch (status) {
    case "running":
      return (
        <>
          {!shimmer && <span aria-hidden className="size-1.5 shrink-0 in-data-[sg-motion=full]:animate-breath rounded-full bg-primary" />}
          <span className="sr-only">{t("work_status_running")}</span>
        </>
      );
    case "error":
      return (
        <>
          <CircleAlert aria-hidden className="size-3.5 shrink-0 text-destructive" />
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
