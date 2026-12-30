import { useCallback, useId, useRef, useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { Loader2, Plus } from "lucide-react";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "cn";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { errMsg } from "@/utils/async";
import type { AssetDerivativeEntry, DerivativeOwnerType } from "@/types";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useProjectsStore } from "@/stores/projects-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import type { SheetSelection } from "./sheet-generation";
import { DERIVATIVE_CONFIG, sheetPathOf } from "./model/gallery-model";
import { hasActiveDerivativeId } from "./model/assetBusyGuard";
import { useTrackWrite } from "./model/useAssetWrites";

export function AssetVariantSwitcher({ studio, projectName, assetType, ownerName, derivatives, basePath, generating, busy, guardSwitch, focusSwitcherRef }: {
  studio: SheetSelection;
  projectName: string;
  assetType: DerivativeOwnerType;
  ownerName: string;
  derivatives: Record<string, AssetDerivativeEntry>;
  basePath: string | null;
  guardSwitch: boolean;
  focusSwitcherRef: RefObject<boolean>;
  generating: boolean;
  busy: boolean;
}) {
  const { t } = useTranslation("assets");
  const { prefix, task, icon: Icon } = DERIVATIVE_CONFIG[assetType];
  const active = useActiveResourceIds(task, projectName);
  const fingerprints = useProjectsStore(s => s.assetFingerprints);
  const confirmLeave = useConfirmLeave();
  const reveal = useCallback((node: HTMLButtonElement | null) => {
    if (!node) return;
    if (focusSwitcherRef.current) {
      focusSwitcherRef.current = false;
      node.focus({ preventScroll: true });
    }
    node.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [focusSwitcherRef]);
  const pill = (name: string | null, path?: string | null) => {
    const id = name ? `${ownerName}/${name}` : ownerName;
    const selected = name === (studio.derivative || null);
    const loading = name ? hasActiveDerivativeId(active, id) : generating;
    const row = studio.byId.get(`${assetType}/${id}`);
    const status = loading ? "generating" : row?.status ?? (path ? "current" : "missing");
    const label = name ?? t(assetType === "scene" ? "base_scene" : "base_look");
    return (
      <button type="button" key={id} ref={selected ? reveal : undefined}
        aria-pressed={selected}
        title={`${label} · ${t(`gallery_marker.${status}`)}`}
        className="focus-ring inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-border bg-muted/50 pr-2 pl-1 text-xs text-muted-foreground hover:border-primary/45 hover:text-foreground aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:font-semibold aria-pressed:text-foreground"
        onClick={() => {
          if (selected) return;
          const select = () => {
            focusSwitcherRef.current = true;
            studio.selectDerivative(name);
          };
          if (guardSwitch) confirmLeave(select);
          else select();
        }}>
        <span className={cn("grid place-items-center overflow-hidden rounded-sm bg-muted",
          assetType === "scene" ? "h-[15px] w-[26px]" : "h-[20px] w-[15px]")}>
          {path && row?.status !== "missing"
            ? <img alt="" loading="lazy" className="size-full object-cover"
                src={API.getFileUrl(projectName, path, fingerprints[path] ?? null, { width: 160 })} />
            : <Icon aria-hidden className="size-3" />}
        </span>
        <span className="max-w-28 truncate">{label}</span>
        <span aria-hidden className={cn("size-1.5 rounded-full", {
          current: "bg-emerald-600", stale: "bg-warn", blocked: "bg-warn",
          missing: "bg-muted-foreground/40", generating: "animate-breath bg-primary",
        }[status])} />
      </button>
    );
  };
  return (
    <div role="group" aria-label={t(`${prefix}derivatives`)} className="flex min-w-0 items-center gap-1.5 px-4 pt-1">
      <div className="flex min-w-0 flex-1 gap-1.5 overflow-x-auto py-1 [scrollbar-width:thin]">
        {pill(null, basePath)}
        {Object.entries(derivatives).map(([name, entry]) => pill(name, sheetPathOf(assetType, entry)))}
      </div>
      <AddDerivative projectName={projectName} assetType={assetType} ownerName={ownerName} busy={busy} />
    </div>
  );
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
      <PopoverTrigger render={<Button variant="outline" size="sm" className="shrink-0 border-dashed px-2" disabled={busy} />}>
        <Plus aria-hidden data-icon="inline-start" />
        {t(`assets:${prefix}derivative_add`)}
      </PopoverTrigger>
      <PopoverContent align="end" initialFocus={nameRef} className="w-80">
        <form
          className="flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <p className="text-xs text-muted-foreground">{t(`assets:${prefix}derivative_hint`)}</p>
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
