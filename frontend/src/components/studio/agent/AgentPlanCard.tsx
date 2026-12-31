import { useState } from "react";
import { Check, ListChecks, Circle } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { WorkRow } from "./WorkRow";
import type { TodoItem } from "@/types";


/** 消息流里最新的一版计划：未完成时默认展开，可折叠；不常驻在输入框上方。 */
export function AgentPlanCard({ todos, active = false }: { todos: readonly TodoItem[]; active?: boolean }) {
  const { t } = useTranslation("dashboard");
  const done = todos.filter((todo) => todo.status === "completed").length;
  const finished = done === todos.length;
  const [choice, setChoice] = useState<{ finished: boolean; open: boolean } | null>(null);
  if (choice && choice.finished !== finished) setChoice(null);
  const open = choice?.open ?? !finished;
  const current = todos.find((todo) => todo.status === "in_progress");
  if (todos.length === 0) return null;

  return (
    <WorkRow
      testId="agent-plan"
      icon={finished ? Check : ListChecks}
      name={t("agent_plan_title")}
      summary={current?.activeForm || (finished ? t("agent_plan_done") : t("task_in_progress_default"))}
      status={active && current ? "running" : "ok"}
      open={open}
      onOpenChange={value => setChoice({ finished, open: value })}
      trailing={
        <span className="ml-auto shrink-0 tabular-nums">
          <span className="sr-only">{t("todo_progress_done")}</span>
          {done}/{todos.length}
        </span>
      }
    >
      <div
        role="region"
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- 只读的滚动区域需要键盘聚焦才能滚动
        tabIndex={0}
        aria-label={t("todo_list_label")}
        className="max-h-64 overflow-y-auto rounded-md py-1 outline-none focus-visible:ring-3 focus-visible:ring-inset focus-visible:ring-ring/50"
      >
        <ul className="flex flex-col gap-1">
          {todos.map((todo, index) => <TodoRow key={`${index}-${todo.content}`} todo={todo} />)}
        </ul>
      </div>
    </WorkRow>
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
          <span role="img" aria-label={t("todo_status_in_progress")} className="size-1.5 in-data-[sg-motion=full]:animate-breath rounded-full bg-primary" />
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
