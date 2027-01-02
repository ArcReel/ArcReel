import { useId, useMemo, useState } from "react";
import { Loader2, RefreshCw, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Input } from "@/components/ui/input";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type {
  ComfyuiBindingCandidate,
  ComfyuiBindingKey,
  ComfyuiBindingTarget,
  ComfyuiBindings,
  ComfyuiInferResponse,
  ComfyuiMediaType,
} from "@/types";
import {
  bindingKeysFor,
  isListBindingKey,
  isMultiTargetBindingKey,
  isRequiredBindingKey,
  literalInputText,
  manualTargets,
  rowOrigin,
  rowStatus,
  sameTarget,
  selectedCandidateIndexes,
  statusTally,
  toggleListTarget,
  toggleSetTarget,
  type ComfyuiNodeEntry,
  type ComfyuiBindingChange,
  type ComfyuiRowStatus,
} from "./comfyui-bindings";

const STATUS_CLS: Record<ComfyuiRowStatus, string> = {
  auto: "border-good/40 bg-good/10 text-good",
  manual: "border-primary/40 bg-primary/12 text-primary",
  ambiguous: "border-warn/50 bg-warn/10 text-warn",
  not_found: "border-input text-muted-foreground",
  unbound: "border-input text-muted-foreground",
  unsupported: "border-border/50 text-muted-foreground line-through",
  required_unbound: "border-destructive/50 bg-destructive/10 text-destructive",
};

function TargetLabel({ target }: { target: ComfyuiBindingTarget }) {
  return (
    <span className="font-mono text-xs text-foreground" translate="no">
      #{target.node}
      <span className="text-muted-foreground"> {target.class_type}</span>
      {target.input !== undefined && <span className="text-foreground"> .{target.input}</span>}
      {target.title ? <span className="ml-1.5 font-sans text-muted-foreground">“{target.title}”</span> : null}
    </span>
  );
}

function ScoreBar({ score, best }: { score: number; best: number }) {
  const pct = Math.max(6, Math.round((score / Math.max(best, 1)) * 100));
  return (
    <span className="inline-flex shrink-0 items-center gap-1.5">
      <svg aria-hidden viewBox="0 0 100 4" preserveAspectRatio="none" className="h-1 w-14 overflow-hidden rounded-full">
        <rect width="100" height="4" className="fill-muted" />
        <rect width={pct} height="4" className="fill-primary" />
      </svg>
      <span className="font-mono text-xs tabular-nums text-muted-foreground">{score}</span>
    </span>
  );
}

interface CandidateListProps {
  bindingKey: ComfyuiBindingKey;
  candidates: ComfyuiBindingCandidate[];
  targets: ComfyuiBindingTarget[] | undefined;
  onToggle: (candidate: ComfyuiBindingCandidate) => void;
}

function CandidateList({ bindingKey, candidates, targets, onToggle }: CandidateListProps) {
  const { t } = useTranslation("dashboard");
  const groupName = useId();
  const multiple = isListBindingKey(bindingKey) || isMultiTargetBindingKey(bindingKey);
  const ordered = isListBindingKey(bindingKey);
  const chosen = selectedCandidateIndexes(candidates, targets);
  const best = candidates[0]?.score ?? 1;

  return (
    <div className="flex flex-col gap-1" role={multiple ? "group" : "radiogroup"} aria-label={t("ce_cf_candidates_label")}>
      {candidates.map((candidate, index) => {
        const selected = chosen.has(index);
        const order = selected && ordered ? (targets ?? []).findIndex((x) => sameTarget(x, candidate.target)) + 1 : 0;
        return (
          <label
            key={`${candidate.target.node}.${candidate.target.input ?? ""}`}
            className={cn(
              "flex cursor-pointer items-start gap-2.5 rounded-md border px-2.5 py-1.5 transition-colors has-focus-visible:ring-3 has-focus-visible:ring-ring/50",
              selected ? "border-primary/50 bg-primary/15" : "border-border/50 hover:border-border",
            )}
          >
            <input
              type={multiple ? "checkbox" : "radio"}
              name={multiple ? undefined : groupName}
              className="sr-only"
              checked={selected}
              onChange={() => onToggle(candidate)}
            />
            <span
              aria-hidden
              className={cn(
                "mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border font-mono text-xs leading-none text-primary-foreground",
                selected ? "border-primary bg-primary" : "border-input",
              )}
            >
              {order > 0 ? order : ""}
            </span>
            <span className="min-w-0 flex-1">
              <span className="flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5">
                <TargetLabel target={candidate.target} />
                <ScoreBar score={candidate.score} best={best} />
              </span>
              <span className="mt-0.5 block text-xs text-muted-foreground">
                {candidate.signals.map((signal) => signal.message).join(" · ")}
              </span>
              {candidate.origin !== "inferred" && (
                <span className="mt-0.5 inline-block text-xs text-primary">
                  {t(candidate.origin === "kept" ? "ce_cf_origin_kept" : "ce_cf_origin_rematched")}
                </span>
              )}
            </span>
          </label>
        );
      })}
    </div>
  );
}

interface ManualPickerProps {
  bindingKey: ComfyuiBindingKey;
  nodes: ComfyuiNodeEntry[];
  onPick: (target: ComfyuiBindingTarget) => void;
}

function ManualPicker({ bindingKey, nodes, onPick }: ManualPickerProps) {
  const { t } = useTranslation("dashboard");
  const options = useMemo(() => {
    const byNode = new Map(nodes.map((node) => [node.id, node]));
    return manualTargets(nodes, bindingKey).map((target) => {
      const node = byNode.get(target.node);
      const value = target.input !== undefined && node ? literalInputText(node, target.input) : "";
      const head = `#${target.node} ${target.class_type}${target.input === undefined ? "" : `.${target.input}`}`;
      return {
        id: `${target.node}.${target.input ?? ""}`,
        label: value === "" ? head : `${head} = ${value}`,
        target,
      };
    });
  }, [nodes, bindingKey]);

  return (
    <Select<string>
      value={null}
      onValueChange={(id) => {
        const hit = options.find((option) => option.id === id);
        if (hit) onPick(hit.target);
      }}
    >
      <SelectTrigger className="w-full max-w-72 min-w-0 text-xs"
        aria-label={t("ce_cf_manual_pick_label", { key: bindingKey })}>
        <SelectValue placeholder={t(bindingKey === "output" ? "ce_cf_manual_pick_output" : "ce_cf_manual_pick")} />
      </SelectTrigger>
      <SelectContent alignItemWithTrigger={false}>
        {options.map(({ id, label }) => (
          <SelectItem key={id} value={id} className="font-mono text-xs">
            <span translate="no">{label}</span>
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

interface ExtrasProps {
  bindingKey: ComfyuiBindingKey;
  targets: ComfyuiBindingTarget[] | undefined;
  onChange: (targets: ComfyuiBindingTarget[]) => void;
}

function positiveNumber(raw: string): number | undefined {
  const value = Number(raw);
  return Number.isFinite(value) && value >= 1 ? value : undefined;
}

function positiveInteger(raw: string): number | undefined {
  const value = Number(raw);
  return Number.isInteger(value) && value >= 1 ? value : undefined;
}

function BindingExtras({ bindingKey, targets = [], onChange }: ExtrasProps) {
  const { t } = useTranslation("dashboard");
  if (bindingKey === "fps") {
    return <span className="text-xs text-muted-foreground">{t("ce_cf_fps_readonly_note")}</span>;
  }
  const [target, ...rest] = targets;
  if (!target) return null;
  const onPatch = (patch: Partial<ComfyuiBindingTarget>) => onChange([{ ...target, ...patch }, ...rest]);
  if (bindingKey === "width" || bindingKey === "height" || bindingKey === "frames") {
    return (
      <span className="flex flex-wrap items-center gap-3">
        <label className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
          {t("ce_cf_step_label")}
          <Input
            type="number"
            min={1}
            inputMode="numeric"
            autoComplete="off"
            value={target.step ?? ""}
            onChange={(event) => onPatch({ step: positiveInteger(event.target.value) })}
            className="w-20"
          />
        </label>
        {bindingKey === "frames" && (
          <>
            <span className="text-xs text-muted-foreground">{t("ce_cf_frames_step_note")}</span>
            <label className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
              {t("ce_cf_frames_fps_label")}
              <Input
                type="number"
                min={1}
                step="any"
                inputMode="decimal"
                autoComplete="off"
                value={target.fps ?? ""}
                onChange={(event) => onPatch({ fps: positiveNumber(event.target.value) })}
                className="w-24"
              />
            </label>
          </>
        )}
      </span>
    );
  }
  if (bindingKey === "seed") {
    const policy = target.policy ?? "random";
    return (
      <div className="inline-flex items-center gap-2 text-xs text-muted-foreground max-md:flex-wrap">
        <span>{t("ce_cf_seed_policy_label")}</span>
        <SegmentedControl
          className="shot-seg"
          label={t("ce_cf_seed_policy_label")}
          options={[
            { value: "random", label: t("ce_cf_seed_random") },
            { value: "keep", label: t("ce_cf_seed_keep") },
          ]}
          value={policy}
          onChange={(policy) => onPatch({ policy })}
        />
      </div>
    );
  }
  return null;
}

export interface ComfyuiBindingTableProps {
  nodes: ComfyuiNodeEntry[];
  mediaType: ComfyuiMediaType;
  inference: ComfyuiInferResponse;
  bindings: ComfyuiBindings;
  touched: ReadonlySet<ComfyuiBindingKey>;
  onChange: (key: ComfyuiBindingKey, change: ComfyuiBindingChange) => void;
  onReinfer: (key: ComfyuiBindingKey) => void;
  reinferring: ComfyuiBindingKey | null;
}

export function ComfyuiBindingTable({
  nodes,
  mediaType,
  inference,
  bindings,
  touched,
  onChange,
  onReinfer,
  reinferring,
}: ComfyuiBindingTableProps) {
  const { t } = useTranslation("dashboard");
  const [toggled, setToggled] = useState<Partial<Record<ComfyuiBindingKey, boolean>>>({});
  const panelIdPrefix = useId();
  const setTargets = (key: ComfyuiBindingKey, targets: ComfyuiBindingTarget[]) =>
    onChange(key, { kind: "targets", targets });

  const defaultOpen = useMemo(() => {
    const open = new Set<string>();
    for (const [key, result] of Object.entries(inference.bindings)) {
      if (result.state === "ambiguous" || result.state === "needs_confirmation") open.add(key);
    }
    return open;
  }, [inference]);

  const keys = bindingKeysFor(mediaType);
  const statuses = keys.map((key) =>
    rowStatus(key, inference.bindings[key]?.state, bindings[key], {
      touched: touched.has(key),
      candidates: inference.bindings[key]?.candidates ?? [],
    }),
  );
  const tally = statusTally(statuses);

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <p className="max-w-xl text-xs text-muted-foreground">{t("ce_cf_bindings_desc")}</p>
        <span className="text-xs tabular-nums text-muted-foreground" aria-live="polite">
          {t("ce_cf_tally", {
            bound: tally.bound,
            ambiguous: tally.ambiguous,
            notFound: tally.notFound,
            unsupported: tally.unsupported,
          })}
        </span>
      </div>

      {inference.notes.length > 0 && (
        <ul className="mb-3 flex flex-col gap-1">
          {inference.notes.map((note) => (
            <li key={note.code} className="text-xs text-warn">
              {note.message}
            </li>
          ))}
        </ul>
      )}

      <div className="divide-y divide-border">
        {keys.map((key, index) => {
          const result = inference.bindings[key];
          const candidates = result?.candidates ?? [];
          const targets = bindings[key];
          const status = statuses[index];
          const open = toggled[key] ?? defaultOpen.has(key);
          const panelId = `${panelIdPrefix}-${key}`;
          const required = isRequiredBindingKey(key);
          const origin = rowOrigin(candidates, targets);

          return (
            <div key={key} className="py-2.5">
              <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-2 md:grid-cols-[minmax(9rem,12rem)_minmax(6rem,9rem)_minmax(0,1fr)_auto]">
                <span className="inline-flex flex-wrap items-baseline gap-x-1.5 text-sm">
                  <span className="font-mono text-xs text-primary" translate="no">
                    {key}
                  </span>
                  <span className="text-subtle-foreground">{t(`ce_cf_key_${key}`)}</span>
                  {required && (
                    <span className="text-warn" title={t("ce_cf_required")} aria-label={t("ce_cf_required")}>
                      *
                    </span>
                  )}
                </span>

                <span
                  className={cn(
                    "inline-flex items-center justify-center rounded-full border px-2 py-0.5 text-center text-xs font-medium",
                    STATUS_CLS[status],
                  )}
                >
                  {t(`ce_cf_status_${status}`)}
                </span>

                <span className="flex min-w-0 flex-wrap items-center gap-1.5 text-xs wrap-anywhere">
                  {targets && targets.length > 0 ? (
                    <>
                      {(isListBindingKey(key) || isMultiTargetBindingKey(key)) && targets.length > 1 ? (
                        <span className="text-subtle-foreground">{t("ce_cf_target_count", { n: targets.length })}</span>
                      ) : (
                        <TargetLabel target={targets[0]} />
                      )}
                      {origin !== null && (
                        <span className="shrink-0 rounded-sm border border-primary/40 px-1 text-xs text-primary">
                          {t(origin === "kept" ? "ce_cf_origin_kept" : "ce_cf_origin_rematched")}
                        </span>
                      )}
                    </>
                  ) : status === "unsupported" ? (
                    <span className="text-muted-foreground">{t("ce_cf_unsupported_text")}</span>
                  ) : status === "ambiguous" ? (
                    <span className="text-warn">
                      {result?.state === "ambiguous" && candidates.length > 0
                        ? t("ce_cf_ambiguous_text", { n: candidates.length })
                        : t("ce_cf_lost_text")}
                    </span>
                  ) : (
                    <span className="text-muted-foreground">{t(`ce_cf_hint_${key}`)}</span>
                  )}
                </span>

                <Button
                  variant="ghost"
                  size="xs"
                  aria-expanded={open}
                  aria-controls={panelId}
                  onClick={() => setToggled((current) => ({ ...current, [key]: !open }))}
                >
                  {open
                    ? t("ce_cf_collapse")
                    : candidates.length > 0
                      ? t("ce_cf_expand_candidates", { n: candidates.length })
                      : t("ce_cf_expand_manual")}
                </Button>
              </div>

              <div className="md:grid md:grid-cols-[minmax(9rem,12rem)_minmax(6rem,9rem)_minmax(0,1fr)_auto] md:gap-x-3">
                {result && result.notes.length > 0 && (
                  <ul className="col-span-3 col-start-2 mt-1 flex flex-col gap-0.5">
                    {result.notes.map((note) => (
                      <li key={note.code} className="text-xs text-muted-foreground">
                        {note.message}
                      </li>
                    ))}
                  </ul>
                )}

                {open && (
                  <div id={panelId} className="col-span-3 col-start-2 mt-2 flex flex-col gap-2">
                    {result?.state === "needs_confirmation" && (
                      <p className="text-xs text-warn">{t("ce_cf_needs_confirmation")}</p>
                    )}
                    {candidates.length > 0 && (
                      <CandidateList
                        bindingKey={key}
                        candidates={candidates}
                        targets={targets}
                        onToggle={(candidate) => {
                          if (isListBindingKey(key)) {
                            const ordered = toggleListTarget(key === "reference_audio" ? [] : candidates, targets ?? [], candidate.target);
                            setTargets(key, ordered);
                            return;
                          }
                          if (!isMultiTargetBindingKey(key)) {
                            setTargets(key, [candidate.target]);
                            return;
                          }
                          const next = toggleSetTarget(targets ?? [], candidate.target);
                          setTargets(key, next);
                        }}
                      />
                    )}
                    {key === "reference_audio" && targets?.map((target, targetIndex) => (
                      <div key={`${target.node}.${target.input}`} className="flex flex-wrap items-center gap-2">
                        <span className="text-xs">{t("ce_cf_audio_order", { n: targetIndex + 1 })}</span>
                        <TargetLabel target={target} />
                        <Button size="xs" variant="ghost" disabled={targetIndex === 0} onClick={() => {
                          const next = [...targets];
                          [next[targetIndex - 1], next[targetIndex]] = [next[targetIndex], next[targetIndex - 1]];
                          setTargets(key, next);
                        }}>{t("ce_cf_move_up")}</Button>
                        <Button size="xs" variant="ghost" onClick={() => setTargets(key, targets.filter((_, i) => i !== targetIndex))}>
                          {t("ce_cf_remove_target")}
                        </Button>
                      </div>
                    ))}
                    {key === "aspect_ratio" && targets?.map((target, targetIndex) => (
                      <div key={`${target.node}.${target.input}`} className="flex flex-wrap items-center gap-3">
                        <TargetLabel target={target} />
                        {Array.from(new Set(["16:9", "9:16", ...Object.keys(target.values ?? {})])).map((ratio) => (
                          <label key={ratio} className="flex items-center gap-2 text-xs text-muted-foreground">
                            {t("ce_cf_aspect_value", { ratio })}
                            <Input
                              value={target.values?.[ratio] ?? ""}
                              placeholder={t("ce_cf_aspect_value_placeholder")}
                              onChange={(event) => {
                                const values = { ...target.values };
                                if (event.target.value) values[ratio] = event.target.value;
                                else delete values[ratio];
                                setTargets(key, targets.map((item, i) => i === targetIndex ? { ...item, values } : item));
                              }}
                              className="w-48"
                            />
                          </label>
                        ))}
                      </div>
                    ))}
                    <div className="flex flex-wrap items-center gap-3">
                      <ManualPicker
                        bindingKey={key}
                        nodes={nodes}
                        onPick={(target) => {
                          const current = targets ?? [];
                          if (isListBindingKey(key)) {
                            if (current.some((entry) => sameTarget(entry, target))) return;
                            setTargets(key, toggleListTarget(key === "reference_audio" ? [] : candidates, current, target));
                            return;
                          }
                          if (!isMultiTargetBindingKey(key)) {
                            setTargets(key, [target]);
                            return;
                          }
                          if (current.some((entry) => sameTarget(entry, target))) return;
                          setTargets(key, [...current, target]);
                        }}
                      />
                      <BindingExtras
                        bindingKey={key}
                        targets={targets}
                        onChange={(next) => setTargets(key, next)}
                      />
                      <span className="ml-auto inline-flex items-center gap-1">
                        {!required && status !== "unsupported" && (
                          <Button
                            variant="ghost"
                            size="xs"
                            title={t("ce_cf_mark_unsupported_hint")}
                            onClick={() => onChange(key, { kind: "unsupported" })}
                          >
                            <X aria-hidden data-icon="inline-start" />
                            {t("ce_cf_mark_unsupported")}
                          </Button>
                        )}
                        <Button
                          variant="ghost"
                          size="xs"
                          title={t("ce_cf_reinfer_hint")}
                          disabled={reinferring !== null}
                          onClick={() => onReinfer(key)}
                        >
                          {reinferring === key ? (
                            <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
                          ) : (
                            <RefreshCw aria-hidden data-icon="inline-start" />
                          )}
                          {t("ce_cf_reinfer")}
                        </Button>
                      </span>
                    </div>
                  </div>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
