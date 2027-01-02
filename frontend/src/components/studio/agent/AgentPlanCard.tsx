import { useMemo, useState } from "react";
import { Check, ChevronDown, Circle, ListChecks, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { useAssistantStore } from "@/stores/assistant-store";
import type { TodoItem } from "@/types";
import { latestSessionPlan } from "./model/timeline-rows";
import { isPlanBlock } from "./model/work-label";

export function AgentPlanCard({ hidden }: { hidden: boolean }) {
  const turns = useAssistantStore(s => s.turns);
  const draft = useAssistantStore(s => s.draftTurn?.content.some(isPlanBlock) ? s.draftTurn : null);
  const plan = useMemo(() => latestSessionPlan(turns, draft), [turns, draft]);
  const [dismissed, setDismissed] = useState<string | null>(null);
  if (hidden || !plan?.todos.length || plan.key === dismissed) return null;
  return <PlanStrip todos={plan.todos} className="mx-3 mb-1.5 shrink-0" onDismiss={() => setDismissed(plan.key)} />;
}

export function PlanStrip({ todos, onDismiss, className }: {
  todos: readonly TodoItem[];
  onDismiss?: () => void;
  className?: string;
}) {
  const { t } = useTranslation("dashboard");
  const done = todos.filter(todo => todo.status === "completed").length;
  const finished = done === todos.length;
  const current = todos.find(todo => todo.status === "in_progress");
  const [expanded, setExpanded] = useState<"active" | "finished" | null>(null);
  const phase = finished ? "finished" : "active";
  if (expanded && expanded !== phase) setExpanded(null);
  const open = expanded === phase;
  const Icon = finished ? Check : ListChecks;
  if (!todos.length) return null;

  return (
    <Collapsible
      data-testid="agent-plan"
      className={cn("rounded-lg border border-border/50 bg-muted/25 px-2 py-1 text-xs text-muted-foreground", className)}
      open={open}
      onOpenChange={value => setExpanded(value ? phase : null)}
    >
      <div className="flex items-center gap-1">
        <CollapsibleTrigger className="group/plan flex min-h-5 min-w-0 flex-1 cursor-pointer items-center gap-1.5 rounded text-left transition-colors hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring">
          <Icon aria-hidden className="size-3.5 shrink-0 text-muted-foreground" />
          <span className="shrink-0">{t("agent_plan_title")}</span>
          <span className="truncate">
            {finished ? t("agent_plan_done") : current?.activeForm || current?.content || t("task_in_progress_default")}
          </span>
          <span className="ml-auto shrink-0 tabular-nums">
            <span className="sr-only">{t("todo_progress_done")}</span>
            {done}/{todos.length}
          </span>
          <ChevronDown aria-hidden className="size-3.5 shrink-0 opacity-70 transition-transform group-aria-expanded/plan:rotate-180" />
        </CollapsibleTrigger>
        {finished && onDismiss && (
          <button type="button" aria-label={t("agent_plan_dismiss")} onClick={onDismiss}
            className="grid size-5 shrink-0 cursor-pointer place-items-center rounded hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring">
            <X aria-hidden className="size-3" />
          </button>
        )}
      </div>
      <CollapsibleContent className="sg-agent-fold" inert={!open}>
        <div className="min-h-0 overflow-hidden">
          <div
            role="region"
            // oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 只读的滚动区域需要键盘聚焦才能滚动
            tabIndex={0}
            aria-label={t("todo_list_label")}
            className="max-h-36 overflow-y-auto rounded-md py-1 outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/50"
          >
            <ul className="flex flex-col gap-1">
              {todos.map((todo, index) => <TodoRow key={`${index}-${todo.content}`} todo={todo} />)}
            </ul>
          </div>
        </div>
      </CollapsibleContent>
    </Collapsible>
  );
}

function TodoRow({ todo }: { todo: TodoItem }) {
  const { t } = useTranslation("dashboard");
  const status = todo.status;
  return (
    <li className="flex items-start gap-2 text-xs leading-normal">
      <span className="grid h-[1lh] w-3.5 shrink-0 place-items-center">
        {status === "completed" ? (
          <Check aria-label={t("todo_status_completed")} className="size-3.5 text-muted-foreground" />
        ) : status === "in_progress" ? (
          <span role="img" aria-label={t("todo_status_in_progress")} className="size-1.5 rounded-full bg-muted-foreground" />
        ) : (
          <Circle aria-label={t("todo_status_pending")} className="size-3 text-muted-foreground" />
        )}
      </span>
      <span
        className={cn(
          "min-w-0",
          status === "completed" && "text-muted-foreground",
          status === "in_progress" && "text-foreground",
          status === "pending" && "text-subtle-foreground",
        )}
      >
        {status === "in_progress" ? todo.activeForm || todo.content : todo.content}
      </span>
    </li>
  );
}
