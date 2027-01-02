import { AssetRowsSkeleton } from "../../shared/StudioSkeleton";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, Search } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import type { AssetType } from "@/types/assets/asset";
import { ASSET_TYPE_ICON } from "../model/asset-type-icons";
import { AssetThumb } from "../AssetThumb";
import { LoadMoreSentinel } from "../LoadMoreSentinel";
import { useAssetPages } from "../model/useAssetPages";

interface Props {
  type: AssetType;
  existingNames: Set<string>;
  onClose: () => void;
  onImport: (assetIds: string[]) => void;
}

export function AssetPickerModal({ type, existingNames, onClose, onImport }: Props) {
  const { t } = useTranslation("assets");
  const [open, setOpen] = useState(true);
  const [q, setQ] = useState("");
  const debouncedQ = useDebouncedValue(q, 250).trim();
  const pages = useAssetPages({ type, q: debouncedQ });
  const [selected, setSelected] = useState<ReadonlyMap<string, string>>(new Map());
  // 搜索切页后也要能排除已通过其他操作加入项目的同名资产。
  const available = new Map([...selected].filter(([, name]) => !existingNames.has(name)));
  if (available.size !== selected.size) setSelected(available);
  const Icon = ASSET_TYPE_ICON[type];
  const typeLabel = t(`type.${type}`);

  const toggle = (id: string, name: string) => {
    setSelected((prev) => {
      const next = new Map(prev);
      if (next.has(id)) next.delete(id);
      else next.set(id, name);
      return next;
    });
  };

  return (
    <Dialog
      open={open}
      onOpenChange={setOpen}
      onOpenChangeComplete={(visible) => { if (!visible) onClose(); }}
    >
      <DialogContent size="xl">
        <DialogHeader>
          <DialogTitle>{t(`picker_title_${type}`)}</DialogTitle>
          <DialogDescription aria-live="polite">
            {pages.loading ? null : t("picker_match_count", { count: pages.total, type: typeLabel })}
          </DialogDescription>
          <InputGroup className="mt-2">
            <InputGroupAddon>
              <Search aria-hidden />
            </InputGroupAddon>
            <InputGroupInput
              type="search"
              aria-label={t("search_label")}
              placeholder={t("search_placeholder")}
              value={q}
              onChange={(event) => setQ(event.target.value)}
            />
          </InputGroup>
        </DialogHeader>
        <DialogBody>
          {pages.loading ? (
            <AssetRowsSkeleton />
          ) : pages.error ? (
            <div className="flex flex-col items-center gap-3 py-16 text-center">
              <p role="alert" className="text-sm text-destructive">
                {t("library_load_failed", { message: pages.error })}
              </p>
              <Button variant="outline" onClick={pages.retry}>
                {t("retry")}
              </Button>
            </div>
          ) : pages.items.length === 0 ? (
            <p className="py-16 text-center text-sm text-muted-foreground">
              {debouncedQ
                ? t("library_no_match", { type: typeLabel, query: debouncedQ })
                : t(`library_empty_${type}`)}
            </p>
          ) : (
            <div className="flex flex-col gap-3">
              <ul className="grid grid-cols-[repeat(auto-fill,minmax(160px,1fr))] gap-3">
                {pages.items.map((asset) => {
                  const inProject = existingNames.has(asset.name);
                  const isSelected = selected.has(asset.id);
                  return (
                    <li key={asset.id} className="flex min-w-0">
                      <button
                        type="button"
                        disabled={inProject}
                        aria-pressed={isSelected}
                        onClick={() => toggle(asset.id, asset.name)}
                        className={cn(
                          "relative flex min-w-0 flex-1 flex-col gap-1.5 rounded-lg border bg-card p-2 text-left outline-none transition-colors duration-fast focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
                          isSelected ? "border-primary bg-primary/10" : "border-border hover:border-input",
                        )}
                      >
                        <AssetThumb type={asset.type}
                          imageUrl={API.getGlobalAssetUrl(asset.image_path, asset.updated_at, { width: 320 })}
                          alt=""
                          fallback={<Icon aria-hidden className="size-6" />}
                          className="rounded-md"
                        />
                        <TruncatedText text={asset.name} focusable={false} className="w-full text-sm font-medium" />
                        {inProject ? (
                          <span className="text-xs text-muted-foreground">{t("already_in_project")}</span>
                        ) : asset.description ? (
                          <TruncatedText text={asset.description} focusable={false} className="w-full text-xs text-muted-foreground" />
                        ) : null}
                        {isSelected && (
                          <span
                            aria-hidden
                            className="absolute top-3 right-3 flex size-5 items-center justify-center rounded-full bg-primary text-primary-foreground"
                          >
                            <Check className="size-3" />
                          </span>
                        )}
                      </button>
                    </li>
                  );
                })}
              </ul>
              <LoadMoreSentinel
                hasMore={pages.hasMore}
                loading={pages.loadingMore}
                error={pages.moreError}
                itemCount={pages.items.length}
                onReach={pages.loadMore}
                onRetry={pages.retry}
              />
            </div>
          )}
        </DialogBody>
        <DialogFooter>
          <span className="mr-auto text-sm text-muted-foreground tabular-nums">
            {t("picker_selected", { count: selected.size })}
          </span>
          <DialogClose render={<Button variant="outline" />}>{t("cancel")}</DialogClose>
          <Button disabled={selected.size === 0} onClick={() => onImport([...selected.keys()])}>
            {t("import_count", { count: selected.size })}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
