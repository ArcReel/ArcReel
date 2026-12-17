import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { episodesApi } from "@/api/episodes";
import { ApiRequestError } from "@/api/errors";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import type { ProjectData } from "@/types";
import type { EpisodeSource, SourceKind } from "@/types/projects/episodes-view";
import { errMsg } from "@/utils/async";
import { useStudio, useStudioProject } from "../studio-context";
import { useScript } from "./useScriptManuscript";

interface Replacement {
  old_text: string;
  new_text: string;
}

// 与服务端 claim_story 一致，手写原文的集也会占用首次导入机会。
export function willGenerateStory(project: ProjectData | null) {
  return (
    !!project &&
    project.content_mode !== "ad" &&
    !project.story_initialized &&
    !Object.keys(project.overview ?? {}).length &&
    !project.whole_source_files?.length &&
    !project.episodes.some((episode) => episode.source_origin === "own")
  );
}

export function useSourceFeedback(project: string) {
  const { t } = useTranslation("dashboard");
  const [message, setMessage] = useState("");
  const [stale, setStale] = useState(false);

  // 有回执就清掉已提交的草稿。刷新失败时只提示重新加载，避免按旧进度重复写入。
  async function finish(success: string, warning?: string) {
    const refreshed = (await refreshAfterWrite(project, t)) === "success";
    setStale(!refreshed);
    setMessage([refreshed ? success : t("common:write_refresh_failed"), warning].filter(Boolean).join(" · "));
    return refreshed;
  }

  return { message, setMessage, stale, finish };
}

export function useEpisodeSource() {
  const { episode, allowNavigation, setSourceText, setSourceDirty } = useScript();
  const { t } = useTranslation("dashboard");
  const {
    location: { project },
  } = useStudio();
  const metadata = useStudioProject();
  const [base, setBase] = useState<EpisodeSource>();
  const [latest, setLatest] = useState<EpisodeSource>();
  const [text, setText] = useState("");
  const [sourceKind, setKind] = useState<SourceKind>("novel");
  const [{ selection, selectionEnd }, setSelection] = useState({ selection: "", selectionEnd: 0 });
  const select = useCallback((selection: string, selectionEnd = 0) => {
    setSelection({ selection, selectionEnd });
  }, []);
  const [patch, setPatch] = useState<Replacement>();
  const [busy, setBusy] = useState(false);
  const { message, setMessage, stale, finish } = useSourceFeedback(project);
  const textChanged = !!base && text !== base.text;
  const conflictingText = latest && textChanged && latest.text !== base?.text && latest.text !== text;
  const kindChanged = !!base && sourceKind !== base.source_kind;
  const editingText = textChanged || !!patch;
  const dirty = editingText || kindChanged;
  // null 表示不生成故事设定，空串表示尚无报价。
  const storyPrice: string | null = !base?.text && willGenerateStory(metadata) ? "" : null;

  function load(source: EpisodeSource) {
    setBase(source);
    setText(source.text);
    setKind(source.source_kind);
    setPatch(undefined);
    setSelection({ selection: "", selectionEnd: 0 });
    setLatest(undefined);
  }

  // 原文和选段始终基于这次实际读取的内容。其他窗口的推送不能单独推进草稿的修订。
  useEffect(() => {
    let active = true;
    void episodesApi.getEpisodeSource(project, episode).then(
      (source) => {
        if (active) load(source);
      },
      (error) => {
        if (active) setMessage(errMsg(error));
      },
    );
    return () => {
      active = false;
    };
  }, [project, episode, setMessage]);

  // 只有核对区的替换操作可以提交最新修订。普通保存和离开拦截仍使用原基线。
  async function save(reviewed?: EpisodeSource) {
    if (!base || busy || stale || latest !== reviewed || !dirty) return false;
    if (!text.trim()) {
      setMessage(t("episode_workspace_source_blank"));
      return false;
    }
    setMessage("");
    setBusy(true);
    try {
      const saved = await episodesApi.updateEpisodeSource(project, episode, {
        revision: (reviewed ?? base).revision,
        source_kind: kindChanged ? sourceKind : undefined,
        text: textChanged ? text : undefined,
        replacements: patch ? [patch] : undefined,
      });
      load(saved);
      return await finish(t("source_saved"), saved.overview_error);
    } catch (error) {
      setMessage(errMsg(error));
      if (error instanceof ApiRequestError && error.status === 409) {
        setLatest(await episodesApi.getEpisodeSource(project, episode).catch(() => undefined));
      }
      return false;
    } finally {
      setBusy(false);
    }
  }

  useLeaveGuard({
    dirty,
    saving: busy,
    save,
    saveLabel: t("common:save_and_leave") + (storyPrice ?? ""),
    allowNavigation,
    discard: () => base && load(base),
  });

  async function preview(input?: File) {
    if (!base || !input || busy || stale) return;
    if (editingText) {
      setMessage(t("shot_detail_save_first"));
      return;
    }
    setBusy(true);
    try {
      setText((await episodesApi.previewSource(project, input)).text);
      select("");
      setMessage("");
    } catch (error) {
      setMessage(errMsg(error));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => { setSourceText(text); }, [text, setSourceText]);
  useEffect(() => { setSourceDirty(dirty); }, [dirty, setSourceDirty]);

  return { base, latest, setBase, setLatest, text, setText, sourceKind, setKind, selection, selectionEnd, select,
    patch, setPatch, busy, message, setMessage, stale, dirty, textChanged, kindChanged, editingText,
    conflictingText, storyPrice, save, load, preview };
}
