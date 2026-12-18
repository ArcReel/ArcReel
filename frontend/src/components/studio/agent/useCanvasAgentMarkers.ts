import { useShallow } from "zustand/react/shallow";
import { useAssistantStore } from "@/stores/assistant-store";
import { normalizeScriptFile } from "@/stores/projects-store";
import type { ContentBlock } from "@/types";
import { useStudio, useStudioProject } from "../studio-context";

export type AgentMarker = "active" | "waiting";

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((id): id is string => typeof id === "string")
    : typeof value === "string" ? [value] : [];
}

// Project a single map per canvas. Streaming prose shouldn't re-render every thumbnail.
export function useCanvasAgentMarkers() {
  const { location } = useStudio();
  const project = useStudioProject();
  const file = project?.episodes?.find(row => row.episode === location.episode)?.script_file;
  return useAssistantStore(useShallow(state => {
    const marks = new Map<string, AgentMarker>();
    const mark = (input: Record<string, unknown>, status: AgentMarker) => {
      const type = input.asset_type ?? input.resource_type ?? input.type;
      const assets = typeof type === "string" && ["character", "scene", "prop", "product"].includes(type);
      const episode = input.episode_id ?? input.episode;
      const script = input.script ?? input.script_file;
      const sameEpisode = (episode == null || episode === location.episode)
        && (typeof script !== "string" || (file && normalizeScriptFile(script) === normalizeScriptFile(file)));
      const ids = [input.unit_ids, input.unit_id, input.shot_id, input.segment_ids, input.scene_ids, input.ids, input.resource_id];
      if (assets) ids.push(input.name, input.names);
      if (input.target && typeof input.target === "object" && "ids" in input.target) ids.push(input.target.ids);
      for (const list of [input.operations, input.edits]) {
        if (!Array.isArray(list)) continue;
        for (const op of list as unknown[]) {
          if (!op || typeof op !== "object") continue;
          if ("id" in op) ids.push(op.id);
          if ("after_id" in op) ids.push(op.after_id);
        }
      }
      for (const id of ids.flatMap(strings)) {
        if (id.includes("/")) marks.set(id, status);
        else if (assets) marks.set(`${type}/${id}`, status);
        else if (sameEpisode) marks.set(id, status);
      }
    };
    const scan = (blocks: ContentBlock[]) => {
      for (const block of blocks) {
        if (block.type !== "tool_use") continue;
        if (block.result === undefined && !block.is_error && block.input && /^mcp(?:__arcreel__|_arcreel_)/.test(block.name ?? "")) mark(block.input, "active");
        for (const turn of block.sub_turns ?? []) scan(turn.content);
      }
    };
    if (state.sessionStatus === "running") {
      for (let i = state.turns.length - 1; i >= 0; i--) {
        const turn = state.turns[i];
        if (turn.type === "user") {
          const status = state.pendingQuestion || state.pendingApprovals.length ? "waiting" : "active";
          for (const ref of (turn.uuid && state.submittedRefs[turn.uuid]) || []) {
            if (ref.kind === "shot" && ref.episode_id === location.episode) marks.set(ref.shot_id, status);
            if (ref.kind === "asset") marks.set(`${ref.asset_type}/${ref.asset_id}`, status);
          }
          break;
        }
        if (turn.type === "assistant") scan(turn.content);
      }
      if (state.draftTurn) scan(state.draftTurn.content);
    }
    for (const approval of state.pendingApprovals) {
      if (approval.tool_input) mark(approval.tool_input, "waiting");
      if (approval.estimate_request) mark({ ...approval.estimate_request }, "waiting");
    }
    return marks;
  }));
}
