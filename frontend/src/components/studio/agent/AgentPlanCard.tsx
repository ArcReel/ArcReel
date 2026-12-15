import { useState } from "react";
import { Check, ChevronDown, Circle } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import type { TodoItem } from "@/types";


/** 消息流里最新的一版计划：未完成时默认展开，可折叠；不常驻在输入框上方。 */
export function AgentPlanCard({ todos }: { todos: TodoItem[] }) {
  const { t } = useTranslation("dashboard");
  const done = todos.filter((todo) => todo.status === "completed").length;
  const finished = done === todos.length;
  const [open, setOpen] = useState(!finished);
  const current = todos.find((todo) => todo.status === "in_progress");
  if (todos.length === 0) return null;

  return (
    <div data-testid="agent-plan" className="surface-well my-1 rounded-xl px-1.5 py-1">
      <Collapsible open={open} onOpenChange={setOpen}>
        <CollapsibleTrigger render={<Button variant="ghost" size="sm" className="w-full justify-start" />}>
          {current ? (
            <span aria-hidden className="size-1.5 shrink-0 motion-safe:in-data-[sg-motion=full]:animate-breath rounded-full bg-primary" />
          ) : finished ? (
            <Check aria-hidden className="text-muted-foreground" />
          ) : (
            <Circle aria-hidden className="text-muted-foreground" />
          )}
          <span className="shrink-0 font-medium text-foreground">{t("agent_plan_title")}</span>
          <span className="min-w-0 flex-1 truncate text-left font-normal text-subtle-foreground">
            {current?.activeForm ?? (finished ? t("agent_plan_done") : t("task_in_progress_default"))}
          </span>
          <span className="shrink-0 font-normal tabular-nums text-muted-foreground">
            <span className="sr-only">{t("todo_progress_done")}</span>
            {done}/{todos.length}
          </span>
          <ChevronDown aria-hidden data-icon="inline-end" className="text-muted-foreground transition-transform group-aria-expanded/button:rotate-180" />
        </CollapsibleTrigger>
        <CollapsibleContent className="sg-agent-fold" inert={!open}>
          <div className="min-h-0 overflow-hidden">
            <div
              role="region"
              // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 只读的滚动区域需要键盘聚焦才能滚动
              tabIndex={0}
              aria-label={t("todo_list_label")}
              className="relative max-h-64 overflow-y-auto rounded-md px-2 py-1.5 outline-none focus-visible:ring-3 focus-visible:ring-inset focus-visible:ring-ring/50"
            >
              <ul className="flex flex-col gap-1">
                {todos.map((todo, index) => (
                  <TodoRow key={`${index}-${todo.content}`} todo={todo} />
                ))}
              </ul>
            </div>
          </div>
        </CollapsibleContent>
      </Collapsible>
    </div>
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
          <span role="img" aria-label={t("todo_status_in_progress")} className="size-1.5 motion-safe:in-data-[sg-motion=full]:animate-breath rounded-full bg-primary" />
        ) : (
          <Circle aria-label={t("todo_status_pending")} className="size-3 text-muted-foreground" />
        )}
      </span>
      <span
        className={cn(
          "min-w-0",
          status === "completed" && "text-muted-foreground line-through",
          status === "in_progress" && "text-foreground",
          status === "pending" && "text-subtle-foreground",
        )}
      >
        {status === "in_progress" ? todo.activeForm || todo.content : todo.content}
      </span>
    </li>
  );
}
