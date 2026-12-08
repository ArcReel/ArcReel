import { useState } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { AlertCircle, CheckCircle2, Loader2, PlugZap } from "lucide-react";

import { API } from "@/api";
import { InlineWarning } from "@/components/shared/InlineWarning";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogBody,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useTextModelCapabilities } from "@/hooks/useTextModelCapabilities";
import { ALL_REASONING_EFFORTS, type ReasoningEffort, type TextModelCapabilitiesResponse, type TextModelTestResponse } from "@/types/system/system";
import { errMsg } from "@/utils/async";

export interface TextReasoningEffortControlProps {
  mode: "global" | "project";
  tierKey: "simple" | "complex";
  tierLabel: string;
  effectiveBackend: string;
  value: string;
  inheritedValue?: string;
  onChange: (next: string) => void;
}

const INHERIT_SENTINEL = "__inherit__";
const DEFAULT_SENTINEL = "__default__";

function isReasoningEffort(value: string): value is ReasoningEffort {
  return (ALL_REASONING_EFFORTS as readonly string[]).includes(value);
}

type Mode = TextReasoningEffortControlProps["mode"];
type Capabilities = TextModelCapabilitiesResponse | null;
type Translate = TFunction<["templates", "common"]>;

function resolveEffectiveEffort(mode: Mode, value: string, inheritedValue: string) {
  if (isReasoningEffort(value)) return value;
  if (mode === "project" && value !== "default" && isReasoningEffort(inheritedValue)) return inheritedValue;
  return null;
}

function resolveSelectValue(mode: Mode, value: string) {
  if (mode === "project" && !value) return INHERIT_SENTINEL;
  if (!value || (mode === "project" && value === "default")) return DEFAULT_SENTINEL;
  return value;
}

function buildReasoningEffortItems(mode: Mode, value: string, inheritedValue: string, capabilities: Capabilities, t: Translate) {
  const effortLabel = (effort: ReasoningEffort) => t(`reasoning_effort_level_${effort}`);
  const items: { value: string; label: string; disabled?: boolean }[] = [];
  if (mode === "project") {
    const inherited = isReasoningEffort(inheritedValue) ? effortLabel(inheritedValue) : t("reasoning_effort_default");
    items.push({ value: INHERIT_SENTINEL, label: t("reasoning_effort_inherit", { value: inherited }) });
  }
  items.push({ value: DEFAULT_SENTINEL, label: t("reasoning_effort_default") });
  if (capabilities?.reasoning_efforts_known) {
    for (const effort of capabilities.allowed_reasoning_efforts) {
      items.push({ value: effort, label: effortLabel(effort) });
    }
    if (isReasoningEffort(value) && !capabilities.allowed_reasoning_efforts.includes(value)) {
      items.push({
        value,
        label: t("reasoning_effort_option_unavailable", { label: effortLabel(value) }),
        disabled: true,
      });
    }
  } else {
    const expressible = capabilities ? new Set(capabilities.expressible_efforts) : null;
    for (const effort of ALL_REASONING_EFFORTS) {
      const available = expressible === null || expressible.has(effort);
      items.push({
        value: effort,
        label: available
          ? effortLabel(effort)
          : t("reasoning_effort_option_endpoint_unavailable", { label: effortLabel(effort) }),
        disabled: !available,
      });
    }
  }

  return items;
}

function selectorState(effort: ReasoningEffort | null, capabilities: Capabilities, value: string) {
  if (!capabilities) return { incompatible: false, hideSelector: false };
  const supported = capabilities.reasoning_efforts_known
    ? capabilities.allowed_reasoning_efforts
    : capabilities.expressible_efforts;
  const incompatible = effort !== null && !supported.includes(effort);
  const hideSelector = capabilities.reasoning_efforts_known && supported.length === 0 && !incompatible && value === "";
  return { incompatible, hideSelector };
}

function TestResult({ currentResult, tierKey }: { currentResult: TextModelTestResponse; tierKey: string }) {
  const { t } = useTranslation("common");
  return (
    <div
      role="status"
      data-testid={`text-model-test-result-${tierKey}`}
      className={`flex items-start gap-1.5 rounded-md border px-2.5 py-1.5 text-xs ${
        currentResult.success
          ? "border-good/30 bg-good/5 text-good"
          : "border-destructive/30 bg-destructive/5 text-destructive"
      }`}
    >
      {currentResult.success ? (
        <CheckCircle2 className="mt-0.5 size-3.5 shrink-0" aria-hidden />
      ) : (
        <AlertCircle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
      )}
      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="wrap-break-word">{currentResult.message}</span>
        {!currentResult.success && currentResult.error_detail && currentResult.error_detail !== currentResult.message && (
          <details className="text-xs">
            <summary>{t("common:error_details")}</summary>
            <p className="whitespace-pre-wrap wrap-break-word">{currentResult.error_detail}</p>
          </details>
        )}
        {currentResult.success && (currentResult.endpoint || currentResult.latency_ms) && (
          <span className="text-xs opacity-80">
            {[
              currentResult.endpoint,
              currentResult.latency_ms ? `${currentResult.latency_ms}ms` : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        )}
      </div>
    </div>
  );
}

function ConfirmModelTest({
  confirmOpen, setConfirmOpen, effectiveBackend, effectiveEffort, tierKey, onConfirm,
}: Pick<TextReasoningEffortControlProps, "effectiveBackend" | "tierKey"> & {
  confirmOpen: boolean;
  setConfirmOpen: (open: boolean) => void;
  effectiveEffort: ReasoningEffort | null;
  onConfirm: () => void;
}) {
  const { t } = useTranslation(["templates", "common"]);
  return (
    <AlertDialog open={confirmOpen} onOpenChange={setConfirmOpen}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t("text_model_test_confirm_title")}</AlertDialogTitle>
        </AlertDialogHeader>
        <AlertDialogBody tabIndex={0} role="region" aria-label={t("text_model_test_confirm_title")}>
          <AlertDialogDescription className="wrap-break-word">
            {t("text_model_test_confirm_desc", {
              model: effectiveBackend,
              effort: effectiveEffort ? t(`reasoning_effort_level_${effectiveEffort}`) : t("reasoning_effort_default"),
            })}
          </AlertDialogDescription>
        </AlertDialogBody>
        <AlertDialogFooter>
          <AlertDialogCancel>{t("common:cancel")}</AlertDialogCancel>
          <AlertDialogAction onClick={onConfirm} data-testid={`text-model-test-confirm-${tierKey}`}>
            {t("text_model_test_confirm_action")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

function useModelTest(effectiveBackend: string, effectiveEffort: ReasoningEffort | null, t: Translate) {
  const resultKey = `${effectiveBackend}::${effectiveEffort ?? ""}`;
  const [pending, setPending] = useState<Record<string, number>>({});
  const [results, setResults] = useState<Record<string, TextModelTestResponse>>({});
  const runTest = async () => {
    const requestKey = resultKey;
    setPending((counts) => ({ ...counts, [requestKey]: (counts[requestKey] ?? 0) + 1 }));
    try {
      const res = await API.testTextModel({
        backend: effectiveBackend,
        reasoning_effort: effectiveEffort,
      });
      setResults((previous) => ({ ...previous, [requestKey]: res }));
    } catch (err) {
      setResults((previous) => ({
        ...previous,
        [requestKey]: {
          success: false,
          message: errMsg(err, t("text_model_test_failed_generic")),
        },
      }));
    } finally {
      setPending((counts) => ({ ...counts, [requestKey]: counts[requestKey] - 1 }));
    }
  };

  return { runTest, testing: pending[resultKey] > 0, currentResult: results[resultKey] };
}

export function TextReasoningEffortControl({
  mode,
  tierKey,
  tierLabel,
  effectiveBackend,
  value,
  inheritedValue = "",
  onChange,
}: TextReasoningEffortControlProps) {
  const { t } = useTranslation(["templates", "common"]);
  const { capabilities, error, retry } = useTextModelCapabilities(effectiveBackend);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const effectiveEffort = resolveEffectiveEffort(mode, value, inheritedValue);
  const { runTest, testing, currentResult } = useModelTest(effectiveBackend, effectiveEffort, t);
  if (!effectiveBackend) return null;

  const selectValue = resolveSelectValue(mode, value);
  const items = buildReasoningEffortItems(mode, value, inheritedValue, capabilities, t);
  const { incompatible, hideSelector } = selectorState(effectiveEffort, capabilities, value);
  const handleSelectChange = (next: string | null) => {
    if (!next) return;
    if (mode === "project") {
      if (next === INHERIT_SENTINEL) onChange("");
      else if (next === DEFAULT_SENTINEL) onChange("default");
      else onChange(next);
    } else {
      onChange(next === DEFAULT_SENTINEL ? "" : next);
    }
  };

  const handleResetDefault = () => {
    onChange(mode === "project" ? "default" : "");
  };

  return (
    <div className="flex flex-col gap-2 pt-0.5" data-testid={`text-reasoning-control-${tierKey}`}>
      <div className="flex flex-wrap items-center gap-2">
        {!hideSelector && (
          <div className="flex items-center gap-2">
            <span className="text-xs text-muted-foreground">{t("reasoning_effort_label")}</span>
            <Select disabled={capabilities === null} items={items} value={selectValue} onValueChange={handleSelectChange}>
              <SelectTrigger
                aria-label={t("reasoning_effort_aria_label", { tier: tierLabel })}
                className="min-w-44"
                data-testid={`text-reasoning-select-${tierKey}`}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {items.map((item) => (
                  <SelectItem key={item.value} value={item.value} disabled={item.disabled}>
                    {item.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}

        <Button
          type="button"
          variant="outline"
          size="xs"
          disabled={testing}
          onClick={() => setConfirmOpen(true)}
          data-testid={`text-model-test-btn-${tierKey}`}
        >
          {testing ? <Loader2 className="animate-spin" aria-hidden /> : <PlugZap aria-hidden />}
          {testing ? t("text_model_testing") : t("text_model_test_button")}
        </Button>
      </div>

      {error && (
        <InlineWarning message={t("reasoning_effort_capabilities_load_failed")}
          action={{ label: t("common:retry"), onClick: retry }} />
      )}

      {incompatible && effectiveEffort && (
        <InlineWarning
          message={t("reasoning_effort_incompatible_notice", {
            effort: t(`reasoning_effort_level_${effectiveEffort}`),
          })}
          action={{
            label: t("reasoning_effort_reset_default"),
            onClick: handleResetDefault,
          }}
        />
      )}

      {currentResult && <TestResult currentResult={currentResult} tierKey={tierKey} />}
      <ConfirmModelTest confirmOpen={confirmOpen} setConfirmOpen={setConfirmOpen}
        effectiveBackend={effectiveBackend} effectiveEffort={effectiveEffort} tierKey={tierKey}
        onConfirm={() => {
          setConfirmOpen(false);
          void runTest();
        }}
      />
    </div>
  );
}
