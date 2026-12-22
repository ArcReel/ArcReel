import { useState, type ReactNode } from "react";
import { AlertTriangle, FileCode2, FileText, Folder } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { SkillFile } from "@/api/skills";

export function SkillFileExplorer({ skill, children }: {
  skill: { files: SkillFile[]; content: string; has_scripts: boolean };
  children?: ReactNode;
}) {
  const { t } = useTranslation("dashboard");
  const [path, setPath] = useState("SKILL.md");
  const selected = skill.files.find((file) => file.path === path);
  const main = path === "SKILL.md";
  const text = main ? skill.content : selected?.content;

  const folders = new Map<string, SkillFile[]>();
  for (const file of skill.files) {
    const directory = file.path.slice(0, file.path.lastIndexOf("/") + 1);
    const files = folders.get(directory) ?? [];
    files.push(file);
    folders.set(directory, files);
  }
  const fileButton = (file: SkillFile) => {
    const Icon = file.path.startsWith("scripts/") ? FileCode2 : FileText;
    return <button type="button" key={file.path} aria-pressed={file.path === path} aria-label={file.path}
      className="flex w-full items-start gap-1.5 rounded-md px-2 py-1.5 text-left font-mono text-xs break-all hover:bg-muted aria-pressed:bg-primary/10 aria-pressed:text-primary"
      onClick={() => setPath(file.path)}>
      <Icon className="size-3.5 shrink-0" aria-hidden />{file.path.split("/").at(-1)}
    </button>;
  };

  return <div className="min-w-0 space-y-2">
    {skill.has_scripts && <p className="flex items-start gap-2 rounded-lg bg-warn/10 p-3 text-xs text-warn">
      <AlertTriangle className="size-4 shrink-0" aria-hidden />{t("skills_risk")}
    </p>}
    <div className="grid overflow-hidden rounded-lg border sm:grid-cols-[minmax(9rem,32%)_1fr]">
      <div className="max-h-36 overflow-auto bg-muted/40 p-2 sm:max-h-80">
        <h3 className="mb-1 px-2 text-xs font-medium text-muted-foreground">{t("market_skill_files")} · {skill.files.length}</h3>
        {folders.get("")?.map(fileButton)}
        {Array.from(folders, ([directory, files]) => directory && (
          <details key={directory} open>
            <summary className="cursor-pointer px-2 py-1 font-mono text-xs break-all">
              <Folder className="mr-1 inline size-3.5" aria-hidden />{directory}
            </summary>
            <div className="ml-3 border-l pl-1">{files.map(fileButton)}</div>
          </details>
        ))}
      </div>
      <div className="min-w-0 space-y-2 p-3">
        {main && children ? children : <pre className="max-h-64 overflow-auto text-xs break-words whitespace-pre-wrap">
          {text ?? t("skills_no_preview")}
        </pre>}
        {selected && <p className="font-mono text-[11px] break-all text-muted-foreground">
          {selected.size} B · SHA-256 {selected.sha256}
        </p>}
      </div>
    </div>
  </div>;
}
