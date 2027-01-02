import { SaveToGlobal } from "../shared/SaveToGlobal";
import { useRef, useState, type ReactNode } from "react";
import { useShallow } from "zustand/react/shallow";
import { useTranslation } from "react-i18next";
import { Ellipsis, ImagePlus, ListChecks, Star, Trash2, Upload } from "lucide-react";
import { materialsApi } from "@/api/materials";
import { Button } from "@/components/ui/button";
import { Popover, PopoverTrigger, PopoverContent } from "@/components/ui/popover";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useAppStore } from "@/stores/app-store";
import { useAuthStore } from "@/stores/auth-store";
import { selectActiveTasks, useTasksStore } from "@/stores/tasks-store";
import type { LibraryItem, MaterialRecord } from "@/types/materials";
import { errMsg } from "@/utils/async";
import { galleryCache, invalidateGalleryCache } from "../navigation-cache";
import { Gallery } from "./Gallery";
import { MaterialActions, type Action } from "./MaterialActions";
import { MaterialComposer, useComposer } from "./MaterialComposer";
import { MaterialDarkroomModal } from "./MaterialDarkroomModal";

export function MaterialLibrary({ projectName: project, leading }: { projectName?: string; leading?: ReactNode }) {
  const { t } = useTranslation("dashboard");
  const composer = useComposer(project);
  const [tab, select] = useState("owned");
  const sources = tab === "sources";
  const tasks = useTasksStore(
    useShallow((state) => {
      if (sources) return [];
      return selectActiveTasks(state).filter(
        (task) =>
          task.project_name === (project ?? null) &&
          (task.task_type === "free_image" || task.task_type === "free_video"),
      );
    }),
  );
  const [revision, bump] = useState(0);
  const [preview, view] = useState<LibraryItem>();
  const [action, ask] = useState<Action>();
  const [selected, choose] = useState<MaterialRecord[]>();
  const [menu, open] = useState("");
  const input = useRef<HTMLInputElement>(null);
  function done() {
    const sessionVersion = useAuthStore.getState().sessionVersion;
    if (action?.kind === "adopt") galleryCache.invalidatePrefix(`${sessionVersion}\0`);
    else invalidateGalleryCache(sessionVersion, project);
    ask(undefined);
    choose(undefined);
    bump((n) => n + 1);
    useAppStore.getState().pushToast(t("common:success"), "success");
  }
  function write(promise: Promise<unknown>, crossScope = false) {
    void promise.then(() => {
      if (crossScope) invalidateGalleryCache(useAuthStore.getState().sessionVersion);
      done();
    }, (e: unknown) => useAppStore.getState().pushToast(errMsg(e), "error"));
  }
  const upload = () => input.current?.click();
  const navigation = project ? (
    <SegmentedControl
      className="mat-nav shrink-0"
      label={t("mat_origin")}
      value={tab}
      onChange={(v) => {
        select(v);
        choose(undefined);
      }}
      options={[
        { value: "owned", label: t("mat_owned") },
        { value: "sources", label: t("mat_sources") },
      ]}
    />
  ) : (
    leading
  );
  const tools = !sources && (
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
          if (!files.length) return;
          void Promise.allSettled(files.map((file) => materialsApi.upload(project, file))).then((results) => {
            const succeeded = results.filter((r) => r.status === "fulfilled").length;
            const failed = results.flatMap((r, i) =>
              r.status === "rejected" ? [`${files[i].name}: ${errMsg(r.reason)}`] : [],
            );
            if (succeeded > 0) {
              invalidateGalleryCache(useAuthStore.getState().sessionVersion, project);
              bump((n) => n + 1);
            }
            if (!failed.length) useAppStore.getState().pushToast(t("common:success"), "success");
            else useAppStore.getState().pushToast(failed.join("; "), "error");
          });
        }}
      />
      <Button
        className="rounded-full"
        variant="ghost"
        aria-pressed={!!selected}
        onClick={() => choose(selected ? undefined : [])}
      >
        <ListChecks />
        {selected ? t("common:done") : t("mat_batch")}
      </Button>
      <Button className="h-9 rounded-full px-4" onClick={upload}>
        <Upload />
        {t("common:upload")}
      </Button>
    </>
  );
  const selection = selected && (
    <div className="ml-auto flex flex-wrap items-center gap-1 rounded-2xl bg-primary/8 py-1 pr-1 pl-3 text-xs">
      <output className="font-medium tabular-nums">{t("mat_selected", { n: selected.length })}</output>
      <Button size="sm" variant="ghost" disabled={!selected.length} onClick={() => choose([])}>
        {t("mat_clear_selection")}
      </Button>
      <Button
        size="sm"
        variant="destructive"
        disabled={!selected.length}
        onClick={() => ask({ kind: "delete", items: selected })}
      >
        <Trash2 />
        {t("common:delete")}
      </Button>
    </div>
  );
  return (
    <section className="mat-library surface-island relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden text-foreground">
      <Gallery
        key={JSON.stringify([project, tab])}
        tasks={tasks}
        project={project}
        sources={sources}
        revision={revision}
        leading={navigation}
        toolbar={tools}
        selection={selection}
        onUpload={sources ? undefined : upload}
        renderPreview={(items) => preview && (
          <MaterialDarkroomModal
            project={project}
            item={preview}
            items={items}
            close={() => {
              composer.cancelReuse();
              view(undefined);
            }}
            error={composer.error}
            reuse={(item) => composer.repeat(item, true)}
          />
        )}
      >
        {(item, card) => {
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
                className="mat-preview focus-ring block w-full text-left"
                aria-pressed={picked}
                disabled={!!selected && !picked && selected.length >= 200}
                onClick={() =>
                  selected && owned
                    ? choose(picked ? selected.filter((i) => i.id !== owned.id) : [...selected, owned])
                    : view(item)
                }
              >
                {card}
              </button>
              {!selected && (
                <div className="mat-actions mat-reveal glass-media absolute right-2 bottom-2 flex rounded-full p-0.5">
                  {image && (
                    <Button
                      className="rounded-full"
                      size="icon"
                      variant="ghost"
                      title={t("mat_use")}
                      aria-label={t("mat_use")}
                      onClick={() => composer.add([item])}
                    >
                      <ImagePlus />
                    </Button>
                  )}
                  {owned && (
                    <Button
                      size="icon"
                      className="rounded-full"
                      variant="ghost"
                      aria-pressed={owned.favorite}
                      aria-label={t("mat_favorite")}
                      onClick={() => write(materialsApi.patch(project, owned.id, { favorite: !owned.favorite }))}
                    >
                      <Star className={owned.favorite ? "fill-amber-300 text-amber-300" : ""} />
                    </Button>
                  )}
                  <Popover
                    open={menu === item.relative_path}
                    onOpenChange={(yes) => open(yes ? item.relative_path : "")}
                  >
                    <PopoverTrigger
                      render={
                        <Button
                          variant="ghost"
                          size="icon"
                          className="rounded-full"
                          aria-label={t("mat_actions") + " · " + item.name}
                        />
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
                        button(t("mat_save"), () => write(materialsApi.saveFromTarget(project, item)))}
                      {project && !("id" in item) && item.relative_path && (
                        <SaveToGlobal project={project} resource={item.resource_type} id={item.resource_id}
                          version={item.version} variant="popover" close={() => open("")} />
                      )}
                      {owned && (
                        <>
                          {project && image && button(t("mat_apply"), () => ask({ kind: "apply", item: owned }))}
                          {project
                            ? button(t("mat_promote"), () => write(materialsApi.promote(project, owned.id), true))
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
      {action && <MaterialActions project={project} action={action} close={() => ask(undefined)} done={done} />}
    </section>
  );
}
