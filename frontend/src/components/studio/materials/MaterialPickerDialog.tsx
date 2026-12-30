import { Check, ImagePlus, Plus, UploadCloud } from "lucide-react";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { materialsApi } from "@/api/materials";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { LibraryItem, MediaType } from "@/types/materials";
import { errMsg } from "@/utils/async";
import { Gallery } from "./Gallery";

type Purpose =
  "reference_image" | "style_reference" | "asset_sheet" | "storyboard" | "end_frame" | "extra_ref" | "audio";
interface PickerProps {
  projectName?: string;
  purpose: Purpose;
  mediaTypes?: MediaType[];
  multiple?: boolean;
  onPick: (items: LibraryItem[]) => void | Promise<void>;
  onClose: () => void;
}

export function MaterialPickerDialog({ projectName, purpose, mediaTypes, multiple, onPick, onClose }: PickerProps) {
  const { t } = useTranslation("dashboard");
  const type = purpose === "audio" ? "audio" : "image";
  const types = mediaTypes?.filter((m) => m === type) ?? [type];
  const [tab, select] = useState(projectName ? "project" : "global");
  const [chosen, choose] = useState<LibraryItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [dragging, drag] = useState(false);
  const [error, setError] = useState("");
  const uploaded = useRef(new Map<File, LibraryItem>());
  const tabs = [...(projectName ? ["project", ...(type === "image" ? ["sources"] : [])] : []), "global", "local"];
  async function accept(items: LibraryItem[], files: File[] = []) {
    if (busy) return;
    setError("");
    for (const file of files) {
      if (!types.some((m) => file.type.startsWith(m + "/"))) {
        setError(t("mat_invalid"));
        return;
      }
    }
    setBusy(true);
    try {
      const result: LibraryItem[] = [];
      for (const file of files) {
        const cached = uploaded.current.get(file);
        if (cached) {
          result.push(cached);
        } else {
          const created = await materialsApi.upload(projectName, file);
          uploaded.current.set(file, created);
          result.push(created);
        }
      }
      for (const item of items) {
        if (projectName && "id" in item && item.scope === "global")
          result.push(await materialsApi.adopt(projectName, item.id));
        else if (
          projectName &&
          !("id" in item) &&
          (purpose === "extra_ref" || purpose === "asset_sheet" || purpose === "storyboard")
        )
          result.push(await materialsApi.save(projectName, item));
        else result.push(item);
      }
      await onPick(result);
      onClose();
    } catch (e) {
      setError(errMsg(e));
      setBusy(false);
    }
  }
  function upload(files: FileList | null) {
    if (files?.length) void accept([], multiple ? Array.from(files) : [files[0]]);
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <DialogContent size="xl" className="mat-picker glass-surface h-[76dvh] rounded-3xl">
        <DialogHeader>
          <DialogTitle>{t("mat_" + purpose)}</DialogTitle>
        </DialogHeader>
        <div className="shrink-0 overflow-x-auto px-5 pt-3 pb-1">
          <SegmentedControl
            label={t("mat_origin")}
            value={tab}
            onChange={(v) => {
              select(v);
              choose([]);
              setError("");
            }}
            options={tabs.map((value) => ({ value, label: t("mat_" + value), disabled: busy }))}
          />
        </div>
        {tab === "local" ? (
          <label
            className="m-5 grid cursor-pointer flex-1 place-content-center justify-items-center gap-3 rounded-2xl border border-dashed border-primary/40 bg-primary/5 p-4 text-center font-medium transition-colors duration-150 ease-(--sg-ease-out) hover:bg-primary/10 focus-within:ring-2 focus-within:ring-ring data-dragging:bg-primary/15"
            data-dragging={dragging || undefined}
            onDragEnter={() => drag(true)}
            onDragLeave={() => drag(false)}
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              drag(false);
              upload(e.dataTransfer.files);
            }}
          >
            <span className="pointer-events-none grid size-14 place-items-center rounded-full bg-primary/10 text-primary">
              <UploadCloud />
            </span>
            {t("mat_drop")}
            <input
              type="file"
              className="sr-only"
              multiple={multiple}
              disabled={busy}
              accept={types.map((m) => m + "/*").join(",")}
              onChange={(e) => {
                upload(e.target.files);
                e.target.value = "";
              }}
            />
          </label>
        ) : (
          <Gallery
            picker
            onUpload={() => {
              select("local");
              choose([]);
              setError("");
            }}
            key={tab}
            project={tab === "global" ? undefined : projectName}
            sources={tab === "sources"}
            types={types}
          >
            {(item, _, preview) => {
              const selected = chosen.some((c) => c.relative_path === item.relative_path);
              return (
                <button
                  type="button"
                  aria-pressed={selected}
                  disabled={busy}
                  className="mat-preview focus-ring block w-full text-left"
                  onClick={() =>
                    multiple
                      ? choose(
                          selected
                            ? chosen.filter((c) => c.relative_path !== item.relative_path)
                            : [...chosen, item],
                        )
                      : void accept([item])
                  }
                >
                  {preview}
                </button>
              );
            }}
          </Gallery>
        )}
        {error && (
          <p className="p-3 text-destructive" role="alert">
            {error}
          </p>
        )}
        {multiple && tab !== "local" && (
          <DialogFooter className="flex-wrap">
            <output className="mr-auto text-xs text-muted-foreground tabular-nums">
              {t("mat_selected", { n: chosen.length })}
            </output>
            <Button
              className="rounded-full"
              variant="ghost"
              disabled={busy || !chosen.length}
              onClick={() => choose([])}
            >
              {t("mat_clear_selection")}
            </Button>
            <Button className="rounded-full" disabled={busy || !chosen.length} onClick={() => void accept(chosen)}>
              <Check />
              {t("mat_select")} · {chosen.length}
            </Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function PickerButton({
  label,
  compact,
  dashed,
  disabled,
  ...props
}: Omit<PickerProps, "onClose"> & { label?: string; compact?: boolean; dashed?: boolean; disabled?: boolean }) {
  const { t } = useTranslation("dashboard");
  const [open, toggle] = useState(false);
  return (
    <>
      <Button
        type="button"
        variant={dashed ? "ghost" : compact ? "secondary" : "outline"}
        className={dashed ? "h-7 rounded-full border border-dashed border-border bg-transparent px-2 text-xs text-muted-foreground hover:border-primary" : compact ? "h-8 rounded-full border-foreground/15 bg-background text-xs dark:border-border/70 dark:bg-transparent" : undefined}
        size="sm"
        disabled={disabled}
        onClick={() => toggle(true)}
      >
        {dashed ? <Plus aria-hidden /> : compact && <ImagePlus />}
        {label ?? t("mat_" + props.purpose)}
      </Button>
      {open && <MaterialPickerDialog {...props} onClose={() => toggle(false)} />}
    </>
  );
}
