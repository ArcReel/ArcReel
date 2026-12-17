import { useRef, useState } from "react";
import { ChevronRight, Loader2, Lock, Plus, Trash2, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import type {
  CreateMcpServerRequest,
  McpOAuthRelayMode,
  McpScope,
  McpServerItem,
  McpTransport,
  UpdateMcpServerRequest,
} from "@/types";
import { errMsg } from "@/utils/async";

interface KvRow {
  id: number;
  key: string;
  value: string;
}

interface McpServerDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  scope: McpScope;
  scopeId: string;
  initial?: McpServerItem | null;
  onSaveCreate: (req: CreateMcpServerRequest) => Promise<void>;
  onSaveUpdate: (id: number, req: UpdateMcpServerRequest) => Promise<void>;
}

function isLaunchSecret(server: McpServerItem, key: string): boolean {
  return server.transport === "stdio" || Boolean(server.missing_launch_secret_keys?.includes(key));
}

function toKvRows(record: Record<string, string> | undefined): KvRow[] {
  return Object.entries(record ?? {}).map(([key, value], idx) => ({ id: idx + 1, key, value }));
}

function rowsToRecord(rows: KvRow[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const row of rows) {
    const k = row.key.trim();
    if (k) out[k] = row.value;
  }
  return out;
}

export function McpServerDialog({
  open,
  onOpenChange,
  scope,
  scopeId,
  initial,
  onSaveCreate,
  onSaveUpdate,
}: McpServerDialogProps) {
  const { t } = useTranslation(["dashboard", "common"]);
  const isEditing = initial != null;

  const [name, setName] = useState(initial?.name ?? "");
  const [displayName, setDisplayName] = useState(initial?.display_name ?? "");
  const [transport, setTransport] = useState<McpTransport>(initial?.transport ?? "stdio");
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [command, setCommand] = useState(initial?.command ?? "");
  const [argsText, setArgsText] = useState(() => (initial?.args ?? []).join("\n"));
  const [cwd, setCwd] = useState(initial?.cwd ?? "");
  const [url, setUrl] = useState(initial?.url ?? "");

  const [envRows, setEnvRows] = useState<KvRow[]>(() => toKvRows(initial?.env));
  const [secretEnvRows, setSecretEnvRows] = useState<KvRow[]>(() =>
    (initial?.missing_secret_keys ?? [])
      .filter((k) => k !== "oauth_client_secret" && initial != null && isLaunchSecret(initial, k))
      .map((key, idx) => ({ id: idx + 1, key, value: "" })),
  );
  const [clearedSecretEnvKeys, setClearedSecretEnvKeys] = useState<string[]>([]);

  const [headerRows, setHeaderRows] = useState<KvRow[]>(() => toKvRows(initial?.headers));
  const [secretHeaderRows, setSecretHeaderRows] = useState<KvRow[]>(() =>
    (initial?.missing_secret_keys ?? [])
      .filter((k) => k !== "oauth_client_secret" && initial != null && !isLaunchSecret(initial, k))
      .map((key, idx) => ({ id: idx + 1, key, value: "" })),
  );
  const [clearedSecretHeaderKeys, setClearedSecretHeaderKeys] = useState<string[]>([]);

  const [oauthEnabled, setOauthEnabled] = useState(initial?.oauth.enabled ?? false);
  const [oauthRelayMode, setOauthRelayMode] = useState<McpOAuthRelayMode>(initial?.oauth.relay_mode ?? "direct");
  const [oauthClientId, setOauthClientId] = useState(initial?.oauth.client_id ?? "");
  const [oauthClientSecret, setOauthClientSecret] = useState("");
  const [clearOauthSecret, setClearOauthSecret] = useState(false);
  const [oauthAuthUrl, setOauthAuthUrl] = useState(initial?.oauth.authorization_url ?? "");
  const [oauthTokenUrl, setOauthTokenUrl] = useState(initial?.oauth.token_url ?? "");
  const [oauthScopes, setOauthScopes] = useState(() => (initial?.oauth.scopes ?? []).join(" "));

  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const nextRowIdRef = useRef(100);

  const clearedEnvSet = new Set(clearedSecretEnvKeys);
  const clearedHeaderSet = new Set(clearedSecretHeaderKeys);
  const existingSecretEnvKeys = (initial?.secret_env_keys ?? []).filter((k) => !clearedEnvSet.has(k));
  const existingSecretHeaderKeys = (initial?.secret_header_keys ?? []).filter(
    (k) => !clearedHeaderSet.has(k),
  );

  const addRow = (setter: React.Dispatch<React.SetStateAction<KvRow[]>>) => {
    const id = nextRowIdRef.current++;
    setter((prev) => [...prev, { id, key: "", value: "" }]);
  };

  const draft = JSON.stringify([
    name,
    displayName,
    transport,
    enabled,
    command,
    argsText,
    cwd,
    url,
    envRows,
    secretEnvRows,
    clearedSecretEnvKeys,
    headerRows,
    secretHeaderRows,
    clearedSecretHeaderKeys,
    oauthEnabled,
    oauthRelayMode,
    oauthClientId,
    oauthClientSecret,
    clearOauthSecret,
    oauthAuthUrl,
    oauthTokenUrl,
    oauthScopes,
  ]);
  const [initialDraft] = useState(draft);
  const confirmLeave = useConfirmLeave();
  const close = () => onOpenChange(false);
  const handleSubmit = async () => {
    setError(null);
    const trimmedName = name.trim();
    if (!isEditing && !trimmedName) {
      setError(t("dashboard:mcp_name_required"));
      return false;
    }
    if (transport === "stdio" && !command.trim()) {
      setError(t("dashboard:mcp_command_required"));
      return false;
    }
    if (transport === "http" && !url.trim()) {
      setError(t("dashboard:mcp_url_required"));
      return false;
    }

    const originalArgs = initial?.args ?? [];
    const argsList = argsText === originalArgs.join("\n") ? originalArgs : argsText ? argsText.split("\n") : [];
    const scopesList = oauthScopes
      .split(/[\s,]+/)
      .map((s) => s.trim())
      .filter(Boolean);

    const oauthPayload =
      transport === "http"
        ? {
            enabled: oauthEnabled,
            relay_mode: oauthRelayMode,
            client_id: oauthClientId.trim() || null,
            ...(oauthClientSecret.trim() ? { client_secret: oauthClientSecret.trim() } : {}),
            clear_client_secret: clearOauthSecret,
            authorization_url: oauthAuthUrl.trim() || null,
            token_url: oauthTokenUrl.trim() || null,
            scopes: scopesList,
          }
        : null;

    setSaving(true);
    try {
      if (isEditing && initial) {
        const patch: UpdateMcpServerRequest = {
          display_name: displayName.trim() || null,
          transport,
          enabled,
          command: transport === "stdio" ? command.trim() : null,
          args: transport === "stdio" ? argsList : [],
          cwd: transport === "stdio" ? cwd.trim() || null : null,
          env: transport === "stdio" ? rowsToRecord(envRows) : {},
          secret_env: rowsToRecord(secretEnvRows),
          clear_secret_env_keys: clearedSecretEnvKeys,
          url: transport === "http" ? url.trim() : null,
          headers: transport === "http" ? rowsToRecord(headerRows) : {},
          secret_headers: transport === "http" ? rowsToRecord(secretHeaderRows) : {},
          clear_secret_header_keys: clearedSecretHeaderKeys,
          oauth: oauthPayload,
        };
        await onSaveUpdate(initial.id, patch);
      } else {
        const req: CreateMcpServerRequest = {
          name: trimmedName,
          scope,
          scope_id: scopeId,
          display_name: displayName.trim() || null,
          transport,
          enabled,
          command: transport === "stdio" ? command.trim() : null,
          args: transport === "stdio" ? argsList : [],
          cwd: transport === "stdio" ? cwd.trim() || null : null,
          env: transport === "stdio" ? rowsToRecord(envRows) : {},
          secret_env: rowsToRecord(secretEnvRows),
          url: transport === "http" ? url.trim() : null,
          headers: transport === "http" ? rowsToRecord(headerRows) : {},
          secret_headers: transport === "http" ? rowsToRecord(secretHeaderRows) : {},
          oauth: oauthPayload,
        };
        await onSaveCreate(req);
      }
      close();
      return true;
    } catch (err) {
      setError(errMsg(err));
      return false;
    } finally {
      setSaving(false);
    }
  };

  useLeaveGuard({ dirty: open && draft !== initialDraft, saving, save: handleSubmit, discard: close });
  const requestClose = () => confirmLeave(close);

  return (
    <Dialog open={open} onOpenChange={(next) => !next && !saving && requestClose()}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle>{isEditing ? t("dashboard:mcp_edit_title") : t("dashboard:mcp_add_title")}</DialogTitle>
          <DialogDescription>{t("dashboard:mcp_dialog_desc")}</DialogDescription>
        </DialogHeader>
        <DialogBody>
          <div className="@container flex flex-col gap-5">
            {error && (
              <p
                role="alert"
                className="rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm text-destructive"
              >
                {error}
              </p>
            )}

            <div className="grid grid-cols-1 gap-4 @md:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <label htmlFor="mcp-server-name" className="text-sm font-medium">
                  {t("dashboard:mcp_field_name")}
                </label>
                <Input
                  id="mcp-server-name"
                  mono
                  spellCheck={false}
                  placeholder="context7"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  disabled={isEditing || saving}
                />
                <p className="text-xs text-muted-foreground">{t("dashboard:mcp_field_name_hint")}</p>
              </div>

              <div className="flex flex-col gap-1.5">
                <label htmlFor="mcp-server-display-name" className="text-sm font-medium">
                  {t("dashboard:mcp_field_display_name")}
                </label>
                <Input
                  id="mcp-server-display-name"
                  placeholder={t("dashboard:optional")}
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  disabled={saving}
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-4">
              <div className="flex flex-col gap-1.5">
                <span className="text-sm font-medium">{t("dashboard:mcp_field_transport")}</span>
                <Select
                  value={transport}
                  onValueChange={(value) => {
                    if (value === "stdio" || value === "http") setTransport(value);
                  }}
                  disabled={saving}
                >
                  <SelectTrigger className="w-48" aria-label={t("dashboard:mcp_field_transport")}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="stdio">stdio</SelectItem>
                    <SelectItem value="http">HTTP (Streamable HTTP)</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              <div className="flex items-center gap-2.5">
                <Switch id="mcp-server-enabled" checked={enabled} onCheckedChange={setEnabled} disabled={saving} />
                <label htmlFor="mcp-server-enabled" className="text-sm font-medium">
                  {t("dashboard:mcp_field_enabled")}
                </label>
              </div>
            </div>

            {transport === "stdio" ? (
              <div className="flex flex-col gap-4">
                <div className="flex flex-col gap-1.5">
                  <label htmlFor="mcp-command" className="text-sm font-medium">
                    {t("dashboard:mcp_field_command")}
                  </label>
                  <Input
                    id="mcp-command"
                    mono
                    spellCheck={false}
                    placeholder="npx"
                    value={command}
                    onChange={(e) => setCommand(e.target.value)}
                    disabled={saving}
                  />
                </div>

                <div className="flex flex-col gap-1.5">
                  <label htmlFor="mcp-args" className="text-sm font-medium">
                    {t("dashboard:mcp_field_args")}
                  </label>
                  <Textarea
                    id="mcp-args"
                    mono
                    rows={3}
                    placeholder={"-y\n@modelcontextprotocol/server-filesystem"}
                    value={argsText}
                    onChange={(e) => setArgsText(e.target.value)}
                    disabled={saving}
                  />
                  <p className="text-xs text-muted-foreground">{t("dashboard:mcp_field_args_hint")}</p>
                </div>

                <div className="flex flex-col gap-1.5">
                  <label htmlFor="mcp-cwd" className="text-sm font-medium">
                    {t("dashboard:mcp_field_cwd")}
                  </label>
                  <Input
                    id="mcp-cwd"
                    mono
                    spellCheck={false}
                    placeholder={t("dashboard:optional")}
                    value={cwd}
                    onChange={(e) => setCwd(e.target.value)}
                    disabled={saving}
                  />
                </div>

                <KeyValueEditor
                  title={t("dashboard:mcp_field_env")}
                  hint={t("dashboard:mcp_field_env_hint")}
                  rows={envRows}
                  setRows={setEnvRows}
                  onAdd={() => addRow(setEnvRows)}
                  disabled={saving}
                  keyPlaceholder="LOG_LEVEL"
                  valuePlaceholder="${MY_ENV_VAR}"
                />

                <SecretKeyValueEditor
                  title={t("dashboard:mcp_field_secret_env")}
                  hint={t("dashboard:mcp_field_secret_hint")}
                  existingKeys={existingSecretEnvKeys}
                  onClearExisting={(key) => setClearedSecretEnvKeys((prev) => [...prev, key])}
                  rows={secretEnvRows}
                  setRows={setSecretEnvRows}
                  onAdd={() => addRow(setSecretEnvRows)}
                  disabled={saving}
                  keyPlaceholder="GITHUB_TOKEN"
                />
              </div>
            ) : (
              <div className="flex flex-col gap-4">
                <div className="flex flex-col gap-1.5">
                  <label htmlFor="mcp-url" className="text-sm font-medium">
                    {t("dashboard:mcp_field_url")}
                  </label>
                  <Input
                    id="mcp-url"
                    spellCheck={false}
                    placeholder="https://mcp.example.com/mcp"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                    disabled={saving}
                  />
                </div>

                <KeyValueEditor
                  title={t("dashboard:mcp_field_headers")}
                  hint={t("dashboard:mcp_field_headers_hint")}
                  rows={headerRows}
                  setRows={setHeaderRows}
                  onAdd={() => addRow(setHeaderRows)}
                  disabled={saving}
                  keyPlaceholder="X-Workspace"
                  valuePlaceholder="${WORKSPACE_ID}"
                />

                <SecretKeyValueEditor
                  title={t("dashboard:mcp_field_secret_headers")}
                  hint={t("dashboard:mcp_field_secret_hint")}
                  existingKeys={existingSecretHeaderKeys}
                  onClearExisting={(key) => setClearedSecretHeaderKeys((prev) => [...prev, key])}
                  rows={secretHeaderRows}
                  setRows={setSecretHeaderRows}
                  onAdd={() => addRow(setSecretHeaderRows)}
                  disabled={saving}
                  keyPlaceholder="Authorization"
                />

                {(secretEnvRows.length > 0 || existingSecretEnvKeys.length > 0) && (
                  <SecretKeyValueEditor
                    title={t("dashboard:mcp_query_secrets")}
                    hint={t("dashboard:mcp_field_secret_hint")}
                    existingKeys={existingSecretEnvKeys}
                    onClearExisting={(key) => setClearedSecretEnvKeys((prev) => [...prev, key])}
                    rows={secretEnvRows}
                    setRows={setSecretEnvRows}
                    onAdd={() => addRow(setSecretEnvRows)}
                    disabled={saving}
                    keyPlaceholder="GITHUB_TOKEN"
                  />
                )}

                <div className="rounded-lg border border-border p-1">
                  <Collapsible defaultOpen={oauthEnabled}>
                    <CollapsibleTrigger render={<Button variant="ghost" className="w-full justify-start" />}>
                      <ChevronRight
                        aria-hidden
                        data-icon="inline-start"
                        className="text-muted-foreground transition-transform duration-fast in-data-panel-open:rotate-90"
                      />
                      {t("dashboard:mcp_oauth_section_title")}
                    </CollapsibleTrigger>
                    <CollapsibleContent>
                      <div className="flex flex-col gap-3 px-3 pt-2 pb-3">
                        <div className="flex items-center gap-2.5">
                          <Switch
                            id="mcp-oauth-enabled"
                            checked={oauthEnabled}
                            onCheckedChange={setOauthEnabled}
                            disabled={saving}
                          />
                          <label htmlFor="mcp-oauth-enabled" className="text-sm font-medium">
                            {t("dashboard:mcp_oauth_enabled_label")}
                          </label>
                        </div>

                        {oauthEnabled && (
                          <div className="flex flex-col gap-3">
                            <div className="flex flex-col gap-1.5">
                              <span className="text-sm font-medium">{t("dashboard:mcp_oauth_relay_mode_label")}</span>
                              <Select
                                value={oauthRelayMode}
                                onValueChange={(v) => {
                                  if (v === "direct" || v === "reverse_relay") setOauthRelayMode(v);
                                }}
                                disabled={saving}
                              >
                                <SelectTrigger className="w-64" aria-label={t("dashboard:mcp_oauth_relay_mode_label")}>
                                  <SelectValue />
                                </SelectTrigger>
                                <SelectContent>
                                  <SelectItem value="direct">{t("dashboard:mcp_oauth_relay_direct")}</SelectItem>
                                  <SelectItem value="reverse_relay">
                                    {t("dashboard:mcp_oauth_relay_gateway")}
                                  </SelectItem>
                                </SelectContent>
                              </Select>
                            </div>

                            <div className="grid grid-cols-1 gap-3 @md:grid-cols-2">
                              <div className="flex flex-col gap-1.5">
                                <label htmlFor="mcp-oauth-client-id" className="text-sm font-medium">
                                  {t("dashboard:mcp_oauth_client_id")}
                                </label>
                                <Input
                                  id="mcp-oauth-client-id"
                                  mono
                                  spellCheck={false}
                                  value={oauthClientId}
                                  onChange={(e) => setOauthClientId(e.target.value)}
                                  disabled={saving}
                                />
                              </div>

                              <div className="flex flex-col gap-1.5">
                                <label htmlFor="mcp-oauth-client-secret" className="text-sm font-medium">
                                  {t("dashboard:mcp_oauth_client_secret")}
                                </label>
                                <Input
                                  id="mcp-oauth-client-secret"
                                  type="password"
                                  mono
                                  placeholder={
                                    initial?.oauth.has_client_secret && !clearOauthSecret
                                      ? t("dashboard:mcp_secret_saved_placeholder")
                                      : ""
                                  }
                                  value={oauthClientSecret}
                                  onChange={(e) => setOauthClientSecret(e.target.value)}
                                  disabled={saving}
                                />
                                {initial?.oauth.has_client_secret && !clearOauthSecret && (
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    size="xs"
                                    className="self-start"
                                    onClick={() => setClearOauthSecret(true)}
                                  >
                                    {t("dashboard:mcp_clear_saved_secret")}
                                  </Button>
                                )}
                              </div>
                            </div>

                            <div className="grid grid-cols-1 gap-3 @md:grid-cols-2">
                              <div className="flex flex-col gap-1.5">
                                <label htmlFor="mcp-oauth-auth-url" className="text-sm font-medium">
                                  {t("dashboard:mcp_oauth_auth_url")}
                                </label>
                                <Input
                                  id="mcp-oauth-auth-url"
                                  spellCheck={false}
                                  value={oauthAuthUrl}
                                  onChange={(e) => setOauthAuthUrl(e.target.value)}
                                  disabled={saving}
                                />
                              </div>
                              <div className="flex flex-col gap-1.5">
                                <label htmlFor="mcp-oauth-token-url" className="text-sm font-medium">
                                  {t("dashboard:mcp_oauth_token_url")}
                                </label>
                                <Input
                                  id="mcp-oauth-token-url"
                                  spellCheck={false}
                                  value={oauthTokenUrl}
                                  onChange={(e) => setOauthTokenUrl(e.target.value)}
                                  disabled={saving}
                                />
                              </div>
                            </div>

                            <div className="flex flex-col gap-1.5">
                              <label htmlFor="mcp-oauth-scopes" className="text-sm font-medium">
                                {t("dashboard:mcp_oauth_scopes")}
                              </label>
                              <Input
                                id="mcp-oauth-scopes"
                                mono
                                spellCheck={false}
                                placeholder="read write"
                                value={oauthScopes}
                                onChange={(e) => setOauthScopes(e.target.value)}
                                disabled={saving}
                              />
                            </div>
                          </div>
                        )}
                      </div>
                    </CollapsibleContent>
                  </Collapsible>
                </div>
              </div>
            )}
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={requestClose} disabled={saving}>
            {t("common:cancel")}
          </Button>
          <Button onClick={() => void handleSubmit()} disabled={saving}>
            {saving && <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />}
            {t("common:save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function KeyValueEditor({
  title,
  hint,
  rows,
  setRows,
  onAdd,
  disabled,
  keyPlaceholder,
  valuePlaceholder,
}: {
  title: string;
  hint: string;
  rows: KvRow[];
  setRows: React.Dispatch<React.SetStateAction<KvRow[]>>;
  onAdd: () => void;
  disabled: boolean;
  keyPlaceholder: string;
  valuePlaceholder: string;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <div className="flex flex-col">
          <span className="text-sm font-medium">{title}</span>
          <span className="text-xs text-muted-foreground">{hint}</span>
        </div>
        <Button type="button" variant="outline" size="xs" onClick={onAdd} disabled={disabled}>
          <Plus aria-hidden data-icon="inline-start" />
          {t("dashboard:mcp_add_entry")}
        </Button>
      </div>
      {rows.map((row) => (
        <div key={row.id} className="flex items-center gap-2">
          <Input
            mono
            spellCheck={false}
            placeholder={keyPlaceholder}
            aria-label={t("dashboard:mcp_entry_key")}
            value={row.key}
            onChange={(e) =>
              setRows((prev) => prev.map((r) => (r.id === row.id ? { ...r, key: e.target.value } : r)))
            }
            disabled={disabled}
            className="w-44 shrink-0"
          />
          <Input
            mono
            spellCheck={false}
            placeholder={valuePlaceholder}
            aria-label={t("dashboard:mcp_entry_value")}
            value={row.value}
            onChange={(e) =>
              setRows((prev) => prev.map((r) => (r.id === row.id ? { ...r, value: e.target.value } : r)))
            }
            disabled={disabled}
            className="min-w-0 flex-1"
          />
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={t("common:delete")}
            onClick={() => setRows((prev) => prev.filter((r) => r.id !== row.id))}
            disabled={disabled}
          >
            <Trash2 aria-hidden />
          </Button>
        </div>
      ))}
    </div>
  );
}

function SecretKeyValueEditor({
  title,
  hint,
  existingKeys,
  onClearExisting,
  rows,
  setRows,
  onAdd,
  disabled,
  keyPlaceholder,
}: {
  title: string;
  hint: string;
  existingKeys: string[];
  onClearExisting: (key: string) => void;
  rows: KvRow[];
  setRows: React.Dispatch<React.SetStateAction<KvRow[]>>;
  onAdd: () => void;
  disabled: boolean;
  keyPlaceholder: string;
}) {
  const { t } = useTranslation(["dashboard", "common"]);
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <div className="flex flex-col">
          <span className="flex items-center gap-1.5 text-sm font-medium">
            <Lock aria-hidden className="size-3.5 text-muted-foreground" />
            {title}
          </span>
          <span className="text-xs text-muted-foreground">{hint}</span>
        </div>
        <Button type="button" variant="outline" size="xs" onClick={onAdd} disabled={disabled}>
          <Plus aria-hidden data-icon="inline-start" />
          {t("dashboard:mcp_add_secret")}
        </Button>
      </div>

      {existingKeys.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {existingKeys.map((key) => (
            <Badge key={key} variant="secondary">
              <Lock aria-hidden />
              <span>{key}</span>
              <button
                type="button"
                aria-label={t("dashboard:mcp_remove_secret_key", { key })}
                onClick={() => onClearExisting(key)}
                disabled={disabled}
                className="ml-0.5 rounded-full hover:text-destructive"
              >
                <X aria-hidden className="size-3" />
              </button>
            </Badge>
          ))}
        </div>
      )}

      {rows.map((row) => (
        <div key={row.id} className="flex items-center gap-2">
          <Input
            mono
            spellCheck={false}
            placeholder={keyPlaceholder}
            aria-label={t("dashboard:mcp_entry_key")}
            value={row.key}
            onChange={(e) =>
              setRows((prev) => prev.map((r) => (r.id === row.id ? { ...r, key: e.target.value } : r)))
            }
            disabled={disabled}
            className="w-44 shrink-0"
          />
          <Input
            type="password"
            mono
            spellCheck={false}
            placeholder={t("dashboard:mcp_secret_value_placeholder")}
            aria-label={t("dashboard:mcp_entry_value")}
            value={row.value}
            onChange={(e) =>
              setRows((prev) => prev.map((r) => (r.id === row.id ? { ...r, value: e.target.value } : r)))
            }
            disabled={disabled}
            className="min-w-0 flex-1"
          />
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={t("common:delete")}
            onClick={() => setRows((prev) => prev.filter((r) => r.id !== row.id))}
            disabled={disabled}
          >
            <Trash2 aria-hidden />
          </Button>
        </div>
      ))}
    </div>
  );
}
