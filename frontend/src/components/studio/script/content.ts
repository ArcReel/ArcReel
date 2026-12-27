import {
  escapePlainPromptText,
  formatSayTag,
  hasSpokenText,
  humanizePromptText,
  isSpeechMark,
  lineSpeechMarks,
  speakerReferenceOf,
  splitScriptLines,
  splitSpeechLine,
} from "@/utils/reference-mentions";
import type { SourceAnchor } from "@/types/projects/script-shared";
import type { EpisodeScript, ProjectData, Utterance } from "@/types";

export type Kind = "segments" | "scenes" | "shots" | "video_units";
export type Shot = Record<string, unknown> & {
  duration_seconds?: number | null;
  utterances?: Utterance[];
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
    ...(cast ? { [cast]: [], scenes: [], props: [], image_prompt: null, video_prompt: null, utterances: [] } : {}),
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
          lineSpeechMarks(line)
            .filter((mark) => Boolean(mark.speaker))
            .map((mark) => `${speakerReferenceOf(mark)} · ${mark.text}`),
        )
      : [];
  return (
    [
      formattedBody,
      shot.voiceover,
      ...inlineVideoLines,
      ...(shot.utterances ?? []).map((line) => (line.speaker ? line.speaker + " · " + line.text : line.text)),
    ]
      .filter(Boolean)
      .join("\n") ||
    shot.image_prompt ||
    shot.source_text ||
    ""
  );
}

// eslint-disable-next-line no-control-regex -- 对齐跨语言换行符集合
const SENTENCE_END_SPLIT_RE = /(?<=[。！？.!?\r\n\v\f\x1c-\x1e\x85\u2028\u2029])/u;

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

function halve(text: string): [string, string] {
  return (
    splitAtNonBlankMidpoint(text.split(SENTENCE_END_SPLIT_RE)) ??
    splitAtNonBlankMidpoint(Array.from(text)) ?? [text, ""]
  );
}

function splitReference(text: string) {
  const lines = splitScriptLines(text);
  const nonBlankIndices = lines.flatMap((line, index) => (hasSpokenText(line) ? [index] : []));
  if (nonBlankIndices.length > 1) {
    const splitAfter = nonBlankIndices[Math.ceil(nonBlankIndices.length / 2) - 1];
    return [lines.slice(0, splitAfter + 1).join("\n") + "\n", lines.slice(splitAfter + 1).join("\n")];
  }
  const activeLine = nonBlankIndices.length === 1 ? lines[nonBlankIndices[0]] : text;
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
  if (!hasSpokenText(b) && !hasSpokenText(after)) {
    if (!mark.speaker) {
      // eslint-disable-next-line no-control-regex -- 对齐行内空白定义
      const labelMatch = /(?:^|[\s\x1f。！？；，、,.!?;])((?:旁白|画外音)[\s\x1f]*[：:][\s\x1f]*)$/u.exec(before);
      if (labelMatch) {
        const labelStart = before.length - labelMatch[1].length;
        const proseBeforeLabel = before.slice(0, labelStart);
        if (hasSpokenText(proseBeforeLabel)) {
          return [proseBeforeLabel, before.slice(labelStart) + mark.raw + after];
        }
        return [before + mark.raw, after];
      }
    }
    if (hasSpokenText(before)) {
      return [before, mark.raw + after];
    }
  }
  if (mark.syntax === "say" && mark.speaker) {
    const who = speakerReferenceOf(mark);
    const first = hasSpokenText(a) ? formatSayTag(who, a) : a;
    const second = hasSpokenText(b) ? formatSayTag(who, b) : b;
    return [before + first, second + after];
  }
  const searchFrom = mark.speaker && mark.raw.startsWith("@[") ? mark.raw.indexOf("]") + 1 : 0;
  const prefix = mark.raw.slice(0, mark.raw.indexOf("{", searchFrom) + 1);
  const first = hasSpokenText(a) ? `${prefix}${escapePlainPromptText(a)}}` : "";
  const second = hasSpokenText(b) ? `${prefix}${escapePlainPromptText(b)}}` : "";
  return [before + first, second + after];
}

export function splitDuration(duration: Shot["duration_seconds"], index: number) {
  if (!duration || duration <= 1) return null;
  return index === 0 ? Math.ceil(duration / 2) : Math.floor(duration / 2);
}

export function splitShot(shot: Shot, kind: Kind): Shot[] {
  const { body } = shapes[kind];
  const parts: Shot[] = [0, 1].map((i) => ({ ...shot, duration_seconds: splitDuration(shot.duration_seconds, i) }));
  const lines = shot.utterances ?? [];
  const text = shot[body] ?? "";
  const hasInlinePromptSpeech =
    kind === "video_units"
      ? splitScriptLines(text).some((line) => lineSpeechMarks(line).length > 0)
      : Boolean(shot.video_prompt && splitScriptLines(shot.video_prompt).some((line) => lineSpeechMarks(line).length > 0));
  if (shot.voiceover && hasSpokenText(shot.voiceover)) {
    if (lines.length > 0 || hasInlinePromptSpeech) {
      parts[0].voiceover = "";
      parts[1].voiceover = shot.voiceover;
    } else {
      const [voFirst, voSecond] = halve(shot.voiceover);
      parts[0].voiceover = voFirst || "";
      parts[1].voiceover = voSecond || "";
    }
  }
  if (kind !== "video_units" && hasInlinePromptSpeech && shot.video_prompt) {
    const [vp0, vp1] = splitReference(shot.video_prompt);
    parts[0].video_prompt = vp0 || null;
    parts[1].video_prompt = vp1 || null;
    parts[0].utterances = [];
    parts[1].utterances = lines;
    if (body === "voiceover_text") {
      parts[0][body] = "";
      parts[1][body] = text;
    } else {
      [parts[0][body], parts[1][body]] = halve(text);
    }
    return parts;
  }
  const singleUtteranceSplit = lines.length === 1 ? halve(lines[0].text) : null;
  if (lines.length > 1) {
    const at = Math.ceil(lines.length / 2);
    parts[0].utterances = lines.slice(0, at);
    parts[1].utterances = lines.slice(at);
    if (body === "voiceover_text") parts[0][body] = "";
    else if (body !== "scene_description") parts[1][body] = "";
  } else if (singleUtteranceSplit && hasSpokenText(singleUtteranceSplit[0]) && hasSpokenText(singleUtteranceSplit[1])) {
    const [first, second] = singleUtteranceSplit;
    parts[0].utterances = [{ ...lines[0], text: first }];
    parts[1].utterances = [{ ...lines[0], text: second }];
    if (body === "voiceover_text") parts[0][body] = "";
    else if (body !== "scene_description") parts[1][body] = "";
  } else if (lines.length === 1 && body === "voiceover_text") {
    parts[1].utterances = [];
    parts[0][body] = "";
    parts[1][body] = text;
  } else {
    [parts[0][body], parts[1][body]] = kind === "video_units" ? splitReference(text) : halve(text);
    if (lines.length) parts[1].utterances = [];
  }
  return parts;
}
