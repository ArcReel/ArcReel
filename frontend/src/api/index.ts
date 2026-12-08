// Time-boxed compatibility barrel for legacy `@/api` callers (including frozen B-line screens).
// New code should import domain modules directly (e.g. `@/api/projects`, `@/api/episodes`);
// delete this barrel once B-line replaces the last frozen legacy consumer.
import { apiTransport } from "./transport";
import { projectsApi } from "./projects";
import { episodesApi } from "./episodes";
import { assetsApi } from "./assets";
import { generationApi } from "./generation";
import { providersApi } from "./providers";
import { agentApi } from "./agent";
import { systemApi } from "./system";

export {
  AgentFailureError,
  ApiRequestError,
  ConflictError,
  ReadOnlyModeError,
  ReferenceProjectionError,
  ScriptEditCommandError,
  SpeechAdmissionError,
  type ErrorResponse,
} from "./errors";
export type {
  AgentProfileStatus,
  AssetCreateResult,
  AssetDeletionPreview,
  AssetMergeEpisodeImpact,
  AssetMergeResult,
  AssetRenameResult,
  LoginResponse,
  MergeableAssetType,
  ProjectAssetType,
  ProjectEventStreamOptions,
  UsageRecordsQuery,
  UsageSessionsQuery,
  UsageSummaryQuery,
  VersionInfo,
  VideoCapabilitiesQuery,
} from "./types";
export { setApiReadOnly } from "./transport";
export { CHARACTER_DERIVATIVE_RESOURCE_TYPE, derivativeResourceId } from "./assets";

const mergedDomainApi = {
  ...projectsApi,
  ...episodesApi,
  ...assetsApi,
  ...generationApi,
  ...providersApi,
  ...agentApi,
  ...systemApi,
};

// Bind domain methods onto `apiTransport` so spying on or replacing `API.request`
// intercepts every legacy `API.*` wrapper call transparently.
export const API: typeof apiTransport & typeof mergedDomainApi = Object.assign(
  apiTransport,
  mergedDomainApi,
);
