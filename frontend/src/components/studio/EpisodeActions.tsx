import { createContext, type ReactNode, useContext, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowDown, ArrowUp, MoreHorizontal, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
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
import { buildStudioPath, isSessionChange, switchEpisode, type StudioLocation } from "./studio-location";

// 侧栏和原文页共用一次创建的回执。即使其中一个入口卸载，也只需重读项目。
function useEpisodeOperations() {
  const { t } = useTranslation("dashboard");
  const studio = useStudio();
  const latest = useRef<typeof studio | null>(studio);
  useLayoutEffect(() => {
    latest.current = studio;
    return () => { latest.current = null; };
  }, [studio]);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<{ episode: number; origin: StudioLocation }>();

  function atOrigin(origin: StudioLocation) {
    const current = latest.current;
    return current && isSessionChange(origin, buildStudioPath(current.location)) ? current : null;
  }

  async function create() {
    const origin = pending?.origin ?? studio.location;
    const { project } = origin;
    setBusy(true);
    try {
      const { episode } = pending ?? await episodesApi.createEpisode(project, {});
      setPending({ episode, origin });
      if (await refreshAfterWrite(project, t) !== "success") return;
      setPending(undefined);
      const current = atOrigin(origin);
      const store = useProjectsStore.getState();
      if (current && store.currentProjectName === project &&
          store.currentProjectData?.episodes.some(entry => entry.episode === episode)) {
        current.go({ ...switchEpisode(current.location, episode), stage: "script" });
      } else {
        useAppStore.getState().pushToast(t("episode_created"), "success");
      }
    } catch (error) {
      useAppStore.getState().pushToast(t("episode_create_failed", { message: errMsg(error) }), "error");
    } finally { setBusy(false); }
  }

  return { busy, retry: !!pending, create, atOrigin };
}

const EpisodeOperations = createContext<ReturnType<typeof useEpisodeOperations> | null>(null);

export function EpisodeActionsProvider({ children }: { children: ReactNode }) {
  const operations = useEpisodeOperations();
  return <EpisodeOperations.Provider value={operations}>{children}</EpisodeOperations.Provider>;
}

export function NewEpisode({ first = false }: { first?: boolean }) {
  const { t } = useTranslation("dashboard");
  const { busy, retry, create } = useContext(EpisodeOperations)!;
  const confirmLeave = useConfirmLeave();
  const label = retry ? t("common:refresh") : t(first ? "source_first" : "source_new");
  return <Button variant={first ? "outline" : "ghost"} size={first ? "default" : "icon-xs"}
    aria-label={label} title={label} disabled={busy} onClick={() => confirmLeave(() => void create())}>
    {first ? label : retry ? <RefreshCw /> : <Plus />}
  </Button>;
}

export function EpisodeActions({ episodes, index }: { episodes: EpisodeMeta[]; index: number }) {
  const { t } = useTranslation("dashboard");
  const { location } = useStudio();
  const { atOrigin } = useContext(EpisodeOperations)!;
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
        const current = atOrigin(location);
        if (!current) useAppStore.getState().pushToast(t("episode_deleted", { name }), "success");
        else {
          current.dismissReturn();
          if (current.location.episode === episode) {
            current.go({ ...current.location, view: "source", episode: null, selection: null }, { replace: true });
          }
        }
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
