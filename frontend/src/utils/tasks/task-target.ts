import type { TFunction } from "i18next";
import type { FocusTarget, ItemLocation, ProjectData, TaskItem } from "@/types";
import {
  episodeDisplayName,
  episodeItemLabel,
  episodeItemRefLabel,
  formatEpisodeItemLocation,
  itemIdsInEpisodeText,
  type ProjectScripts,
} from "@/utils/episode-display";


const FAILURE_TEXT_KEYS: Partial<
  Record<TaskItem["task_type"], { key: string; idParam: "id" | "unitId" | "episode" }>
> = {
  storyboard: { key: "storyboard_task_failed", idParam: "id" },
  video: { key: "video_task_failed", idParam: "id" },
  character: { key: "character_task_failed", idParam: "id" },
  scene: { key: "scene_task_failed", idParam: "id" },
  prop: { key: "prop_task_failed", idParam: "id" },
  product: { key: "product_task_failed", idParam: "id" },
  grid: { key: "grid_task_failed", idParam: "id" },
  reference_video: { key: "reference_generation_task_failed", idParam: "unitId" },
  image_edit: { key: "image_edit_task_failed", idParam: "id" },
  text_drama_script_plan: { key: "script_plan_task_failed", idParam: "episode" },
  text_narration_script_plan: { key: "script_plan_task_failed", idParam: "episode" },
  text_reference_script_plan: { key: "script_plan_task_failed", idParam: "episode" },
};

export function episodeNumberFromTaskResource(resourceId: string): number | null {
  const match = /^episode-(\d+)$/.exec(resourceId);
  return match ? Number(match[1]) : null;
}

export function episodeNumberFromScriptFile(scriptFile?: string | null): number | null {
  if (!scriptFile) return null;
  const match = /(?:^|\/)episode[_-](\d+)(?:[^0-9]|$)/.exec(stripScriptsPrefix(scriptFile));
  return match ? Number(match[1]) : null;
}

function failureTarget(
  idParam: "id" | "unitId" | "episode",
  task: TaskItem,
  projectData: ProjectData | null,
  scripts: ProjectScripts,
  t: TFunction,
  locations?: ReadonlyMap<string, ItemLocation>,
): string {
  const episodes = projectData?.episodes ?? [];
  if (idParam === "episode") {
    const episode = episodeNumberFromTaskResource(task.resource_id);
    return episode !== null ? episodeDisplayName(episodes, episode, t) : task.resource_id;
  }
  if (typeof task.position === "number") {
    return formatEpisodeItemLocation(
      task.item_id ?? task.resource_id,
      {
        episode: task.episode ?? null,
        item_id: task.item_id ?? task.resource_id,
        position: task.position,
        status: "found",
      },
      episodes,
      t,
    );
  }
  if (task.resource_ref) {
    return episodeItemRefLabel(task.resource_id, task.resource_ref, t, episodes);
  }
  return episodeItemLabel(task.resource_id, scripts, episodes, t, locations);
}

export function stripScriptsPrefix(path: string): string {
  return path.replace(/^scripts\//, "");
}

export function buildTaskTarget(
  task: Pick<TaskItem, "task_type" | "resource_type" | "resource_id" | "script_file" | "episode" | "item_id">,
  projectData: ProjectData | null,
  unitId?: string,
): FocusTarget | null {
  const resource = task.task_type === "image_edit" ? task.resource_type : task.task_type;
  switch (resource) {
    case "scene_derivative":
      return { kind: "asset", asset_type: "scene", asset_id: task.resource_id };
    case "character_view":
    case "character_view_pack": {
      const [owner, look] = task.resource_id.split("/");
      return { kind: "asset", asset_type: "character", asset_id: look?.startsWith("look-") ? `${owner}/${look.slice(5)}` : owner };
    }
    case "character_derivative":
      return { kind: "asset", asset_type: "character", asset_id: task.resource_id };
    case "character":
    case "scene":
    case "prop":
    case "product":
      return { kind: "asset", asset_type: resource, asset_id: task.resource_id };
    case "tts":
    case "grid":
    case "storyboard":
    case "video":
    case "reference_video": {
      const file = task.script_file && stripScriptsPrefix(task.script_file);
      const episodeId = task.episode
        ?? (file && projectData?.episodes.find((ep) => stripScriptsPrefix(ep.script_file) === file)?.episode)
        ?? episodeNumberFromScriptFile(task.script_file);
      if (!episodeId) return null;
      // HTTP 生成或重画以整张联合图为成员，按镜提交才有独立的镜头 ID。
      return resource === "grid" && (!unitId || unitId === task.resource_id)
        ? { kind: "episode", episode_id: episodeId }
        : { kind: "shot", episode_id: episodeId, shot_id: unitId ?? task.item_id ?? task.resource_id };
    }
    default:
      return null;
  }
}

const PROVIDER_REASON_MAX_LENGTH = 120;

export function providerReasonOf(task: TaskItem): string | null {
  if (task.error_code !== "provider_rejected") return null;
  const reason = task.error_params?.provider_reason;
  if (typeof reason !== "string") return null;
  const trimmed = itemIdsInEpisodeText(reason.trim());
  return trimmed || null;
}

function truncateProviderReason(reason: string): string {
  const codePoints = Array.from(reason);
  return codePoints.length > PROVIDER_REASON_MAX_LENGTH
    ? `${codePoints.slice(0, PROVIDER_REASON_MAX_LENGTH).join("")}…`
    : reason;
}

export function describeTaskFailure(
  t: TFunction,
  task: TaskItem,
  projectData: ProjectData | null = null,
  scripts: ProjectScripts = {},
  locations?: ReadonlyMap<string, ItemLocation>,
): string | null {
  const reason =
    task.error_code === "text_wait_timeout"
      ? t("errors:text_wait_timeout")
      : (task.error_message ?? t("reference_status_failed"));
  const config = FAILURE_TEXT_KEYS[task.task_type];
  if (!config) return null;
  const target = failureTarget(config.idParam, task, projectData, scripts, t, locations);
  const message = t(config.key, { [config.idParam]: target, reason });
  const providerReason = providerReasonOf(task);
  if (!providerReason) return message;
  // 拒因后缀单独取模板再拼接，不把已渲染的 message 当插值变量传回 i18next：插值
  // 对每个 match 走 String.replace，只命中首个同名占位符，message 里若含
  // `{{reason}}` 这类字面占位符（error_message 是上游原文，可能包含），拒因会落到
  // 错误位置。
  const suffix = t("task_failed_provider_reason_suffix", { reason: truncateProviderReason(providerReason) });
  return `${message}${suffix}`;
}
