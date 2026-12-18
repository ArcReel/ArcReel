import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Brain, BookOpen, CirclePause, Pencil, Pin, Plus, Search, Trash2 } from "lucide-react";
import { cn } from "cn";

import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { useAgentMemory } from "@/hooks/useAgentMemory";
import { MEMORY_KINDS, type AgentMemoryScope, type MemoryFact, type MemoryInput, type MemoryKind } from "@/types/agent/agent-memory";
import { errMsg } from "@/utils/async";

import { MemoryConfirmDialog, type MemoryConfirmRequest } from "./MemoryConfirmDialog";

const blank: MemoryInput = { text: "", why: null, kind: "preference", pinned: false };

function fields({ text, why, kind, pinned }: MemoryInput): MemoryInput {
  return { text, why, kind, pinned };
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
  const { overview, error, reload, replace } = useAgentMemory(scope);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<MemoryKind | null>(null);
  const [pinned, setPinned] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [confirm, setConfirm] = useState<MemoryConfirmRequest | null>(null);
  const [draft, setDraft] = useState<(MemoryInput & { id?: string }) | null>(null);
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
  if (!overview) return retry || <p role="status">{t("common:loading")}</p>;

  const blocked = project && !overview.global_enabled;
  const enabled = !blocked && overview.enabled;
  const matches = overview.facts.filter((fact) => (!pinned || fact.pinned)
    && (!kind || fact.kind === kind)
    && [fact.text, fact.why].some((v) => v?.toLowerCase().includes(query.trim().toLowerCase())));
  const reset = () => {
    setQuery("");
    setPinned(false);
    setKind(null);
  };
  const open = (fact?: MemoryFact) => {
    setFailure("");
    setDraft(fact ? { ...fields(fact), id: fact.id } : blank);
  };
  const save = (input: MemoryInput, id?: string) => run(async () => {
    const fact = await API.saveMemoryFact(scope, fields(input), id);
    if (!id) reset();
    setDraft(null);
    replace({ ...overview, facts: [fact, ...overview.facts.filter((f) => f.id !== fact.id)]
      .sort((a, b) => Number(b.pinned) - Number(a.pinned)) });
  });
  const remove = (fact: MemoryFact) => setConfirm({
    title: t("agent_memory_delete"), description: fact.text, confirmLabel: t("common:delete"),
    run: async () => {
      await API.deleteMemoryFact(scope, fact.id);
      replace({ ...overview, facts: overview.facts.filter((f) => f.id !== fact.id) });
    },
  });
  const add = <Button onClick={() => open()} disabled={busy}><Plus aria-hidden />{t("agent_memory_add")}</Button>;
  const alert = failure && <p role="alert" className="text-sm text-destructive">{failure}</p>;
  return (
    <section className="flex min-w-0 flex-col gap-5">
      <header className="surface-island flex items-center gap-4 p-5">
        <span className={cn("grid size-10 shrink-0 place-items-center rounded-xl",
          enabled ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground")}>
          <Brain aria-hidden className="size-5" />
        </span>
        <div className="min-w-0 flex-1">
          <h2 className="text-base font-semibold">{title}</h2>
          <p className="mt-1 text-sm leading-relaxed text-muted-foreground">
            {t(project ? "agent_memory_project_desc" : "agent_memory_user_desc")}
          </p>
        </div>
        <Switch aria-label={title} checked={enabled} disabled={busy || blocked}
          onCheckedChange={(next) => void run(async () => {
            replace(await API.setMemoryEnabled(scope, next));
            reset();
          })} />
      </header>
      {retry}
      {!draft && alert}
      {!enabled || !overview.facts.length ? (
        <div className="flex flex-col items-center gap-3 px-5 py-14 text-center">
          {enabled ? <BookOpen aria-hidden className="size-8 text-primary" /> : <CirclePause aria-hidden className="size-8 text-muted-foreground" />}
          <h3 className="font-medium">{t(enabled ? "agent_memory_empty" : blocked ? "agent_memory_blocked" : "agent_memory_off")}</h3>
          <p className="mb-2 max-w-sm text-sm text-muted-foreground">
            {t(enabled ? "agent_memory_example" : blocked ? "agent_memory_blocked_hint" : "agent_memory_off_hint")}
          </p>
          {enabled && add}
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
            <Button size="sm" variant="ghost" aria-pressed={pinned}
              className={cn("ml-auto rounded-full", pinned ? "bg-primary/12 text-primary" : "text-muted-foreground")}
              onClick={() => setPinned(!pinned)}>
              <Pin aria-hidden className={pinned ? "fill-current" : ""} />{t("agent_memory_pinned")}
            </Button>
          </div>
          {!matches.length && (
            <div className="py-10 text-center text-sm text-muted-foreground">
              <p>{t("agent_memory_no_matches")}</p>
              <Button variant="link" onClick={reset}>{t("agent_memory_reset")}</Button>
            </div>
          )}
          {matches.map((fact) => (
            <article key={fact.id} className="surface-island flex items-start gap-2 px-4 py-3.5">
              <div className="min-w-0 flex-1 self-center">
                <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1.5">
                  <span className={cn("rounded-md px-2 py-1 text-xs font-medium",
                    fact.pinned ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground")}>
                    {t(`agent_memory_${fact.kind}`)}
                  </span>
                  <div className="min-w-[min(12rem,100%)] flex-1 wrap-anywhere">
                    <p className="text-sm leading-6 font-medium whitespace-pre-wrap">{fact.text}</p>
                    {fact.why && <p className="mt-1 text-[13px] leading-5 text-muted-foreground">{fact.why}</p>}
                  </div>
                </div>
              </div>
              <div className="flex shrink-0 items-center text-muted-foreground">
                <Button size="icon" variant="ghost" disabled={busy} aria-pressed={fact.pinned}
                  aria-label={t(fact.pinned ? "agent_memory_unpin" : "agent_memory_pin")}
                  title={t(fact.pinned ? "agent_memory_unpin" : "agent_memory_pin")}
                  onClick={() => void save({ ...fact, pinned: !fact.pinned }, fact.id)}>
                  <Pin aria-hidden className={fact.pinned ? "fill-primary text-primary" : ""} />
                </Button>
                <Button variant="ghost" size="icon" disabled={busy} aria-label={t("common:edit")} title={t("common:edit")}
                  onClick={() => open(fact)}><Pencil aria-hidden /></Button>
                <Button variant="ghost" size="icon" disabled={busy} aria-label={t("common:delete")} title={t("common:delete")}
                  className="hover:text-destructive" onClick={() => remove(fact)}><Trash2 aria-hidden /></Button>
              </div>
            </article>
          ))}
        </div>
      )}
      <MemoryConfirmDialog request={confirm} onClose={() => setConfirm(null)} />
      <Dialog open={!!draft} onOpenChange={(next) => {
        if (!next && !busy) { setDraft(null); setFailure(""); }
      }}>
        <DialogContent>
          {draft && <>
            <DialogHeader>
              <DialogTitle>{t(draft.id ? "agent_memory_edit" : "agent_memory_add")}</DialogTitle>
            </DialogHeader>
            <DialogBody>
              <div className="flex flex-col gap-4">
                <label className="flex flex-col gap-2">{t("agent_memory_text")}
                  <Textarea value={draft.text} disabled={busy} onChange={(e) => setDraft({ ...draft, text: e.target.value })} />
                </label>
                <fieldset className="flex flex-wrap gap-1" disabled={busy}>
                  <legend className="mb-2">{t("agent_memory_kind")}</legend>
                  <KindPills value={draft.kind} onChange={(next) => setDraft({ ...draft, kind: next })} />
                </fieldset>
                <label className="flex flex-col gap-2">{t("agent_memory_why")}
                  <Input value={draft.why ?? ""} disabled={busy} onChange={(e) => setDraft({ ...draft, why: e.target.value || null })} />
                </label>
                <label className="flex items-center gap-3">
                  <Switch checked={draft.pinned} disabled={busy} onCheckedChange={(next) => setDraft({ ...draft, pinned: next })} />
                  {t("agent_memory_pin")}
                </label>
                {alert}
              </div>
            </DialogBody>
            <DialogFooter>
              <Button variant="outline" disabled={busy} onClick={() => { setDraft(null); setFailure(""); }}>{t("common:cancel")}</Button>
              <Button disabled={!draft.text.trim() || busy} onClick={() => void save(draft, draft.id)}>{t("common:save")}</Button>
            </DialogFooter>
          </>}
        </DialogContent>
      </Dialog>
    </section>
  );
}
