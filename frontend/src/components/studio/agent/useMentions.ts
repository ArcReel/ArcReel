import { useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { draftRefKey, type DraftRef, useAssistantStore } from "@/stores/assistant-store";
import { normalizeScriptFile, useProjectsStore } from "@/stores/projects-store";
import { episodePosition } from "@/utils/episode-display";
import { identity, kindOf, rows, textFor } from "../script/content";

interface MentionToken {
  start: number;
  cursor: number;
  end: number;
  query: string;
}

export function useMentions(draftKey: string, current: DraftRef | null) {
  const { t } = useTranslation("dashboard");
  const listId = useId();
  const [token, setToken] = useState<MentionToken | null>(null);
  const caret = useRef<{ input: HTMLTextAreaElement; position: number } | null>(null);
  useLayoutEffect(() => {
    if (!caret.current) return;
    const { input, position } = caret.current;
    caret.current = null;
    input.setSelectionRange(position, position);
  }, [token]);
  const [index, setIndex] = useState(0);
  const references = useAssistantStore(s => s.composerDrafts[draftKey]?.references);
  const project = useProjectsStore(s => (token || references?.length) && s.currentProjectName && draftKey.startsWith(s.currentProjectName + ":") ? s.currentProjectData : null);
  const scripts = useProjectsStore(s => token && project ? s.currentScripts : null);
  const label = (ref: DraftRef) => {
    if (ref.kind === "asset") return t("studio_agent_ref_asset", { type: t(`studio_agent_ref_type_${ref.asset_type}`), id: ref.asset_id });
    const episode = episodePosition(project?.episodes ?? [], ref.episode_id) ?? ref.episode_id;
    if (ref.kind === "shot") return t("studio_agent_ref_shot", { episode, id: ref.shot_id });
    return t("studio_episode_number", { episode });
  };
  const candidates = useMemo(() => {
    const items = new Map<string, { ref: DraftRef; detail: string }>();
    const add = (ref: DraftRef, detail = "") => items.set(draftRefKey(ref), { ref, detail });
    if (current) add(current);
    if (project && scripts) {
      for (const { episode, title, script_file } of project.episodes) {
        add({ kind: "episode", episode_id: episode }, title);
        const file = normalizeScriptFile(script_file);
        const script = file ? scripts[file] : undefined;
        if (!script || script.episode !== episode) continue;
        const kind = kindOf(project, script);
        for (const row of rows(script, kind)) {
          add({ kind: "shot", episode_id: episode, shot_id: identity(row, kind) }, textFor(row, kind));
        }
      }
      for (const type of ["character", "scene", "prop", "product"] as const) {
        for (const id of Object.keys(project[`${type}s`] ?? {})) {
          add({ kind: "asset", asset_type: type, asset_id: id });
        }
      }
    }
    for (const ref of references ?? []) items.delete(draftRefKey(ref));
    return Array.from(items.values());
  }, [current, project, references, scripts]);
  const matches = token ? candidates.filter(({ ref, detail }) =>
    (label(ref) + " " + detail).toLocaleLowerCase().includes(token.query.toLocaleLowerCase())) : [];
  const active = matches[index] ?? matches[0];

  function update(value: string, cursor: number) {
    const match = value.slice(0, cursor).match(/(?:^|[^\w@])@([^\s@]*)$/u);
    const suffix = match ? value.slice(cursor).match(/^[^\s@]*/u)![0] : "";
    setToken(match ? { start: cursor - match[1].length - 1, cursor, end: cursor + suffix.length, query: match[1] } : null);
    setIndex(0);
    return !!match;
  }

  function select(ref: DraftRef, input: HTMLTextAreaElement) {
    if (!token) return;
    const store = useAssistantStore.getState();
    store.setComposerReference(draftKey, ref);
    const end = token.end + (token.start > 0 && input.value[token.start - 1] === " " && input.value[token.end] === " " ? 1 : 0);
    store.setComposerDraft(draftKey, input.value.slice(0, token.start) + input.value.slice(end), undefined, token.start);
    setToken(null);
    input.focus();
    caret.current = { input, position: token.start };
  }

  return { references, token, update, select, label, matches, active, listId, setIndex, setToken };
}
