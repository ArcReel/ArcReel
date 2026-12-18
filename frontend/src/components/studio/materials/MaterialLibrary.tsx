import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Ellipsis, Star, Upload } from "lucide-react";
import { materialsApi } from "@/api/materials";
import { Button } from "@/components/ui/button";
import { Popover, PopoverTrigger, PopoverContent } from "@/components/ui/popover";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useAppStore } from "@/stores/app-store";
import type { LibraryItem, MaterialRecord } from "@/types/materials";
import { errMsg } from "@/utils/async";
import { Gallery } from "./Gallery";
import { MaterialActions, type Action } from "./MaterialActions";
import { MaterialComposer, useComposer } from "./MaterialComposer";
import { MaterialDarkroomModal } from "./MaterialDarkroomModal";

export function MaterialLibrary({ projectName: project }: { projectName?: string }) {
  const { t } = useTranslation("dashboard");
  const composer = useComposer(project);
  const [tab, select] = useState("owned");
  const sources = tab === "sources";
  const [revision, bump] = useState(0);
  const [preview, view] = useState<{ item: LibraryItem; items: LibraryItem[] }>();
  const [action, ask] = useState<Action>();
  const [selected, choose] = useState<MaterialRecord[]>();
  const [menu, open] = useState("");
  const input = useRef<HTMLInputElement>(null);
  function done() {
    ask(undefined);
    choose(undefined);
    bump((n) => n + 1);
    useAppStore.getState().pushToast(t("common:success"), "success");
  }
  function write(promise: Promise<unknown>) {
    void promise.then(done, (e: unknown) => useAppStore.getState().pushToast(errMsg(e), "error"));
  }
  const tools = (
    <>
      {project && (
        <SegmentedControl
          label={t("mat_origin")}
          value={tab}
          onChange={(v) => {
            select(v);
            choose(undefined);
          }}
          options={[
            { value: "owned", label: t("studio_materials") },
            { value: "sources", label: t("mat_sources") },
          ]}
        />
      )}
      {!sources && (
        <>
          <input
            hidden
            ref={input}
            type="file"
            multiple
            accept="image/*,video/mp4,audio/*"
            onChange={(e) => {
              const files = Array.from(e.target.files ?? []);
              e.target.value = "";
              write(Promise.all(files.map((file) => materialsApi.upload(project, file))));
            }}
          />
          <Button size="sm" onClick={() => input.current?.click()}>
            <Upload />
            {t("common:upload")}
          </Button>
          <Button size="sm" variant="outline" onClick={() => choose(selected ? undefined : [])}>
            {selected ? t("common:cancel") : t("mat_batch")}
          </Button>
          {selected && (
            <Button
              size="sm"
              variant="destructive"
              disabled={!selected.length}
              onClick={() => ask({ kind: "delete", items: selected })}
            >
              {t("common:delete")} · {selected.length}
            </Button>
          )}
        </>
      )}
    </>
  );
  return (
    <section className="surface-island flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden text-foreground">
      <Gallery key={tab} project={project} sources={sources} revision={revision} toolbar={tools}>
        {(item, items, card) => {
          const owned = "id" in item ? item : null;
          const picked = selected?.some((i) => i.id === owned?.id);
          const image = item.media_type === "image";
          const button = (label: string, fn: () => void) => (
            <Button
              variant="ghost"
              className="justify-start"
              onClick={() => {
                open("");
                fn();
              }}
            >
              {label}
            </Button>
          );
          return (
            <>
              <button
                type="button"
                className="focus-ring block w-full hover:bg-muted aria-pressed:bg-primary/20"
                aria-pressed={picked}
                disabled={!!selected && !picked && selected.length >= 200}
                onClick={() =>
                  selected && owned
                    ? choose(picked ? selected.filter((i) => i.id !== owned.id) : [...selected, owned])
                    : view({ item, items })
                }
              >
                {card}
              </button>
              {!selected && (
                <div className="flex items-center justify-end gap-1 px-2 pb-2">
                  {image && (
                    <Button className="mr-auto" size="sm" variant="secondary" onClick={() => composer.add([item])}>
                      {t("mat_use")}
                    </Button>
                  )}
                  {owned && (
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      aria-pressed={owned.favorite}
                      aria-label={t("mat_favorite")}
                      onClick={() => write(materialsApi.patch(project, owned.id, { favorite: !owned.favorite }))}
                    >
                      <Star className={owned.favorite ? "fill-current" : ""} />
                    </Button>
                  )}
                  <Popover
                    open={menu === item.relative_path}
                    onOpenChange={(yes) => open(yes ? item.relative_path : "")}
                  >
                    <PopoverTrigger
                      render={
                        <Button variant="ghost" size="icon-sm" aria-label={t("mat_actions") + " · " + item.name} />
                      }
                    >
                      <Ellipsis />
                    </PopoverTrigger>
                    <PopoverContent
                      align="end"
                      className="glass-surface grid max-h-[var(--available-height)] w-auto gap-1 overflow-y-auto p-1"
                    >
                      {image && button(t("mat_to_video"), () => composer.add([item], "start_frame"))}
                      {owned?.generation_params?.model &&
                        owned.prompt &&
                        button(t("mat_repeat"), () => void composer.repeat(owned))}
                      {project && button(t("mat_edit"), () => ask({ kind: "edit", item }))}
                      {project &&
                        !("id" in item) &&
                        button(t("mat_save"), () => write(materialsApi.save(project, item)))}
                      {owned && (
                        <>
                          {project && image && button(t("mat_apply"), () => ask({ kind: "apply", item: owned }))}
                          {project
                            ? button(t("mat_promote"), () => write(materialsApi.promote(project, owned.id)))
                            : button(t("mat_adopt"), () => ask({ kind: "adopt", item: owned }))}
                          {button(t("mat_rename"), () => ask({ kind: "rename", item: owned }))}
                          {button(t("common:delete"), () => ask({ kind: "delete", items: [owned] }))}
                        </>
                      )}
                    </PopoverContent>
                  </Popover>
                </div>
              )}
            </>
          );
        }}
      </Gallery>
      <MaterialComposer composer={composer} />
      {preview && (
        <MaterialDarkroomModal
          project={project}
          {...preview}
          close={() => view(undefined)}
          error={composer.error}
          reuse={(item) => composer.repeat(item, true)}
        />
      )}
      {action && <MaterialActions project={project} action={action} close={() => ask(undefined)} done={done} />}
    </section>
  );
}
