import { useState } from "react";
import { useTranslation } from "react-i18next";
import { materialsApi } from "@/api/materials";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { LibraryItem, MediaType } from "@/types/materials";
import { errMsg } from "@/utils/async";
import { Gallery } from "./Gallery";

type Purpose =
  | "reference_image"
  | "style_reference"
  | "asset_sheet"
  | "storyboard"
  | "end_frame"
  | "extra_ref"
  | "audio";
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
  const [error, setError] = useState("");
  const tabs = [...(projectName ? ["project", ...(type === "image" ? ["sources"] : [])] : []), "global", "local"];
  async function accept(items: LibraryItem[], files: File[] = []) {
    if (busy) return;
    setBusy(true);
    try {
      const result: LibraryItem[] = [];
      for (const file of files) {
        if (!types.some((m) => file.type.startsWith(m + "/"))) throw new Error(t("mat_invalid"));
        result.push(await materialsApi.upload(projectName, file));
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
      <DialogContent size="xl" className="glass-surface h-[76dvh]">
        <DialogHeader>
          <DialogTitle>{t("mat_" + purpose)}</DialogTitle>
        </DialogHeader>
        <div className="overflow-x-auto px-3 py-1">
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
            className="m-4 grid flex-1 place-content-center gap-3 rounded-xl border border-dashed text-center"
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              upload(e.dataTransfer.files);
            }}
          >
            {t("mat_drop")}
            <input
              type="file"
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
                  className="focus-ring w-full hover:bg-muted aria-pressed:bg-primary/20"
                  onClick={() =>
                    multiple
                      ? choose(
                          selected ? chosen.filter((c) => c.relative_path !== item.relative_path) : [...chosen, item],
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
          <Button className="m-3 self-end" disabled={busy || !chosen.length} onClick={() => void accept(chosen)}>
            {t("mat_select")} · {chosen.length}
          </Button>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function PickerButton({
  label,
  disabled,
  ...props
}: Omit<PickerProps, "onClose"> & { label?: string; disabled?: boolean }) {
  const { t } = useTranslation("dashboard");
  const [open, toggle] = useState(false);
  return (
    <>
      <Button type="button" variant="outline" size="sm" disabled={disabled} onClick={() => toggle(true)}>
        {label ?? t("mat_" + props.purpose)}
      </Button>
      {open && <MaterialPickerDialog {...props} onClose={() => toggle(false)} />}
    </>
  );
}
