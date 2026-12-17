import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowDown, ArrowRight, ArrowUp, MoreHorizontal, Pencil, Plus, Trash2 } from "lucide-react";
import { episodesApi } from "@/api/episodes";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import type { EpisodeMeta } from "@/types";
import { episodeDisplayName } from "@/utils/episode-display";
import { errMsg } from "@/utils/async";
import { useStudio } from "./studio-context";
import { switchEpisode } from "./studio-location";

export function NewEpisode({ variant = "icon" }: { variant?: "icon" | "card" }) {
  const { t } = useTranslation("dashboard");
  const { location, go } = useStudio();
  const confirmLeave = useConfirmLeave();
  const [busy, setBusy] = useState(false);
  async function create() {
    const { project } = location;
    setBusy(true);
    try {
      const { episode } = await episodesApi.createEpisode(project, {});
      if (await refreshAfterWrite(project, t) === "success" && useProjectsStore.getState().currentProjectName === project) {
        go({ ...switchEpisode(location, episode), stage: "script" });
      }
    } catch (error) {
      useAppStore.getState().pushToast(t("episode_create_failed", { message: errMsg(error) }), "error");
    } finally { setBusy(false); }
  }
  const onClick = () => confirmLeave(() => void create());
  if (variant === "card") {
    return <button type="button" disabled={busy} onClick={onClick} aria-label={t("source_first")}
      className="sg-card-interactive flex cursor-pointer flex-col gap-1 rounded-2xl border bg-card p-4 text-left shadow-2xs hover:border-primary/60 focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-wait disabled:opacity-50">
      <span className="flex w-full items-center justify-between gap-2 text-sm font-semibold">
        {t("source_first")}<ArrowRight aria-hidden className="size-4 shrink-0" />
      </span>
      <span className="text-xs leading-relaxed text-muted-foreground">{t("source_first_hint")}</span>
    </button>;
  }
  const label = t("source_new");
  return <Button variant="ghost" size="icon-xs" aria-label={label} title={label} disabled={busy} onClick={onClick}>
    <Plus />
  </Button>;
}

export function EpisodeActions({ episodes, index }: { episodes: EpisodeMeta[]; index: number }) {
  const { t } = useTranslation("dashboard");
  const { location, go, dismissReturn } = useStudio();
  const confirmLeave = useConfirmLeave();
  const { episode, title } = episodes[index];
  const name = episodeDisplayName(episodes, episode, t);
  const [draft, setDraft] = useState<string>();
  const [impact, setImpact] = useState<{ revision: string; text: string }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const close = () => { setImpact(undefined); setDraft(undefined); setError(""); };
  async function act(action: "up" | "down" | "rename" | "delete") {
    const { project } = location;
    setBusy(true);
    setError("");
    try {
      if (action === "delete") {
        const result = await episodesApi.deleteEpisode(project, episode, impact?.revision);
        if (result.status === "confirmation_required") {
          if (impact) setError(t("episode_delete_changed"));
          setImpact(result.impact);
          return;
        }
        dismissReturn();
        if (location.episode === episode) go({ ...location, view: "source", episode: null, selection: null }, { replace: true });
      } else if (action === "rename") {
        await episodesApi.updateEpisodeTitle(project, episode, draft?.trim() ?? "");
      } else {
        const after = episodes[action === "up" ? index - 2 : index + 1]?.episode ?? null;
        await episodesApi.moveEpisode(project, episode, after);
      }
      close();
      await refreshAfterWrite(project, t);
    } catch (e) {
      if (draft !== undefined || impact) setError(errMsg(e));
      else useAppStore.getState().pushToast(errMsg(e), "error");
    } finally { setBusy(false); }
  }
  return <>
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="ghost" size="icon-xs" disabled={busy}
        className="shrink-0 [@media(hover:hover)]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 aria-expanded:opacity-100"
        aria-label={t("episode_menu_label", { name })} />}><MoreHorizontal /></DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onClick={() => setDraft(title)}><Pencil />{t("lobby_card_rename")}</DropdownMenuItem>
        <DropdownMenuItem disabled={!index} onClick={() => void act("up")}><ArrowUp />{t("episode_menu_move_earlier")}</DropdownMenuItem>
        <DropdownMenuItem disabled={index === episodes.length - 1} onClick={() => void act("down")}><ArrowDown />{t("episode_menu_move_later")}</DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem variant="destructive" onClick={() => confirmLeave(() => void act("delete"))}><Trash2 />{t("common:delete")}</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
    {(!!impact || draft !== undefined) && <Dialog open onOpenChange={open => { if (!open && !busy) close(); }}>
      <DialogContent>
        <DialogHeader><DialogTitle>{impact ? t("episode_delete_title", { name }) : t("studio_edit_title")}</DialogTitle></DialogHeader>
        <DialogBody>
          {error && <p role="alert" className="mb-2 text-warn">{error}</p>}
          {impact ? <p className="whitespace-pre-wrap wrap-anywhere">{impact.text}</p> :
            <Input aria-label={t("episode_create_title_label")} maxLength={200} value={draft ?? ""} disabled={busy}
              onChange={e => setDraft(e.target.value)} />}
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" disabled={busy} onClick={close}>{t("common:cancel")}</Button>
          <Button variant={impact ? "destructive" : "default"} disabled={busy} onClick={() => void act(impact ? "delete" : "rename")}>
            {impact ? t("common:delete") : t("common:save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>}
  </>;
}
