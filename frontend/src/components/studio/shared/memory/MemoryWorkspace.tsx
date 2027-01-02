import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Brain, BookOpen, CirclePause, Archive, ArchiveRestore, Pencil, Plus, Search, Undo2 } from "lucide-react";
import { cn } from "cn";

import { Link } from "wouter";
import { API, ApiRequestError } from "@/api";
import { settingsSectionPath } from "@/app-routes";
import { Button, buttonVariants } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { useAgentMemory } from "@/hooks/useAgentMemory";
import { MEMORY_KINDS, type AgentMemoryScope, type MemoryFact, type MemoryInput, type MemoryKind } from "@/types/agent/agent-memory";
import { errMsg } from "@/utils/async";

import { MemorySkeleton } from "../StudioSkeleton";

const blank: MemoryInput = { text: "", why: null, kind: "preference" };

function fields({ text, why, kind }: MemoryInput): MemoryInput {
  return { text, why, kind };
}

function KindPills({ value, onChange, filter = false }: {
  value: MemoryKind | null;
  onChange: (kind: MemoryKind) => void;
  filter?: boolean;
}) {
  const { t } = useTranslation("dashboard");
  return MEMORY_KINDS.map((kind) => (
    <Button type="button" key={kind} size="sm" variant="ghost" aria-pressed={value === kind}
      className={cn("rounded-full", value === kind ? "bg-primary/12 text-primary" : "text-muted-foreground",
        !filter && "border-border")}
      onClick={() => onChange(kind)}>
      {t(`agent_memory_${kind}`)}
    </Button>
  ));
}

export function MemoryWorkspace({ scope }: { scope: AgentMemoryScope }) {
  const { t } = useTranslation("dashboard");
  const [kind, setKind] = useState<MemoryKind | null>(null);
  const { overview, error, query, setQuery, reload, replace } = useAgentMemory(scope);
  const [showArchive, setShowArchive] = useState(false);
  const [justArchived, setJustArchived] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [editorOpen, setEditorOpen] = useState(false);
  const [draft, setDraft] = useState<MemoryInput & { id?: string }>(blank);
  const [duplicate, setDuplicate] = useState<MemoryFact | null>(null);
  const project = scope.level === "project";
  const title = t(project ? "agent_memory_project_title" : "agent_memory_global");

  const run = async (operation: () => Promise<void>) => {
    setBusy(true);
    setFailure("");
    try {
      await operation();
    } catch (err) {
      setFailure(t("agent_memory_action_failed", { message: errMsg(err) }));
    } finally {
      setBusy(false);
    }
  };

  const retry = error && (
    <div role="alert" className="flex items-center gap-3 text-sm text-destructive">
      {t("agent_memory_load_failed", { message: error })}
      <Button variant="outline" onClick={() => void reload()}>{t("common:retry")}</Button>
    </div>
  );
  // Reserve the same space above Agent configuration for loading, filtering and toggles.
  const frame = project ? "h-[34rem] overflow-y-auto" : "min-h-96";
  if (!overview) return <section className={frame}>{retry || <MemorySkeleton />}</section>;

  const blocked = project && !overview.global_enabled;
  const enabled = !blocked && overview.enabled;
  const archived = showArchive && overview.archived_count > 0;
  const emptyActive = !archived && !overview.total_active && !query && !kind;
  const matches = (archived ? overview.archived_facts : overview.facts).filter((fact) => !kind || fact.kind === kind);
  const resetFilters = () => {
    setShowArchive(false);
    setJustArchived(null);
    setKind(null);
  };
  const open = (fact?: MemoryFact) => {
    setFailure("");
    setEditorOpen(true);
    setDuplicate(null);
    setDraft(fact ? { ...fields(fact), id: fact.id } : blank);
  };
  const close = () => {
    setEditorOpen(false);
    setFailure("");
  };
  const save = (input: MemoryInput, id?: string) => run(async () => {
    try {
      await API.saveMemoryFact(scope, fields(input), id);
    } catch (err) {
      const detail = err instanceof ApiRequestError && err.status === 409 && err.diagnostic;
      if (id || !detail || typeof detail !== "object" || !("code" in detail)
        || detail.code !== "memory_duplicate" || !("existing_id" in detail)) throw err;
      // The match may have been added or edited in another tab.
      const current = await API.getMemoryFacts(scope);
      if (!query) replace(current);
      const existing = current.facts.find((fact) => fact.id === detail.existing_id);
      if (!existing) throw err;
      setDuplicate(existing);
      return;
    }
    if (!id) resetFilters();
    close();
    await reload({ resetQuery: !id });
  });
  const change = (id: string, action: "archive" | "restore" | "undo") => run(async () => {
    if (action === "archive") {
      await API.deleteMemoryFact(scope, id);
      setJustArchived(id);
    } else {
      await API.revertMemoryFact(scope, id, action);
      setJustArchived(null);
      if (action === "restore" && overview.archived_count === 1) setShowArchive(false);
    }
    await reload();
  });
  const add = <Button variant="ghost" size="sm" className="text-muted-foreground" onClick={() => open()} disabled={busy}>
    <Plus aria-hidden />{t("agent_memory_add")}
  </Button>;
  const exampleKey = project ? "agent_memory_example" : "agent_memory_example_global";
  const alert = failure && <p role="alert" className="text-sm text-destructive">{failure}</p>;
  return (
    <section className={cn("flex min-w-0 flex-col gap-5", frame)}>
      <header className="surface-island flex items-center gap-4 p-5">
        <span className={cn("grid size-10 shrink-0 place-items-center rounded-xl",
          enabled ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground")}>
          <Brain aria-hidden className="size-5" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold">{title}</h2>
            {enabled && <span className="text-xs text-muted-foreground">{t("agent_memory_active", { count: overview.total_active })}</span>}
          </div>
          <p className="mt-1 text-sm leading-relaxed text-muted-foreground">
            {t(project ? "agent_memory_project_desc" : "agent_memory_user_desc")}
          </p>
          {enabled && overview.overflow_count > 0 && (
            <p className="mt-1 text-xs text-muted-foreground">{t("agent_memory_overflow", { count: overview.overflow_count })}</p>
          )}
        </div>
        <Switch aria-label={title} checked={enabled} disabled={busy || blocked}
          onCheckedChange={(next) => void run(async () => {
            replace(await API.setMemoryEnabled(scope, next));
            resetFilters();
          })} />
      </header>
      {retry}
      {!editorOpen && alert}
      {enabled && justArchived && (
        <div role="status" className="flex items-center justify-between rounded-lg bg-muted px-3 py-1 text-sm">
          {t("agent_memory_archived_done")}
          <Button variant="link" size="sm" disabled={busy} onClick={() => void change(justArchived, "restore")}>{t("common:undo")}</Button>
        </div>
      )}
      {!enabled || (!overview.total_active && !overview.archived_count) ? (
        <div className="flex grow flex-col items-center justify-center gap-3 px-5 py-14 text-center">
          {enabled ? <BookOpen aria-hidden className="size-8 text-primary" /> : <CirclePause aria-hidden className="size-8 text-muted-foreground" />}
          <h3 className="font-medium">{t(enabled ? "agent_memory_empty" : blocked ? "agent_memory_blocked" : "agent_memory_off")}</h3>
          <p className="mb-2 max-w-sm text-sm text-muted-foreground">
            {t(enabled ? exampleKey : blocked ? "agent_memory_blocked_hint" : "agent_memory_off_hint")}
          </p>
          {enabled && add}
          {blocked && (
            <Link className={buttonVariants({ variant: "outline" })} href={settingsSectionPath("agent-memory")}>
              {t("agent_memory_global_settings")}
            </Link>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <div className="relative min-w-40 flex-1">
              <Search aria-hidden className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input type="search" className="pl-9" aria-label={t("agent_memory_search")} placeholder={t("agent_memory_search")}
                value={query} onChange={(e) => setQuery(e.target.value)} />
            </div>
            {add}
          </div>
          <div className="mb-1 flex flex-wrap items-center gap-1">
            <Button size="sm" variant="ghost" aria-pressed={!kind}
              className={cn("rounded-full", !kind && "bg-primary/12 text-primary")}
              onClick={() => setKind(null)}>{t("agent_memory_all")}</Button>
            <KindPills filter value={kind} onChange={setKind} />
            {overview.archived_count > 0 && (
              <Button size="sm" variant="ghost" aria-pressed={archived}
                className={cn("ml-auto rounded-full", archived ? "bg-primary/12 text-primary" : "text-muted-foreground")}
                onClick={() => { setShowArchive(!archived); setJustArchived(null); }}>
                <Archive aria-hidden />{t("agent_memory_archived", { count: overview.archived_count })}
              </Button>
            )}
          </div>
          {!matches.length && (
            <div className="py-10 text-center text-sm text-muted-foreground">
              {emptyActive ? <p>{t(exampleKey)}</p> : (
                <>
                  <p>{t("agent_memory_no_matches")}</p>
                  <Button variant="link" onClick={() => { resetFilters(); setQuery(""); }}>{t("agent_memory_reset")}</Button>
                </>
              )}
            </div>
          )}
          {matches.map((fact) => (
            <article key={fact.id} className="surface-island flex flex-wrap items-start gap-2 px-4 py-3.5">
              <div className="min-w-[min(16rem,100%)] flex-1 self-center">
                <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1.5">
                  <span className="rounded-md bg-muted px-2 py-1 text-xs font-medium text-muted-foreground">
                    {t(`agent_memory_${fact.kind}`)}
                  </span>
                  <div className="min-w-[min(12rem,100%)] flex-1 wrap-anywhere">
                    <p className="text-sm leading-6 font-medium whitespace-pre-wrap">{fact.text}</p>
                    {fact.why && <p className="mt-1 text-[13px] leading-5 text-muted-foreground">{fact.why}</p>}
                    <p className="mt-1.5 text-xs text-muted-foreground">
                      {t(`agent_memory_origin_${fact.origin}`)} · <time dateTime={fact.updated_at}>
                        {new Date(fact.updated_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
                      </time>
                    </p>
                  </div>
                </div>
              </div>
              <div className="ml-auto flex flex-wrap items-center text-muted-foreground">
                {archived ? (
                  <Button variant="ghost" size="sm" disabled={busy} onClick={() => void change(fact.id, "restore")}>
                    <ArchiveRestore aria-hidden />{t("agent_memory_restore")}
                  </Button>
                ) : (
                  <>
                    {fact.previous && (
                      <Button variant="ghost" size="sm" disabled={busy} onClick={() => void change(fact.id, "undo")}>
                        <Undo2 aria-hidden />{t("agent_memory_undo_revision")}
                      </Button>
                    )}
                    <Button variant="ghost" size="icon" disabled={busy} aria-label={t("common:edit")} title={t("common:edit")}
                      onClick={() => open(fact)}><Pencil aria-hidden /></Button>
                    <Button variant="ghost" size="sm" disabled={busy} onClick={() => void change(fact.id, "archive")}>
                      <Archive aria-hidden />{t("agent_memory_archive")}
                    </Button>
                  </>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
      <Dialog open={editorOpen} onOpenChange={(next) => {
        if (!next && !busy) close();
      }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t(draft.id ? "agent_memory_edit" : "agent_memory_add")}</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <div className="flex flex-col gap-4">
              <label className="flex flex-col gap-2">{t("agent_memory_text")}
                <Textarea value={draft.text} disabled={busy} onChange={(e) => {
                  setDuplicate(null);
                  setDraft({ ...draft, text: e.target.value });
                }} />
              </label>
              <fieldset className="flex flex-wrap gap-1" disabled={busy}>
                <legend className="mb-2">{t("agent_memory_kind")}</legend>
                <KindPills value={draft.kind} onChange={(next) => setDraft({ ...draft, kind: next })} />
              </fieldset>
              <label className="flex flex-col gap-2">{t("agent_memory_why")}
                <Input value={draft.why ?? ""} disabled={busy} onChange={(e) => setDraft({ ...draft, why: e.target.value || null })} />
              </label>
              {duplicate && (
                <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-muted p-3">
                  <span>{t("agent_memory_duplicate")}</span>
                  <Button size="sm" variant="outline" onClick={() => open(duplicate)}>
                    {t("agent_memory_edit_existing")}
                  </Button>
                </div>
              )}
              {alert}
            </div>
          </DialogBody>
          <DialogFooter>
            <Button variant="outline" disabled={busy} onClick={close}>{t("common:cancel")}</Button>
            <Button disabled={!draft.text.trim() || busy || !!duplicate} onClick={() => void save(draft, draft.id)}>{t("common:save")}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
