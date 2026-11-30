export type ObjectStorageKind = "s3";

export type ObjectStorageAddressingStyle = "auto" | "virtual" | "path";

export type ObjectStorageProbeStepName =
  | "head_bucket"
  | "put_object"
  | "head_object"
  | "presigned_get"
  | "delete_object";

export type ObjectStorageProbeStepStatus = "passed" | "failed" | "skipped";

export type ObjectStorageProbeErrorKind =
  | "auth"
  | "not_found"
  | "denied"
  | "network"
  | "invalid_config"
  | "provider"
  | "metadata_mismatch"
  | "digest_mismatch";

export interface ObjectStorageProbeDiagnostic {
  code?: string;
  status?: number | null;
  message?: string;
}

export interface ObjectStorageProbeStep {
  step: ObjectStorageProbeStepName;
  status: ObjectStorageProbeStepStatus;
  error_kind?: ObjectStorageProbeErrorKind | null;
  message?: string | null;
  diagnostic?: ObjectStorageProbeDiagnostic | null;
}

export interface ObjectStorageTestResult {
  success: boolean;
  steps: ObjectStorageProbeStep[];
  residual_object_key?: string | null;
}

export type ObjectStorageRelocationMode = "switch" | "delete";

export type ObjectStorageRelocationPhase =
  | "idle"
  | "scanning"
  | "converging"
  | "finalizing"
  | "completed"
  | "failed";

export interface ObjectStorageUnrecoverableItem {
  confirmation_key: string;
  holder_kind: string;
  holder_label: string;
  path: string;
  digest: string;
  object_key: string;
  size: number;
}

export interface ObjectStorageRelocationProgress {
  running: boolean;
  phase: ObjectStorageRelocationPhase;
  mode: ObjectStorageRelocationMode | null;
  delete_remote_objects: boolean;
  total_objects: number;
  completed_objects: number;
  downloaded_objects: number;
  reused_local_objects: number;
  total_references: number;
  promoted_references: number;
  conflicts_preserved: number;
  failed_objects: number;
  last_error_kind: string | null;
  last_error_message: string | null;
  unreachable: boolean;
}

export interface ObjectStorageRelocationPlan {
  connection_id: number;
  in_use_object_count: number;
  in_use_reference_count: number;
  reusable_local_object_count: number;
  download_object_count: number;
  estimated_download_bytes: number;
  pending_ingest_tasks: number;
  in_flight_uploads: number;
  relocating: boolean;
  relocate_delete_remote: boolean | null;
  relocate_mode: ObjectStorageRelocationMode | null;
  unrecoverable_items: ObjectStorageUnrecoverableItem[];
  progress: ObjectStorageRelocationProgress;
}

export interface ObjectStorageRelocationTargetPayload {
  kind?: ObjectStorageKind;
  region: string;
  endpoint: string;
  bucket: string;
  addressing_style?: ObjectStorageAddressingStyle;
  access_key_id?: string;
  secret_access_key?: string;
}

export interface RunObjectStorageRelocationPayload {
  expected_connection_id: number;
  mode: ObjectStorageRelocationMode;
  delete_remote_objects?: boolean | null;
  target?: ObjectStorageRelocationTargetPayload | null;
}

export interface ObjectStorageRelocationRunResult {
  status: "completed" | "incomplete";
  mode: ObjectStorageRelocationMode;
  delete_remote_objects: boolean;
  connection: ObjectStorageConnection | null;
  new_image_target: NewImageTarget;
  cleanup_failures: Record<string, number>;
  total_objects: number;
  completed_objects: number;
  downloaded_objects: number;
  reused_local_objects: number;
  total_references: number;
  promoted_references: number;
  conflicts_preserved: number;
  failed_objects: number;
  error_kind: string | null;
  error_message: string | null;
  error_detail: string | null;
  unreachable: boolean;
  unrecoverable_items: ObjectStorageUnrecoverableItem[];
}

export interface ObjectStorageForceDisconnectResult {
  salvaged_objects: number;
  salvaged_references: number;
  conflicts_preserved: number;
  unrecoverable_items: ObjectStorageUnrecoverableItem[];
  new_image_target: NewImageTarget;
}

export interface ObjectStorageConnection {
  id: number;
  kind: ObjectStorageKind;
  region: string;
  endpoint: string;
  bucket: string;
  addressing_style: ObjectStorageAddressingStyle;
  needs_endpoint_review?: boolean;
  relocating?: boolean;
  relocate_delete_remote?: boolean | null;
  relocate_mode?: ObjectStorageRelocationMode | null;
  in_use_object_count?: number;
  access_key_id_masked: string;
  secret_access_key_masked: string;
  updated_at: string;
}

export type NewImageTarget = "local" | "object_storage";

export type ExternalImageSupplyMode = "object_storage" | "public_relay" | "none";

export type PublicBaseUrlProbeErrorKind =
  | "invalid_url"
  | "redirect_blocked"
  | "timeout"
  | "network"
  | "http_error"
  | "response_too_large"
  | "mismatch";

export interface PublicBaseUrlSettings {
  public_base_url: string | null;
  active_public_relay_leases: number;
  supply_mode: ExternalImageSupplyMode;
  object_storage_configured: boolean;
}

export interface PublicBaseUrlTestResult {
  success: boolean;
  tested_url: string;
  self_check_only: boolean;
  error_kind?: PublicBaseUrlProbeErrorKind | null;
  message?: string | null;
  diagnostic?: ObjectStorageProbeDiagnostic | null;
}

export interface ObjectStorageSettings {
  connection: ObjectStorageConnection | null;
  new_image_target: NewImageTarget;
  pending_ingest_tasks: number;
}

export interface ObjectStorageCleanupResult {
  cleanup_failures: Record<string, number>;
}

export type SavedObjectStorageConnection = ObjectStorageConnection & ObjectStorageCleanupResult;

export interface SaveObjectStorageConnectionPayload {
  expected_connection_id: number | null;
  kind?: ObjectStorageKind;
  region: string;
  endpoint: string;
  bucket: string;
  addressing_style?: ObjectStorageAddressingStyle;
  access_key_id?: string;
  secret_access_key?: string;
  delete_remote_objects?: boolean;
}

export type AssetLibrarySite = "volcengine" | "byteplus";

export interface AssetLibrarySiteInfo {
  id: AssetLibrarySite;
  regions: string[];
}

export interface AssetLibraryAccount {
  id: number;
  site: AssetLibrarySite;
  name: string;
  region: string;
  project_name: string;
  access_key_id_masked: string;
  secret_access_key_masked: string;
  created_at: string;
}

export interface AssetLibraryAccountList {
  sites: AssetLibrarySiteInfo[];
  default_project_name: string;
  accounts: AssetLibraryAccount[];
}

export interface CreateAssetLibraryAccountPayload {
  site: AssetLibrarySite;
  name: string;
  project_name: string;
  access_key_id: string;
  secret_access_key: string;
}

export interface UpdateAssetLibraryAccountPayload {
  site?: AssetLibrarySite;
  name?: string;
  project_name?: string;
  access_key_id?: string;
  secret_access_key?: string;
}

export type AssetLibraryCredentialType = "builtin" | "custom";
export type AssetLibraryBindingStatus = "confirmed" | "needs_confirmation";

export interface AssetLibraryBindableCredential {
  credential_type: AssetLibraryCredentialType;
  credential_id: number;
  provider: string;
  name: string;
  api_key_masked: string | null;
  endpoint: string;
  binding: { account_id: number; status: AssetLibraryBindingStatus } | null;
}

export type ProviderAssetStatus = "active" | "processing" | "failed" | "unknown";

export interface ProviderAsset {
  id: string;
  name: string;
  asset_type: string;
  status: ProviderAssetStatus;
  error_code: string | null;
  created_at: string | null;
}

export interface ProviderAssetPage {
  items: ProviderAsset[];
  total: number;
  page: number;
  page_size: number;
}

export type ProviderAssetLinkState = "pending" | "submitting" | "processing" | "active" | "failed" | "uncertain";

export interface ProviderAssetLink {
  id: number;
  content_version_id: string;
  version: number;
  account_id: number;
  scope_key: string;
  site: AssetLibrarySite;
  region: string;
  provider_project_name: string;
  state: ProviderAssetLinkState;
  selected: boolean;
  usable: boolean;
  provider_asset_id: string | null;
  error_code: string | null;
  error_message: string | null;
  check_error: string | null;
  polling: boolean;
  created_at: string | null;
  submitted_at: string | null;
  settled_at: string | null;
}

export interface ProviderAssetLinkAccount {
  id: number;
  scope_key: string;
  name: string;
  site: AssetLibrarySite;
  region: string;
  project_name: string;
}

export interface ProviderAssetLinkPanel {
  content_version: { id: string | null; version: number; digest: string | null } | null;
  object_storage_configured: boolean;
  external_image_url_ready?: boolean;
  external_image_url_mode?: ExternalImageSupplyMode;
  accounts: ProviderAssetLinkAccount[];
  links: ProviderAssetLink[];
}

export interface ProviderAssetImportResult {
  content_version: { id: string; version: number; digest: string | null };
  link: ProviderAssetLink;
}
