import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import type { ProjectSummary } from "@/types";
import { getProjectDisplayName } from "@/utils/projects/project-display";

export function useProjectLabels(projects: ProjectSummary[] | null) {
  const { t } = useTranslation("dashboard");
  return useMemo(() => {
    const titles = new Map<string, string>();
    const counts = new Map<string, number>();
    for (const project of projects ?? []) {
      const title = getProjectDisplayName(project.title, t("untitled_project"));
      titles.set(project.name, title);
      counts.set(title, (counts.get(title) ?? 0) + 1);
    }
    for (const [name, title] of titles) {
      if ((counts.get(title) ?? 0) > 1) titles.set(name, t("studio_lobby_project_with_id", { title, name }));
    }
    return titles;
  }, [projects, t]);
}
