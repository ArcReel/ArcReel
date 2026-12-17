import { useCallback, useEffect, useId, useRef, useState } from "react";
import { ChevronRight, CircleCheck, CircleX, Globe, Loader2, Trash2, Wifi } from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { StudioErrorBanner } from "@/components/studio/shared/StudioErrorBanner";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogBody,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import type { ObjectStorageProbeDiagnostic, PublicBaseUrlSettings, PublicBaseUrlTestResult } from "@/types";
import { cn } from "cn";

type LoadState =
  | { status: "loading" }
  | { status: "error"; error: unknown }
  | { status: "ready"; settings: PublicBaseUrlSettings };

type TestState =
  | { status: "idle" }
  | { status: "testing" }
  | { status: "result"; result: PublicBaseUrlTestResult }
  | { status: "error"; error: unknown };

type ConfirmChangeMode = "change" | "clear";

const MAX_PUBLIC_BASE_URL_LENGTH = 2048;

export function validatePublicBaseUrl(raw: string): { valid: true; normalized: string } | { valid: false } {
  const trimmed = raw.trim();
  if (!trimmed) return { valid: true, normalized: "" };
  if (trimmed.length > MAX_PUBLIC_BASE_URL_LENGTH) return { valid: false };
  for (let i = 0; i < trimmed.length; i += 1) {
    const code = trimmed.charCodeAt(i);
    if (code <= 32 || code === 127) return { valid: false };
  }
  const schemeEnd = trimmed.indexOf("://");
  if (schemeEnd < 0) return { valid: false };
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { valid: false };
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return { valid: false };
  if (!parsed.hostname || parsed.username || parsed.password || parsed.search || parsed.hash) return { valid: false };
  if (parsed.pathname.includes("\\") || trimmed.includes("\\")) return { valid: false };
  const pathStart = trimmed.indexOf("/", schemeEnd + 3);
  if (pathStart >= 0) {
    const rawSegments = trimmed.slice(pathStart).split("/").filter(Boolean);
    for (const seg of rawSegments) {
      let decoded: string;
      try {
        decoded = decodeURIComponent(seg);
      } catch {
        return { valid: false };
      }
      if (decoded === "." || decoded === "..") return { valid: false };
    }
  }
  const segments = parsed.pathname.split("/").filter(Boolean);
  if (segments.some((seg) => seg === "." || seg === "..")) return { valid: false };
  const path = segments.length > 0 ? `/${segments.join("/")}` : "";
  const normalized = `${parsed.origin}${path}`;
  if (normalized.length > MAX_PUBLIC_BASE_URL_LENGTH) return { valid: false };
  return { valid: true, normalized };
}

function formatDiagnostic(diagnostic: ObjectStorageProbeDiagnostic | null | undefined): string | null {
  if (!diagnostic) return null;
  const parts: string[] = [];
  if (diagnostic.code) parts.push(diagnostic.code);
  if (typeof diagnostic.status === "number") parts.push(`HTTP ${diagnostic.status}`);
  if (diagnostic.message) parts.push(diagnostic.message);
  return parts.length > 0 ? parts.join(": ") : null;
}

export function PublicBaseUrlBlock({ refreshNonce = 0 }: { refreshNonce?: number }) {
  const { t } = useTranslation(["dashboard", "common"]);
  const headingId = useId();
  const inputId = useId();
  const [load, setLoad] = useState<LoadState>({ status: "loading" });
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<unknown>(null);
  const [test, setTest] = useState<TestState>({ status: "idle" });
  const [confirmMode, setConfirmMode] = useState<ConfirmChangeMode | null>(null);

  const unmountController = useRef<AbortController | null>(null);
  const readSeq = useRef(0);
  const testGen = useRef(0);
  const dirtyRef = useRef(false);

  const resetTest = useCallback(() => {
    testGen.current += 1;
    setTest({ status: "idle" });
  }, []);

  const fetchSettings = useCallback(async (syncDraft = true) => {
    const signal = unmountController.current?.signal;
    const seq = ++readSeq.current;
    try {
      const settings = await API.getPublicBaseUrlSettings({ signal });
      if (signal?.aborted || seq !== readSeq.current) return;
      setLoad({ status: "ready", settings });
      if (syncDraft || !dirtyRef.current) {
        setDraft(settings.public_base_url ?? "");
      }
    } catch (error) {
      if (signal?.aborted || seq !== readSeq.current) return;
      setLoad((prev) => (prev.status === "ready" ? prev : { status: "error", error }));
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    unmountController.current = controller;
    void fetchSettings(true);
    return () => {
      controller.abort();
    };
  }, [fetchSettings]);

  useEffect(() => {
    if (refreshNonce === 0) return;
    void fetchSettings(false);
  }, [refreshNonce, fetchSettings]);

  const savedUrl = load.status === "ready" ? (load.settings.public_base_url ?? "") : "";
  const validation = validatePublicBaseUrl(draft);
  const normalizedDraft = validation.valid ? validation.normalized : null;
  const dirty = load.status === "ready" && (normalizedDraft !== null ? normalizedDraft !== savedUrl : draft.trim() !== savedUrl);
  useEffect(() => {
    dirtyRef.current = dirty;
  }, [dirty]);

  const commitSave = useCallback(
    async (valueToSave: string | null): Promise<boolean> => {
      setSaving(true);
      setSaveError(null);
      try {
        const updated = await API.savePublicBaseUrl(valueToSave);
        readSeq.current += 1;
        setLoad({ status: "ready", settings: updated });
        setDraft(updated.public_base_url ?? "");
        setConfirmMode(null);
        resetTest();
        return true;
      } catch (error) {
        setSaveError(error);
        return false;
      } finally {
        setSaving(false);
      }
    },
    [resetTest],
  );

  const handleSaveDirect = useCallback(async (): Promise<boolean> => {
    const currentValidation = validatePublicBaseUrl(draft);
    if (!currentValidation.valid) return false;
    if (savedUrl && currentValidation.normalized !== savedUrl) {
      setSaveError(null);
      setConfirmMode(currentValidation.normalized ? "change" : "clear");
      return false;
    }
    return commitSave(currentValidation.normalized || null);
  }, [draft, savedUrl, commitSave]);

  const handleDiscard = useCallback(() => {
    setDraft(savedUrl);
    setSaveError(null);
    resetTest();
  }, [savedUrl, resetTest]);

  useLeaveGuard({
    dirty,
    saving,
    save: handleSaveDirect,
    discard: handleDiscard,
  });

  const handleSaveClick = () => {
    if (!validation.valid || !dirty || saving) return;
    if (savedUrl && validation.normalized !== savedUrl) {
      setSaveError(null);
      setConfirmMode(validation.normalized ? "change" : "clear");
      return;
    }
    void commitSave(validation.normalized || null);
  };

  const handleClearClick = () => {
    if (!savedUrl || saving) return;
    setSaveError(null);
    setConfirmMode("clear");
  };

  const handleTest = async () => {
    if (!validation.valid || !validation.normalized) return;
    const gen = ++testGen.current;
    setTest({ status: "testing" });
    setSaveError(null);
    try {
      const result = await API.testPublicBaseUrl(validation.normalized);
      if (gen !== testGen.current) return;
      setTest({ status: "result", result });
    } catch (error) {
      if (gen !== testGen.current) return;
      setTest({ status: "error", error });
    }
  };

  const canTest = validation.valid && Boolean(validation.normalized) && !saving && test.status !== "testing";
  const canSave = validation.valid && dirty && !saving;
  const activeLeases = load.status === "ready" ? load.settings.active_public_relay_leases : 0;

  return (
    <section aria-labelledby={headingId} className="flex min-w-0 flex-col gap-3 surface-raised p-4 ring-1 ring-border/60">
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 flex-col gap-1">
          <div className="flex items-center gap-2">
            <Globe aria-hidden className="size-4 shrink-0 text-muted-foreground" />
            <h3 id={headingId} className="text-base font-medium">
              {t("public_base_url_title")}
            </h3>
          </div>
          <p className="max-w-[44em] text-sm text-muted-foreground">{t("public_base_url_desc")}</p>
        </div>
      </div>

      {load.status === "loading" && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 aria-hidden className="size-4 animate-spin text-primary" />
          {t("common:loading")}
        </p>
      )}

      {load.status === "error" && (
        <StudioErrorBanner error={load.error} action={{ label: t("common:retry"), onClick: () => void fetchSettings(true) }} />
      )}

      {load.status === "ready" && (
        <div className="flex min-w-0 flex-col gap-3">
          <p className="text-xs text-muted-foreground">
            {!savedUrl
              ? t("public_base_url_status_disabled")
              : load.settings.object_storage_configured
                ? t("public_base_url_status_standby")
                : t("public_base_url_status_active")}
          </p>

          <div className="flex min-w-0 flex-col gap-1.5">
            <label htmlFor={inputId} className="text-sm font-medium text-foreground">
              {t("public_base_url_label")}
            </label>
            <Input
              id={inputId}
              type="url"
              spellCheck={false}
              autoComplete="off"
              value={draft}
              disabled={saving}
              placeholder={t("public_base_url_placeholder")}
              onChange={(event) => {
                setDraft(event.target.value);
                setSaveError(null);
                resetTest();
              }}
            />
            {!validation.valid && (
              <p className="text-xs text-destructive">{t("public_base_url_invalid_hint")}</p>
            )}
            <Collapsible>
              <CollapsibleTrigger render={<Button variant="ghost" size="xs" className="-ml-2 w-fit" />}>
                <ChevronRight aria-hidden className="transition-transform group-aria-expanded/button:rotate-90" />
                {t("media_storage_how_it_works")}
              </CollapsibleTrigger>
              <CollapsibleContent>
                <p className="text-xs text-muted-foreground">{t("public_base_url_priority_note")}</p>
              </CollapsibleContent>
            </Collapsible>
          </div>

          {saveError != null && <StudioErrorBanner error={saveError} />}

          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" size="sm" disabled={!canSave} onClick={handleSaveClick}>
              {saving && <Loader2 aria-hidden className="animate-spin" />}
              {t("common:save")}
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={!canTest} onClick={() => void handleTest()}>
              {test.status === "testing" ? <Loader2 aria-hidden className="animate-spin" /> : <Wifi aria-hidden />}
              {test.status === "testing" ? t("public_base_url_test_running") : t("public_base_url_test")}
            </Button>
            {savedUrl && (
              <Button type="button" variant="outline" size="sm" disabled={saving} onClick={handleClearClick}>
                <Trash2 aria-hidden />
                {t("public_base_url_clear")}
              </Button>
            )}
          </div>

          {test.status === "error" && <StudioErrorBanner error={test.error} />}

          {test.status === "result" && (
            <div
              role="status"
              className={cn(
                "flex min-w-0 flex-col gap-1.5 rounded-md border px-3 py-2.5 text-sm",
                test.result.success
                  ? "border-good/40 bg-good/10 text-foreground"
                  : "border-destructive/40 bg-destructive/10 text-foreground",
              )}
            >
              <div className="flex items-start gap-2">
                {test.result.success ? (
                  <CircleCheck aria-hidden className="mt-0.5 size-4 shrink-0 text-good" />
                ) : (
                  <CircleX aria-hidden className="mt-0.5 size-4 shrink-0 text-destructive" />
                )}
                <div className="flex min-w-0 flex-1 flex-col gap-1">
                  <p className="font-medium">
                    {test.result.success ? t("public_base_url_test_ok") : t("public_base_url_test_failed_summary")}
                  </p>
                  {!test.result.success && test.result.message && (
                    <p className="text-xs text-muted-foreground">{test.result.message}</p>
                  )}
                  {test.result.success && (
                    <p className="text-xs text-muted-foreground">{t("public_base_url_test_scope_note")}</p>
                  )}
                  {test.result.tested_url && (
                    <p className="text-xs wrap-break-word text-muted-foreground">
                      {t("public_base_url_tested_endpoint", { url: test.result.tested_url })}
                    </p>
                  )}
                  {!test.result.success && formatDiagnostic(test.result.diagnostic) && (
                    <Collapsible>
                      <CollapsibleTrigger render={<Button variant="ghost" size="xs" className="-ml-2" />}>
                        <ChevronRight aria-hidden className="transition-transform group-aria-expanded/button:rotate-90" />
                        {t("common:error_details")}
                      </CollapsibleTrigger>
                      <CollapsibleContent>
                        <p className="font-mono text-xs wrap-break-word text-muted-foreground" translate="no">
                          {formatDiagnostic(test.result.diagnostic)}
                        </p>
                      </CollapsibleContent>
                    </Collapsible>
                  )}
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      <AlertDialog
        open={confirmMode !== null}
        onOpenChange={(open) => {
          if (!open && !saving) {
            setConfirmMode(null);
            setSaveError(null);
          }
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {confirmMode === "clear" ? t("public_base_url_clear_confirm_title") : t("public_base_url_change_confirm_title")}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {confirmMode === "clear" ? t("public_base_url_clear_confirm_desc") : t("public_base_url_change_confirm_desc")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogBody>
            <div className="flex flex-col gap-2 text-sm text-muted-foreground">
              {activeLeases > 0 && (
                <p className="font-medium text-warn">
                  {t("public_base_url_active_leases_warning", { count: activeLeases })}
                </p>
              )}
              <p>{t("public_base_url_inflight_impact_note")}</p>
              {saveError != null && <StudioErrorBanner error={saveError} />}
            </div>
          </AlertDialogBody>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={saving}>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction
              variant={confirmMode === "clear" ? "destructive" : "default"}
              disabled={saving}
              onClick={(event) => {
                event.preventDefault();
                const targetValue = confirmMode === "clear" ? null : (normalizedDraft || null);
                void commitSave(targetValue);
              }}
            >
              {saving && <Loader2 aria-hidden className="animate-spin" />}
              {confirmMode === "clear" ? t("public_base_url_clear_confirm_action") : t("public_base_url_change_confirm_action")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
