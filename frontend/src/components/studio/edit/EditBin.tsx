import { useEffect, useMemo, useRef, useState } from "react";
import { cn } from "cn";
import { useTranslation } from "react-i18next";
import { Loader2, Music, Pause, Play, Plus, Upload } from "lucide-react";
import { useLocation } from "wouter";
import { useHistoryState } from "wouter/use-browser-location";
import { API } from "@/api";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import type { ProjectBgm } from "@/types/edit-timeline";
import { errMsg } from "@/utils/async";
import { useStudio } from "../studio-context";
import { buildStudioPath } from "../studio-location";
import { useEpisodeScript } from "../shots/episode-shots";
import { useEditSession } from "./edit-session";
import { formatSeconds, timecode } from "./timeline-format";

/**
 * 剪辑素材库：本集镜头与项目 BGM。新增镜头只出现在这里，由作者插入；插到选中片段之后，未选中时接在末尾。
 * 窄态把音乐入口放在缩略图之前，长镜头列表也不用翻到底。
 */
export function EditBin() {
  const { t } = useTranslation("dashboard");
  const { layout } = useStudio();
  const { view } = useEditSession();
  const narrow = layout.bin === "narrow";
  const [tab, setTab] = useState<"media" | "audio">("media");
  const audio = !narrow && tab === "audio";
  return <div className="flex flex-col gap-2">
    {!narrow && <SegmentedControl label={t("studio_bin")} value={tab} onChange={setTab} className="w-full [&_button]:flex-1"
      options={[{ value: "media", label: t("edit_media") }, { value: "audio", label: t("edit_audio") }]} />}
    {view && <BgmLibrary narrow={narrow} visible={audio} show={() => setTab("audio")} />}
    {!audio && <ShotList narrow={narrow} />}
  </div>;
}

function useInsertPoint(): string | null {
  const { view, selection } = useEditSession();
  if (!view) return null;
  if (selection?.kind === "clip" && view.readout.clips.some((clip) => clip.id === selection.id)) return selection.id;
  return view.readout.clips.at(-1)?.id ?? null;
}

function ShotList({ narrow }: { narrow: boolean }) {
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const { shots } = useEpisodeScript();
  const fingerprint = useProjectsStore((s) => s.getAssetFingerprint);
  const after = useInsertPoint();
  const used = useMemo(() => new Set(session.view?.readout.clips.map((clip) => clip.unit_id)), [session.view]);
  const disabled = !session.view || session.readOnly || session.saving || !!session.draft || !!session.subtitleInput || !!session.numericInput;
  const insert = (unitId: string) =>
    void session.commit(t("edit_summary_insert", { unit: unitId }), [{ op: "insert", unit_id: unitId, after }]);
  if (!shots.length) return narrow ? null : <p className="text-xs text-muted-foreground">{t("edit_bin_no_shots")}</p>;
  return (
    <section aria-label={t("edit_bin_shots")}>
      {narrow ? null : <h3 className="mb-1 text-xs font-medium text-muted-foreground">{t("edit_bin_shots")}</h3>}
      <ul className={narrow ? "grid gap-2" : "grid grid-cols-2 gap-2"}>
        {shots.map((shot) => {
          const thumb = shot.thumbnail ? API.getFileUrl(session.project, shot.thumbnail, fingerprint(shot.thumbnail), { width: 160 }) : null;
          const label = t("edit_bin_insert", { unit: shot.id });
          return (
            <li key={shot.id} title={shot.excerpt} draggable={!disabled}
              onDragStart={(event) => {
                event.dataTransfer.effectAllowed = "copy";
                event.dataTransfer.setData("application/x-arcreel-shot", shot.id);
              }}
              className={cn("group relative overflow-hidden rounded-lg bg-muted/50", disabled ? "opacity-60" : "cursor-grab active:cursor-grabbing")}>
              <span className={cn("relative block overflow-hidden rounded-lg bg-muted", narrow ? "aspect-square" : "aspect-video")}>
                {thumb ? <img src={thumb} draggable={false} loading="lazy" alt="" className="size-full object-cover" /> :
                  <span className="edit-strip absolute inset-0 grid place-items-center truncate pb-3 text-xs text-white">{shot.id}</span>}
                {!!shot.row.duration_seconds && <span className="absolute right-1 bottom-1 rounded bg-black/70 px-1 text-xs text-white tabular-nums">
                  {formatSeconds(shot.row.duration_seconds)}s
                </span>}
              </span>
              {!narrow && <span className="block p-1 text-xs">
                <span className="block truncate font-medium">{shot.id} {!used.has(shot.id) && <span className="text-primary">{t("edit_view_unused")}</span>}</span>
                <span className="block truncate text-muted-foreground">{shot.excerpt}</span>
              </span>}
              <button type="button" disabled={disabled} title={label} aria-label={label} data-bin-shot={shot.id}
                onClick={() => insert(shot.id)}
                className="edit-insert focus-ring absolute top-1 left-1 grid size-7 cursor-pointer place-items-center rounded-md bg-black/70 text-white hover:bg-black/90 disabled:cursor-not-allowed">
                <Plus aria-hidden className="size-4" />
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function BgmLibrary({ narrow, visible, show }: { narrow: boolean; visible: boolean; show: () => void }) {
  const audio = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState<string>();
  const { t } = useTranslation("dashboard");
  const session = useEditSession();
  const { location } = useStudio();
  const [, navigate] = useLocation();
  const musicTarget = useHistoryState<{ openMusicAt?: string } | null>()?.openMusicAt;
  const href = buildStudioPath(location);
  const returning = musicTarget === href;
  const [tracks, setTracks] = useState<ProjectBgm[] | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [reload, setReload] = useState(0);
  if (playing && !(narrow ? open : visible)) setPlaying(undefined);
  // 离开拦截放行后，由目标地址的音乐库消费这一次请求。后退、刷新不会再次打开。
  if (returning && open !== narrow) setOpen(narrow);
  useEffect(() => {
    if (returning) {
      if (!narrow) show();
      navigate(href, { replace: true });
    }
  }, [href, returning, navigate, narrow, show]);
  useEffect(() => {
    const player = audio.current;
    return () => { if (player && !player.paused) player.pause(); };
  }, [visible, open, narrow]);
  useEffect(() => {
    if (returning) return;
    const controller = new AbortController();
    API.listProjectBgm(session.project, { signal: controller.signal }).then(
      (result) => setTracks(result.bgm),
      (error: unknown) => {
        if (!controller.signal.aborted) setMessage(errMsg(error));
      },
    );
    return () => controller.abort();
  }, [session.project, reload, returning]);
  const duration = session.view?.readout.duration ?? 0;
  const disabled = !session.view || session.readOnly || session.saving || !!session.draft || !!session.subtitleInput || !!session.numericInput || duration <= 0;
  const place = (track: ProjectBgm) => {
    const at = Math.min(session.playhead(), Math.max(duration - 0.001, 0));
    void session.commit(t("edit_summary_bgm_insert", { name: track.name }), [{ op: "insert_bgm", bgm_id: track.id, start: Number(at.toFixed(3)) }]);
  };
  const upload = async (file: File) => {
    const report = (text: string, tone: "success" | "error" | "warning") => {
      if (input.current) {
        setMessage(text);
      } else {
        // 上传不会随切换阶段或关闭窄栏浮层取消。仅由作者主动返回。
        useAppStore.getState().pushNotification(text, tone, {
          action: {
            label: t("edit_bin_music"),
            onClick: () => {
              const target = buildStudioPath({ ...location, session: null, approvalId: null });
              navigate(target, { state: { openMusicAt: target } });
            },
          },
        });
      }
    };
    setUploading(true);
    setMessage(null);
    try {
      const result = await API.uploadBgm(session.project, file);
      const refreshed = await refreshAfterWrite(session.project, t, { scope: { episodes: [session.episode] } });
      setReload((n) => n + 1);
      if (refreshed === "success") report(t("edit_bgm_uploaded", { name: result.bgm.name }), "success");
      else if (!input.current) report(t("common:write_refresh_failed"), "warning");
    } catch (error) {
      report(t("edit_view_bgm_upload_failed", { message: errMsg(error) }), "error");
    } finally {
      setUploading(false);
    }
  };
  const library = (
    <section aria-label={t("edit_bin_music")}>
      <div className="mb-1 flex items-center gap-1">
        <h3 className="flex-1 text-xs font-medium text-muted-foreground">{t("edit_bin_music")}</h3>
        {session.readOnly ? null : (
          <Button variant="ghost" size="icon-sm" disabled={uploading} aria-label={t("edit_view_bgm_upload")} title={t("edit_view_bgm_upload")} onClick={() => input.current?.click()}>
            {uploading ? <Loader2 aria-hidden className="animate-spin" /> : <Upload aria-hidden />}
          </Button>
        )}
        <input
          ref={input}
          type="file"
          accept=".mp3,.wav,.m4a,audio/mpeg,audio/wav,audio/mp4"
          hidden
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) void upload(file);
          }}
        />
      </div>
      {message ? <p role="status" className="mb-1 wrap-anywhere text-xs text-muted-foreground">{message}</p> : null}
      {tracks?.length === 0 ? <p className="text-xs text-muted-foreground">{t("edit_bin_no_music")}</p> : null}
      {/* eslint-disable-next-line jsx-a11y/media-has-caption -- 仅用于试听用户上传的背景音乐，没有字幕轨。 */}
      <audio ref={audio} onPause={() => setPlaying(undefined)} onEnded={() => setPlaying(undefined)} />
      <ul className="divide-y divide-border/50">
        {tracks?.map((track) => (
          <li key={track.id} className="group flex min-w-0 items-center gap-1 rounded-lg py-1.5 hover:bg-muted/50">
            <Button variant="ghost" size="icon-sm" aria-label={t("edit_audition", { name: track.name })}
              aria-pressed={playing === track.id} onClick={() => {
                const player = audio.current;
                if (!player) return;
                if (playing === track.id && !player.paused) return player.pause();
                player.src = API.getFileUrl(session.project, track.path, null);
                const src = player.src;
                void player.play().then(() => {
                  if (audio.current === player && player.src === src && !player.paused) setPlaying(track.id);
                }, (error: unknown) => {
                  if (audio.current === player && player.src === src && (error as DOMException).name !== "AbortError") setMessage(errMsg(error));
                });
              }}>
              {playing === track.id ? <Pause /> : <Play />}
            </Button>
            <span title={track.name} className="min-w-0 flex-1 truncate text-xs font-medium">{track.name}</span>
            <span className="text-xs text-muted-foreground tabular-nums">{timecode(Math.round(track.duration))}</span>
            <button
              type="button"
              disabled={disabled}
              aria-label={t("edit_bin_place_music", { name: track.name })}
              title={t("edit_bin_place_music", { name: track.name })}
              data-bin-bgm={track.id}
              onClick={() => place(track)}
              className="edit-insert focus-ring grid size-7 shrink-0 cursor-pointer place-items-center rounded-md hover:bg-muted disabled:cursor-not-allowed"
            >
              <Plus aria-hidden className="size-4" />
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
  if (!narrow) return visible ? library : null;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={<Button variant="ghost" size="icon" className="self-center" />}
        aria-label={t("edit_bin_music")}
        title={t("edit_bin_music")}
      >
        <Music aria-hidden />
      </PopoverTrigger>
      <PopoverContent side="right" align="start" aria-label={t("edit_bin_music")} className="glass-surface">
        {library}
      </PopoverContent>
    </Popover>
  );
}
