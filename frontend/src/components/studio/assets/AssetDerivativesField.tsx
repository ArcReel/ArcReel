import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader2, Plus } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Textarea } from "@/components/ui/textarea";
import { RetainedEditUnit } from "@/components/shared/edit-unit/RetainedEditUnit";
import { errMsg } from "@/utils/async";
import { useGenerationEstimate } from "@/hooks/useGenerationEstimate";
import type { AssetDerivativeEntry, DerivativeOwnerType, GenerationEstimateRequest } from "@/types";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { AssetImageDialog } from "./dialogs/AssetImageDialog";
import type { SheetSelection } from "./sheet-generation";
import { AssetDerivativeRow } from "./AssetDerivativeRow";
import { DERIVATIVE_CONFIG } from "./model/gallery-model";
import { useTrackWrite } from "./model/useAssetWrites";

interface AssetDerivativesFieldProps {
  studio: SheetSelection;
  projectName: string;
  assetType: DerivativeOwnerType;
  ownerName: string;
  derivatives: Record<string, AssetDerivativeEntry>;
  ownerHasSheet: boolean;
  busy: boolean;
}

export function AssetDerivativesField({
  studio,
  projectName,
  assetType,
  ownerName,
  derivatives,
  ownerHasSheet,
  busy,
}: AssetDerivativesFieldProps) {
  const { t } = useTranslation(["assets", "common"]);
  const { prefix } = DERIVATIVE_CONFIG[assetType];
  const entries = Object.entries(derivatives);
  const request = useMemo<GenerationEstimateRequest | null>(() => {
    const ids = Object.keys(derivatives).map(name => `${assetType}/${ownerName}/${name}`);
    return ids.length ? { action: "asset", scope: "batch", unit_ids: ids, force: true } : null;
  }, [assetType, ownerName, derivatives]);
  const quote = useGenerationEstimate(request);
  const [rowKeys, setRowKeys] = useState<{ byName: Record<string, string>; next: number }>({ byName: {}, next: 0 });
  if (entries.some(([name]) => !(name in rowKeys.byName))) {
    setRowKeys((prev) => {
      const byName = { ...prev.byName };
      let next = prev.next;
      for (const [name] of entries) if (!(name in byName)) byName[name] = `row-${next++}`;
      return { byName, next };
    });
  }
  const [viewing, setViewing] = useState<{ src: string; alt: string; title: string; open: boolean } | null>(null);

  const handleRenamed = useCallback((from: string, to: string) => {
    setRowKeys((prev) => {
      const { [from]: key, ...rest } = prev.byName;
      return key === undefined ? prev : { ...prev, byName: { ...rest, [to]: key } };
    });
  }, []);

  const liveRows = new Map(
    entries.flatMap(([name, derivative]) => {
      const key = rowKeys.byName[name];
      return key === undefined ? [] : [[key, { name, derivative }] as const];
    }),
  );
  const [rowOrder, setRowOrder] = useState(() => [...liveRows.keys()]);
  const ordered = new Set(rowOrder);
  const addedKeys = [...liveRows.keys()].filter((key) => !ordered.has(key));
  if (addedKeys.length > 0) setRowOrder([...rowOrder, ...addedKeys]);
  const removeRow = useCallback((key: string) => setRowOrder((prev) => prev.filter((item) => item !== key)), []);

  return (
    <div className="flex flex-col gap-2">
      {rowOrder.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t(`assets:${prefix}derivative_hint`)}</p>
      ) : (
        <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
          {rowOrder.map((key) => {
            const row = liveRows.get(key);
            return (
              <RetainedEditUnit
                key={key}
                identity={row ? key : `${key}:removed`}
                value={row ?? null}
                message={t(`assets:${prefix}editor_derivative_removed`)}
              >
                {(shown) => shown ? (
                  <AssetDerivativeRow
                    studio={studio}
                    quote={quote}
                    projectName={projectName}
                    assetType={assetType}
                    ownerName={ownerName}
                    name={shown.name}
                    derivative={shown.derivative}
                    ownerHasSheet={ownerHasSheet}
                    busy={busy}
                    onView={(image) => setViewing({ ...image, open: true })}
                    onRenamed={handleRenamed}
                  />
                ) : <RemovedRow rowKey={key} onRemoved={removeRow} />}
              </RetainedEditUnit>
            );
          })}
        </ul>
      )}
      <AddDerivative projectName={projectName} assetType={assetType} ownerName={ownerName} busy={busy} />
      <AssetImageDialog
        src={viewing?.open ? viewing.src : null}
        title={viewing?.title ?? ""}
        alt={viewing?.alt ?? ""}
        onClose={() => setViewing((prev) => (prev ? { ...prev, open: false } : prev))}
      />
    </div>
  );
}

function RemovedRow({ rowKey, onRemoved }: { rowKey: string; onRemoved: (key: string) => void }) {
  useEffect(() => onRemoved(rowKey), [rowKey, onRemoved]);
  return null;
}

function AddDerivative({
  projectName,
  assetType,
  ownerName,
  busy,
}: {
  projectName: string;
  assetType: DerivativeOwnerType;
  ownerName: string;
  busy: boolean;
}) {
  const { t } = useTranslation(["assets", "common"]);
  const { prefix } = DERIVATIVE_CONFIG[assetType];
  const nameId = useId();
  const descriptionId = useId();
  const nameRef = useRef<HTMLInputElement>(null);
  const track = useTrackWrite();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reset = () => {
    setName("");
    setDescription("");
    setError(null);
  };

  const submit = async () => {
    const trimmed = name.trim();
    if (!trimmed || submitting) return;
    if (busy) {
      setError(t(`assets:${prefix}derivative_busy_hint`));
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await track(
        API.addAssetDerivative(projectName, assetType, ownerName, trimmed, description.trim()).then(() =>
          refreshAfterWrite(projectName, t),
        ),
      );
      reset();
      setOpen(false);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        if (!next && submitting) return;
        if (next && busy) return;
        setOpen(next);
        if (!next) reset();
      }}
    >
      <PopoverTrigger render={<Button variant="outline" size="sm" className="self-start" disabled={busy} />}>
        <Plus aria-hidden data-icon="inline-start" />
        {t(`assets:${prefix}derivative_add`)}
      </PopoverTrigger>
      <PopoverContent align="start" initialFocus={nameRef} className="w-80">
        <form
          className="flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={nameId}>{t(`assets:${prefix}derivative_name`)}</Label>
            <Input
              ref={nameRef}
              id={nameId}
              value={name}
              disabled={submitting}
              onChange={(e) => setName(e.target.value)}
              placeholder={t(`assets:${prefix}derivative_name_placeholder`)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={descriptionId}>{t(`assets:${prefix}derivative_description`)}</Label>
            <Textarea
              id={descriptionId}
              value={description}
              disabled={submitting}
              onChange={(e) => setDescription(e.target.value)}
              placeholder={t(`assets:${prefix}derivative_description_placeholder`)}
              rows={2}
            />
          </div>
          {error ? (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          ) : null}
          <Button type="submit" size="sm" className="self-end" disabled={submitting || name.trim().length === 0}>
            {submitting ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : null}
            {t("common:add")}
          </Button>
        </form>
      </PopoverContent>
    </Popover>
  );
}
