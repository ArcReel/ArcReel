import {
  formatSayTag,
  hasSpokenText,
  humanizePromptText,
  isSpeechMark,
  lineSpeechMarks,
  normalizePromptSource,
  speakerReferenceOf,
  splitScriptLines,
  splitSpeechLine,
} from "@/utils/reference-mentions";
import type { SourceAnchor } from "@/types/projects/script-shared";
import type { EpisodeScript, ProjectData } from "@/types";

export type Kind = "segments" | "scenes" | "shots" | "video_units";
export type Shot = Record<string, unknown> & {
  duration_seconds?: number | null;
  voiceover?: string;
  end_frame_image?: string | null;
  section?: string;
  note?: string | null;
  text?: string;
  novel_text?: string;
  scene_description?: string;
  voiceover_text?: string;
  source_text?: string;
  source_anchor?: SourceAnchor;
  image_prompt?: string | null;
  video_prompt?: string | null;
  image_model?: string | null;
  video_model?: string | null;
  image_resolution?: string | null;
  video_resolution?: string | null;
};

export const shapes = {
  segments: { id: "segment_id", body: "novel_text", cast: "characters_in_segment" },
  scenes: { id: "scene_id", body: "scene_description", cast: "characters_in_scene" },
  shots: { id: "shot_id", body: "voiceover_text", cast: "characters_in_shot" },
  video_units: { id: "unit_id", body: "text", cast: null },
} as const;

export function shotAssetFields(kind: Kind) {
  const { cast } = shapes[kind];
  if (!cast) return [];
  return [
    { key: cast, label: "script_characters" },
    { key: "scenes", label: "script_scenes" },
    { key: "props", label: "script_props" },
    ...(kind === "shots" ? [{ key: "products_in_shot", label: "script_products_in_shot" }] : []),
  ];
}

export function kindOf(project: ProjectData, script?: EpisodeScript): Kind {
  if (script && "video_units" in script) return "video_units";
  if (script) return "segments" in script ? "segments" : "shots" in script ? "shots" : "scenes";
  if (project.generation_mode === "reference_video") return "video_units";
  return project.content_mode === "ad" ? "shots" : project.content_mode === "drama" ? "scenes" : "segments";
}

export function rows(script: EpisodeScript | undefined, kind: Kind): Shot[] {
  return (script as Partial<Record<Kind, Shot[]>> | undefined)?.[kind] ?? [];
}

/** 相对原稿实际改动的字段；改了又改回不算改动，缺省与 null 视为相同。 */
export function changedFields(original: Shot, part: Shot): Shot {
  const normalize = (key: string, val: unknown) => (key === "voiceover" ? (val ?? "") : (val ?? null));
  return Object.fromEntries(
    Object.entries(part).filter(([key, value]) => JSON.stringify(normalize(key, value)) !== JSON.stringify(normalize(key, original[key]))),
  );
}

export function identity(shot: Shot, kind: Kind) {
  return String(shot[shapes[kind].id]);
}

export function blank(kind: Kind, excerpt = ""): Shot {
  const { body, cast } = shapes[kind];
  return {
    [body]: kind === "shots" ? "" : excerpt,
    duration_seconds: null,
    ...(kind === "segments" ? {} : { source_text: excerpt }),
    ...(kind === "video_units" || kind === "scenes" ? { voiceover: "" } : {}),
    ...(kind === "shots" ? { section: "", products_in_shot: [] } : {}),
    ...(cast ? { [cast]: [], scenes: [], props: [], image_prompt: null, video_prompt: null } : {}),
  };
}

export function textFor(shot: Shot, kind: Kind): string {
  const rawBody = shot[shapes[kind].body];
  const formattedBody =
    kind === "video_units" && typeof rawBody === "string"
      ? humanizePromptText(rawBody, { formatMentions: true })
      : rawBody;
  const inlineVideoLines =
    kind !== "video_units" && shot.video_prompt
      ? splitScriptLines(shot.video_prompt).flatMap((line) =>
          lineSpeechMarks(line).map((mark) => `${speakerReferenceOf(mark)} · ${mark.text}`),
        )
      : [];
  return (
    [formattedBody, shot.voiceover, ...inlineVideoLines].filter(Boolean).join("\n") ||
    shot.image_prompt ||
    shot.source_text ||
    ""
  );
}

const SENTENCE_END_SPLIT_RE = /(?<=[。！？.!?\n])/u;

function splitAtNonBlankMidpoint(units: string[]): [string, string] | null {
  const nonBlank = units.flatMap((unit, index) => (hasSpokenText(unit) ? [index] : []));
  if (nonBlank.length <= 1) return null;
  const half = Math.ceil(nonBlank.length / 2);
  let splitAfter = nonBlank[half - 1];
  const nextNonBlank = nonBlank[half];
  while (splitAfter + 1 < nextNonBlank && !hasSpokenText(units[splitAfter + 1])) {
    splitAfter += 1;
  }
  return [units.slice(0, splitAfter + 1).join(""), units.slice(splitAfter + 1).join("")];
}

function halve(rawText: string): [string, string] {
  const text = normalizePromptSource(rawText);
  return (
    splitAtNonBlankMidpoint(text.split(SENTENCE_END_SPLIT_RE)) ??
    splitAtNonBlankMidpoint(Array.from(text)) ?? [text, ""]
  );
}

function splitPromptText(rawText: string): [string, string] {
  const lines = splitScriptLines(rawText);
  const nonBlankIndices = lines.flatMap((line, index) => (hasSpokenText(line) ? [index] : []));
  if (nonBlankIndices.length > 1) {
    const splitAfter = nonBlankIndices[Math.ceil(nonBlankIndices.length / 2) - 1];
    return [lines.slice(0, splitAfter + 1).join("\n") + "\n", lines.slice(splitAfter + 1).join("\n")];
  }
  const activeLine = nonBlankIndices.length === 1 ? lines[nonBlankIndices[0]] : normalizePromptSource(rawText);
  const parts = splitSpeechLine(activeLine);
  const firstMarkIndex = parts.findIndex(isSpeechMark);
  if (firstMarkIndex < 0) return activeLine.includes("@[") ? [activeLine, ""] : halve(activeLine);
  const markCount = parts.filter(isSpeechMark).length;
  const before = parts
    .slice(0, firstMarkIndex)
    .map((part) => (typeof part === "string" ? part : part.raw))
    .join("");
  const after = parts
    .slice(firstMarkIndex + 1)
    .map((part) => (typeof part === "string" ? part : part.raw))
    .join("");
  const mark = parts[firstMarkIndex];
  if (!isSpeechMark(mark)) return [activeLine, ""];
  if (markCount > 1) {
    return [before + mark.raw, after];
  }
  const [a, b] = halve(mark.text);
  if (!hasSpokenText(b) && !hasSpokenText(after) && hasSpokenText(before)) {
    return [before, mark.raw + after];
  }
  const who = speakerReferenceOf(mark);
  const first = hasSpokenText(a) ? formatSayTag(who, a) : a;
  const second = hasSpokenText(b) ? formatSayTag(who, b) : b;
  return [before + first, second + after];
}

function joinVisualPieces(pieces: string[]): string {
  let out = "";
  for (const piece of pieces) {
    if (!piece) continue;
    if (out && /[A-Za-z0-9._%+-]$/u.test(out) && piece.startsWith("@")) {
      out += " ";
    }
    out += piece;
  }
  return out.trimEnd();
}

function stripInlineSpeech(rawText: string): string {
  return splitScriptLines(rawText)
    .map((line) =>
      joinVisualPieces(
        splitSpeechLine(line).filter((part): part is string => typeof part === "string"),
      ),
    )
    .filter((line) => hasSpokenText(line))
    .join("\n");
}

export function splitDuration(duration: Shot["duration_seconds"], index: number) {
  if (!duration || duration <= 1) return null;
  return index === 0 ? Math.ceil(duration / 2) : Math.floor(duration / 2);
}

export function splitShot(shot: Shot, kind: Kind): Shot[] {
  const { body } = shapes[kind];
  const parts: Shot[] = [0, 1].map((i) => ({
    ...shot,
    needs_replan: false,
    duration_seconds: splitDuration(shot.duration_seconds, i),
  }));
  const text = shot[body] ?? "";
  const hasInlineSpeech =
    kind === "video_units"
      ? splitScriptLines(text).some((line) => lineSpeechMarks(line).length > 0)
      : Boolean(shot.video_prompt && splitScriptLines(shot.video_prompt).some((line) => lineSpeechMarks(line).length > 0));
  const hasVoiceover = Boolean(shot.voiceover && hasSpokenText(shot.voiceover));

  if (kind === "video_units") {
    if (hasInlineSpeech && hasVoiceover) {
      parts[0][body] = text;
      parts[0].voiceover = "";
      const visualOnly = stripInlineSpeech(text);
      if (hasSpokenText(visualOnly)) {
        parts[1][body] = visualOnly;
      } else {
        parts[1][body] = "";
        parts[1].pending_authoring = true;
        parts[1].needs_replan = true;
      }
      parts[1].voiceover = shot.voiceover;
      return parts;
    }
    if (hasVoiceover && shot.voiceover) {
      const [voFirst, voSecond] = halve(shot.voiceover);
      parts[0].voiceover = voFirst || "";
      parts[1].voiceover = voSecond || "";
    }
    [parts[0][body], parts[1][body]] = splitPromptText(text);
    return parts;
  }

  if (hasInlineSpeech && shot.video_prompt) {
    if (kind === "segments") {
      const visualOnly = stripInlineSpeech(shot.video_prompt);
      const cleanVp = hasSpokenText(visualOnly) ? visualOnly : shot.image_prompt || "镜头延续";
      parts[0].video_prompt = cleanVp;
      parts[1].video_prompt = cleanVp;
      [parts[0][body], parts[1][body]] = halve(text);
      return parts;
    }
    const hasAdNarrator = body === "voiceover_text" && hasSpokenText(text);
    if (hasVoiceover || hasAdNarrator) {
      parts[0].video_prompt = shot.video_prompt;
      const visualOnly = stripInlineSpeech(shot.video_prompt);
      parts[1].video_prompt = hasSpokenText(visualOnly)
        ? visualOnly
        : shot.image_prompt || shot.scene_description || "镜头延续";
      if (body === "voiceover_text") {
        parts[0][body] = "";
        parts[1][body] = text;
      } else {
        parts[0].voiceover = "";
        parts[1].voiceover = shot.voiceover;
        [parts[0][body], parts[1][body]] = halve(text);
      }
      return parts;
    }
    const [vp0, vp1] = splitPromptText(shot.video_prompt);
    parts[0].video_prompt = vp0 || null;
    parts[1].video_prompt = vp1 || null;
    if (body !== "voiceover_text") {
      [parts[0][body], parts[1][body]] = halve(text);
    }
    return parts;
  }

  if (hasVoiceover && shot.voiceover) {
    const [voFirst, voSecond] = halve(shot.voiceover);
    parts[0].voiceover = voFirst || "";
    parts[1].voiceover = voSecond || "";
  }
  [parts[0][body], parts[1][body]] = halve(text);
  return parts;
}
