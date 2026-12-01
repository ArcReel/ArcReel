import { useState } from "react";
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
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useTextModelCapabilities } from "@/hooks/useTextModelCapabilities";
import { ALL_REASONING_EFFORTS, type ReasoningEffort, type TextModelTestResponse } from "@/types/system";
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
  const { capabilities } = useTextModelCapabilities(effectiveBackend);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{
    key: string;
    result: TextModelTestResponse;
  } | null>(null);

  if (!effectiveBackend) return null;

  const effectiveEffort: ReasoningEffort | null = (() => {
    if (mode === "project") {
      if (value === "default") return null;
      if (isReasoningEffort(value)) return value;
      return isReasoningEffort(inheritedValue) ? inheritedValue : null;
    }
    return isReasoningEffort(value) ? value : null;
  })();

  const resultKey = `${effectiveBackend}::${effectiveEffort ?? ""}`;
  const currentResult = testResult?.key === resultKey ? testResult.result : null;

  const effortLabel = (effort: ReasoningEffort) => t(`reasoning_effort_level_${effort}`);
  const inheritedLabel = isReasoningEffort(inheritedValue)
    ? effortLabel(inheritedValue)
    : t("reasoning_effort_default");

  const supportedForEffort = (effort: ReasoningEffort): boolean => {
    if (!capabilities) return true;
    if (capabilities.reasoning_efforts_known) {
      return capabilities.allowed_reasoning_efforts.includes(effort);
    }
    return capabilities.expressible_efforts.includes(effort);
  };

  const incompatible = effectiveEffort !== null && capabilities !== null && !supportedForEffort(effectiveEffort);

  const explicitlyUnsupported =
    capabilities !== null &&
    capabilities.reasoning_efforts_known &&
    capabilities.allowed_reasoning_efforts.length === 0;

  const hideSelector = explicitlyUnsupported && !incompatible && value === "";

  const selectValue =
    mode === "project"
      ? value === ""
        ? INHERIT_SENTINEL
        : value === "default"
          ? DEFAULT_SENTINEL
          : value
      : value === ""
        ? DEFAULT_SENTINEL
        : value;

  const items: { value: string; label: string; disabled?: boolean }[] = [];
  if (mode === "project") {
    items.push({
      value: INHERIT_SENTINEL,
      label: t("reasoning_effort_inherit", { value: inheritedLabel }),
    });
    items.push({
      value: DEFAULT_SENTINEL,
      label: t("reasoning_effort_default"),
    });
  } else {
    items.push({
      value: DEFAULT_SENTINEL,
      label: t("reasoning_effort_default"),
    });
  }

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

  const runTest = async () => {
    setConfirmOpen(false);
    setTesting(true);
    try {
      const res = await API.testTextModel({
        backend: effectiveBackend,
        reasoning_effort: effectiveEffort,
      });
      setTestResult({ key: resultKey, result: res });
    } catch (err) {
      setTestResult({
        key: resultKey,
        result: {
          success: false,
          message: errMsg(err, t("text_model_test_failed_generic")),
        },
      });
    } finally {
      setTesting(false);
    }
  };

  return (
    <div className="flex flex-col gap-2 pt-0.5" data-testid={`text-reasoning-control-${tierKey}`}>
      <div className="flex flex-wrap items-center gap-2">
        {!hideSelector && (
          <div className="flex items-center gap-2">
            <span className="text-xs text-muted-foreground">{t("reasoning_effort_label")}</span>
            <Select items={items} value={selectValue} onValueChange={handleSelectChange}>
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

      {incompatible && effectiveEffort && (
        <InlineWarning
          message={t("reasoning_effort_incompatible_notice", {
            effort: effortLabel(effectiveEffort),
          })}
          action={{
            label: t("reasoning_effort_reset_default"),
            onClick: handleResetDefault,
          }}
        />
      )}

      {currentResult && (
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
          <div className="flex flex-col gap-0.5">
            <span>{currentResult.message}</span>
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
      )}

      <AlertDialog open={confirmOpen} onOpenChange={setConfirmOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("text_model_test_confirm_title")}</AlertDialogTitle>
            <AlertDialogDescription>
              {t("text_model_test_confirm_desc", {
                model: effectiveBackend,
                effort: effectiveEffort ? effortLabel(effectiveEffort) : t("reasoning_effort_default"),
              })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("common:cancel")}</AlertDialogCancel>
            <AlertDialogAction onClick={() => void runTest()} data-testid={`text-model-test-confirm-${tierKey}`}>
              {t("text_model_test_confirm_action")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
