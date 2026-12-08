import { useTranslation } from "react-i18next";
import { MoreHorizontal, PenLine } from "lucide-react";
import { promptAuthoringResourceId } from "@/actions/generation";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { usePromptAuthoringStore, type PromptAuthoringScope } from "@/stores/prompt-authoring-store";
import { TextTaskProgress } from "@/components/shared/task-status/TextTaskProgress";
import { selectActiveTasks, useTasksStore, useActiveResourceIds } from "@/stores/tasks-store";

interface Props {
  projectName: string;
  episode: number;
  scope: PromptAuthoringScope;
  currentEntryId?: string | null;
  unitMode?: boolean;
  collapseNarrow?: boolean;
  variant?: "outline" | "ghost";
}

export function PromptAuthoringButton({
  projectName,
  episode,
  scope,
  currentEntryId,
  unitMode = false,
  collapseNarrow = false,
  variant = "outline",
}: Props) {
  const { t } = useTranslation("dashboard");
  const open = usePromptAuthoringStore((s) => s.open);
  const resourceId = promptAuthoringResourceId(episode);
  const task = useTasksStore((s) => selectActiveTasks(s).find((row) => row.project_name === projectName &&
    row.task_type === "text_episode_script" && row.resource_id === resourceId));
  const busy = useActiveResourceIds("text_episode_script", projectName).has(resourceId);
  const label =
    scope === "pending"
      ? t("prompt_authoring_open_episode")
      : scope === "current"
        ? t(unitMode ? "prompt_authoring_open_unit" : "prompt_authoring_open_shot")
        : t("prompt_authoring_open");
  const handleOpen = () => open({ projectName, episode, scope, currentEntryId });

  const button = (
    <Button
      variant={variant}
      size="sm"
      disabled={busy}
      title={busy ? t("prompt_authoring_busy") : undefined}
      onClick={handleOpen}
    >
      <PenLine aria-hidden data-icon="inline-start" />
      {label}
    </Button>
  );

  return (
    <>
      {collapseNarrow ? (
        <>
          <span className="hidden @min-[960px]/canvas:inline-flex">{button}</span>
          <span className="inline-flex @min-[960px]/canvas:hidden">
            <DropdownMenu>
              <DropdownMenuTrigger
                render={
                  <Button
                    variant={variant}
                    size="icon-sm"
                    aria-label={t("episode_header_more_actions")}
                    title={t("episode_header_more_actions")}
                  />
                }
              >
                <MoreHorizontal aria-hidden />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-auto">
                <DropdownMenuItem disabled={busy} onClick={handleOpen}>
                  <PenLine aria-hidden />
                  {label}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </span>
        </>
      ) : (
        button
      )}
      {task && <TextTaskProgress task={task} />}
    </>
  );
}
