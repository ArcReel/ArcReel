import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AlertTriangle, Copy, Download, Plus, RotateCcw, Share2, Trash2, Upload } from "lucide-react";
import { ApiRequestError } from "@/api/errors";
import { skillsApi, type ManagedSkill, type SkillChange, type SkillPreview } from "@/api/skills";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { useAssistantStore } from "@/stores/assistant-store";
import { errMsg, voidCall } from "@/utils/async";
import { AgentChoice } from "../../system-settings/agent/AgentChoice";
import { MarketInstallBadges } from "../../system-settings/market/MarketInstallBadges";
import { readFrontmatterIcon, writeFrontmatterIcon } from "./skill-frontmatter";
import { SkillIconBadge, SkillIconPicker } from "./skill-icons";
import { SkillFileExplorer } from "./SkillFileExplorer";
import { SkillShareDialog } from "./SkillShareDialog";
import { SkillsSkeleton } from "../StudioSkeleton";

type Panel = { kind: "create" | "import" } | { kind: "details"; skill: ManagedSkill };
type Write = (confirmed: boolean) => Promise<unknown>;
type Confirmation = { message: string; write: Write };
type Source = string | File;

function SkillImport({ busy, run, install, update }: {
  busy: boolean;
  run: (work: () => Promise<void>) => void;
  install: (source: Source, selected: SkillPreview[]) => void;
  update?: ManagedSkill;
}) {
  const { t } = useTranslation("dashboard");
  const picker = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [matches, setMatches] = useState<{ name: string; source: string }[] | null>(null);
  const [source, setSource] = useState<Source>("");
  const [items, setItems] = useState<SkillPreview[]>([]);
  const [selection, setSelection] = useState<string[]>([]);
  const [current, setCurrent] = useState(false);
  const load = (input: Source, preferred?: string) => run(async () => {
    setItems([]);
    setMatches(null);
    setCurrent(false);
    setSource(input);
    if (typeof input !== "string" && !/\.(zip|skill)$/i.test(input.name)) throw new Error(t("skills_zip_invalid"));
    const { skills } = await skillsApi.preview(input);
    const choices = update ? skills.filter(item => item.name === update.name) : skills;
    if (!choices.length) throw new Error(t("skills_missing"));
    setItems(choices);
    setCurrent(Boolean(update && choices[0].computed_hash === update.computed_hash));
    setSelection(choices.filter(item => item.name === preferred || choices.length === 1).map(item => item.name));
  });
  const selected = items.filter(item => selection.includes(item.name));
  return <>
    {update ? (
      <Button variant="outline" disabled={busy} onClick={() => load(`${update.source}@${update.ref || "HEAD"}`)}>
        {t("skills_check")}
      </Button>
    ) : <>
      <div className="flex flex-wrap gap-2">
        <Input className="min-w-44 flex-1" value={query} disabled={busy} placeholder={t("skills_query")}
          aria-label={t("skills_query")} onChange={event => setQuery(event.target.value)} />
        <Button variant="outline" disabled={!query.trim() || busy} onClick={() => run(async () => {
          setItems([]);
          setMatches((await skillsApi.search(query)).skills);
        })}>{t("skills_search")}</Button>
        <Button disabled={!query.trim() || busy} onClick={() => load(query)}>{t("skills_preview")}</Button>
      </div>
      <input ref={picker} hidden className="sr-only" tabIndex={-1} aria-label={t("skills_zip")} type="file" accept=".zip,.skill"
        disabled={busy} onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) load(file);
        }} />
      <Button type="button" variant="outline" className="h-auto w-full border-dashed py-5 whitespace-normal"
        disabled={busy} onClick={() => picker.current?.click()}
        onDragOver={(event) => event.preventDefault()} onDrop={(event) => {
          event.preventDefault();
          const file = event.dataTransfer.files[0];
          if (file && !busy) load(file);
        }}>
        <Upload aria-hidden />{t("skills_zip")}
      </Button>
      {typeof source !== "string" && <p className="break-all text-xs text-muted-foreground">{source.name}</p>}
      {matches && <div className="divide-y">
        {!matches.length && <p className="text-muted-foreground">{t("skills_empty")}</p>}
        {matches.map(hit => (
          <Button className="w-full justify-between" variant="ghost" key={hit.source + hit.name} disabled={busy}
            onClick={() => load(hit.source, hit.name)}>
            <span className="truncate">{hit.name}</span><span className="truncate text-muted-foreground">{hit.source}</span>
          </Button>
        ))}
      </div>}
    </>}
    {current && <p role="status">{t("skills_current")}</p>}
    {items.length > 0 && !current && <>
      {typeof source === "string" && <p className="break-all text-xs text-muted-foreground">{source}</p>}
      {items.map(skill => (
        <div className="space-y-3 rounded-lg border p-3" key={skill.name}>
          <label className="flex cursor-pointer flex-wrap items-center gap-2 font-medium">
            <Checkbox checked={selection.includes(skill.name)} disabled={busy} onCheckedChange={checked =>
              setSelection(previous => checked ? [...previous, skill.name] : previous.filter(name => name !== skill.name))} />
            <span className="break-all">{skill.name}</span>
          </label>
          <SkillFileExplorer skill={skill} />
        </div>
      ))}
      <Button className="w-full" disabled={busy || !selected.length} onClick={() => install(source, selected)}>
        {t("skills_install")} ({selected.length})
      </Button>
    </>}
  </>;
}

export function SkillWorkspace({ project }: { project?: string }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const [skills, setSkills] = useState<ManagedSkill[] | null>(null);
  const [listError, setListError] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [sharing, setSharing] = useState<ManagedSkill>();
  const [fork, setFork] = useState<{ name: string; title: string }>();
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [content, setContent] = useState("");
  const [destination, setDestination] = useState(project);
  const detail = panel?.kind === "details" ? panel.skill : undefined;
  const editable = panel?.kind === "create" || detail?.scope === (project ? "project" : "global");

  const editorId = useId();
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    skillsApi.list(project, controller.signal).then(
      response => {
        if (controller.signal.aborted) return;
        setSkills(response.skills);
        setListError("");
      },
      (err: unknown) => { if (!controller.signal.aborted) setListError(errMsg(err)); },
    );
    return () => controller.abort();
  }, [project, revision]);

  const open = (next: Panel) => {
    setError("");
    setFork(undefined);
    setPanel(next);
    setDestination(project);
    setContent(next.kind === "details" ? next.skill.content ?? "" : "---\nname: my-skill\ndescription: \n---\n\n");
  };
  const run = (work: () => Promise<void>) => {
    setBusy(true);
    setError("");
    voidCall(work().catch((err: unknown) => setError(errMsg(err))).finally(() => setBusy(false)));
  };
  const save = (write: Write, confirmed = false) => run(async () => {
    try {
      await write(confirmed);
    } catch (err) {
      if (err instanceof ApiRequestError && err.status === 409 && !confirmed) {
        setConfirmation({ message: err.message, write });
        return;
      }
      throw err;
    }
    setPanel(null);
    useAssistantStore.setState(state => ({ skillsRevision: state.skillsRevision + 1 }));
    setRevision(value => value + 1);
  });
  const change = (command: SkillChange) => save(confirm => skillsApi.change(project, command, confirm));
  const alert = error && <p role="alert" className="text-sm text-destructive">{error}</p>;
  const isCreate = panel?.kind === "create";
  const editor = <>
    {editable && !fork && <SkillIconPicker name={detail?.name ?? "my-skill"} value={readFrontmatterIcon(content)}
      disabled={busy} onChange={icon => setContent(writeFrontmatterIcon(content, icon))} />}
    <label htmlFor={editorId} className="flex flex-col gap-2 font-medium">SKILL.md
      <Textarea id={editorId} className="h-64 font-mono text-xs font-normal" autoResize={false} value={content}
        readOnly={!editable || busy || !!fork} onChange={event => setContent(event.target.value)} />
    </label>
  </>;
  const unsaved = detail && content !== detail.content;
  return <div className="flex min-w-0 flex-col gap-5">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-xl font-semibold tracking-tight">{t("settings_agent_skills")}</h2>
      <div className="flex items-center gap-2">
        <Button variant="outline" size="sm" disabled={busy} onClick={() => open({ kind: "import" })}>
          <Upload aria-hidden />{t("skills_import")}
        </Button>
        <Button size="sm" disabled={busy} onClick={() => open({ kind: "create" })}>
          <Plus aria-hidden />{t("skills_create")}
        </Button>
      </div>
    </div>
    <p className="text-sm text-muted-foreground">{t(project ? "skills_project_hint" : "skills_global_hint")}</p>
    {!panel && alert}
    {listError ? <>
      <p role="alert" className="text-sm text-destructive">{listError}</p>
      <Button variant="outline" onClick={() => { setListError(""); setRevision(value => value + 1); }}>{t("common:retry")}</Button>
    </> : !skills && <SkillsSkeleton />}
    {(["project", "global", "unmanaged", "builtin"] as const).map(scope => {
      const group = skills?.filter(skill => skill.scope === scope);
      if (!group?.length) return null;
      return <section className="space-y-3" key={scope}>
        <h3 className="text-sm font-medium">{t(`skills_scope_${scope}`)} <span className="text-muted-foreground">{group.length}</span></h3>
        <div className="surface-island divide-y">
          {group.map(skill => (
            <div key={skill.name} className="flex min-h-20 items-center gap-3 px-4">
              <button type="button" className="flex min-w-0 flex-1 cursor-pointer items-center gap-3 rounded-md py-3 text-left hover:text-primary focus-visible:ring-2" onClick={() => open({ kind: "details", skill })}>
                <SkillIconBadge name={skill.name} icon={skill.icon} size="sm" />
                <span className="flex min-w-0 flex-1 flex-col gap-1">
                  <span className="flex flex-wrap items-center gap-2 text-sm font-medium">
                    <span className="truncate">{skill.title || skill.name}</span>
                    {skill.title && <span className="truncate font-mono text-xs font-normal text-muted-foreground">/{skill.name}</span>}
                    {skill.market_state && <MarketInstallBadges state={skill.market_state} modified={!!skill.modified} />}
                    {!skill.market_state && skill.modified && <Badge variant="outline">{t("skills_modified")}</Badge>}
                    {project && skill.global_disabled && <Badge variant="secondary">{t("skills_disabled")}</Badge>}
                    {!skill.effective && skill.enabled && <Badge variant="secondary">{t("skills_shadowed")}</Badge>}
                    {skill.has_scripts && <AlertTriangle aria-label={t("skills_risk")} className="size-3.5 text-warn" />}
                  </span>
                  <span className="truncate text-xs text-muted-foreground">{skill.description}</span>
                </span>
              </button>
              {scope !== "unmanaged" && <Switch aria-label={`${t(`skills_scope_${scope}`)} · ${skill.name}`} checked={skill.enabled}
                disabled={busy || Boolean(project && skill.global_disabled)}
                onCheckedChange={enabled => change({ action: "toggle", scope, name: skill.name, enabled })} />}
            </div>
          ))}
        </div>
      </section>;
    })}
    <Dialog open={!!panel} onOpenChange={value => { if (!value && !busy) { setPanel(null); setError(""); } }}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle className="break-all">{fork ? t("skills_fork") : detail?.name ?? t(isCreate ? "skills_create" : "skills_import")}</DialogTitle>
          <DialogDescription>{detail ? [t(`skills_scope_${detail.scope}`), detail.source, detail.ref].filter(Boolean).join(" · ") : t(isCreate ? "skills_format" : "skills_trust")}</DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-4">
          {project && !detail && <AgentChoice inline label={t("skills_destination")} value={destination ? "project" : "global"}
            items={["project", "global"].map(value => ({ value, label: t(`skills_scope_${value}`) }))}
            disabled={busy} onChange={value => setDestination(value === "global" ? undefined : project)} />}
          {detail && !fork && <SkillFileExplorer skill={detail}>{editor}</SkillFileExplorer>}
          {isCreate && editor}
          {fork && <div className="grid gap-3 rounded-lg border p-3">
            <label className="space-y-1 text-sm">{t("skills_slug")}
              <Input value={fork.name} maxLength={64} disabled={busy}
                onChange={(event) => setFork({ ...fork, name: event.target.value })} />
            </label>
            <label className="space-y-1 text-sm">{t("skills_title")}
              <Input value={fork.title} maxLength={128} disabled={busy}
                onChange={(event) => setFork({ ...fork, title: event.target.value })} />
            </label>
          </div>}
          {!fork && (panel?.kind === "import" || (detail?.source_type === "github" && editable)) && (
            <SkillImport run={run} busy={busy} update={detail} install={(source, selected) =>
              save(confirm => skillsApi.install(destination, source, selected, confirm))} />
          )}
          {busy && <p role="status" className="text-xs text-muted-foreground">{t("common:loading")}</p>}
          {alert}
        </DialogBody>
        {panel?.kind !== "import" && <DialogFooter className="flex-wrap">
          {detail && fork ? <>
            <Button variant="outline" disabled={busy} onClick={() => setFork(undefined)}>{t("common:cancel")}</Button>
            <Button disabled={busy || fork.name === detail.name || !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(fork.name)}
              onClick={() => change({ action: "fork", scope: detail.scope, name: detail.name, new_name: fork.name, title: fork.title })}>
              {t("skills_fork")}
            </Button>
          </> : <>
            {detail && editable && <Button variant="ghost" className="text-destructive" disabled={busy} onClick={() =>
              setConfirmation({ message: t("skills_remove_confirm", { name: detail.name }),
                write: confirm => skillsApi.change(project, { action: "remove", name: detail.name, scope: detail.scope }, confirm) })}>
              <Trash2 aria-hidden />{t("skills_remove")}
            </Button>}
            {detail?.projection_modified && <Button variant="outline" disabled={busy} onClick={() =>
              change({ action: "reset", scope: detail.scope, name: detail.name })}>
              <RotateCcw aria-hidden />{t("skills_reset")}
            </Button>}
            {detail && editable && detail.source_type === "local" && !detail.projection_modified && (
              <Button variant="outline" disabled={busy || unsaved}
                title={unsaved ? t("market_share_save_first") : undefined}
                onClick={() => { setPanel(null); setSharing(detail); }}>
                <Share2 aria-hidden />{t("market_skill_share")}
              </Button>
            )}
            {detail && <Button variant="outline" disabled={busy || unsaved}
              onClick={() => setFork({ name: detail.name.slice(0, 59) + "-copy", title: "" })}>
              <Copy aria-hidden />{t("skills_fork")}
            </Button>}
            {detail?.scope === "project" && <Button variant="outline" disabled={busy || unsaved}
              onClick={() => change({ action: "promote", scope: detail.scope, name: detail.name })}>
              {t("skills_promote")}
            </Button>}
            {detail && detail.scope !== "builtin" && <Button variant="outline" disabled={busy || unsaved}
              onClick={() => run(() => skillsApi.download(project, detail))}><Download aria-hidden />{t("skills_export")}</Button>}
            {editable && <Button disabled={busy || !content.trim() || content === detail?.content} onClick={() =>
              save(confirm => skillsApi.change(destination, { action: detail ? "edit" : "install",
                name: detail?.name, scope: destination ? "project" : "global", content }, confirm))}>{t("common:save")}</Button>}
          </>}
        </DialogFooter>}
      </DialogContent>
    </Dialog>
    {sharing && <SkillShareDialog project={project} skill={sharing} onClose={() => setSharing(undefined)} />}
    <AlertDialog open={!!confirmation} onOpenChange={value => { if (!value) setConfirmation(null); }}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t("settings_agent_skills")}</AlertDialogTitle>
          <AlertDialogDescription>{confirmation?.message}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{t("common:cancel")}</AlertDialogCancel>
          <AlertDialogAction onClick={() => { if (confirmation) save(confirmation.write, true); setConfirmation(null); }}>
            {t("skills_confirm")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </div>;
}
