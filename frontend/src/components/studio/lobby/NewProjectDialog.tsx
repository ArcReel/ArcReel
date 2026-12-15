import { useLayoutEffect, useId, useRef, useState, type DragEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "wouter";
import { Archive, BookOpen, FileText, Lightbulb, Loader2, SquareDashed, X } from "lucide-react";
import { cn } from "cn";
import { API, ApiRequestError } from "@/api";
import { settingsSectionPath } from "@/app-routes";
import { invalidateProjectList } from "./model/list-refresh";
import { CreationBasics, type CreationBasicsValue } from "./CreationBasics";
import { useConfirmLeave, useLeaveGuard } from "@/components/shared/edit-unit/LeaveGuard";
import { Button, buttonVariants } from "@/components/ui/button";
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import { DEFAULT_TEMPLATE_ID } from "@/data/style-templates";
import { composerDraftKey, useAssistantStore } from "@/stores/assistant-store";
import { useAuthStore } from "@/stores/auth-store";
import { useAppStore } from "@/stores/app-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import type { ProjectData } from "@/types";
import type { SourceKind } from "@/types/projects/episodes-view";
import { errMsg } from "@/utils/async";
import { formatNameList } from "@/utils/list-format";
import { SOURCE_FILE_ACCEPT, SOURCE_FILE_EXTENSIONS, SOURCE_FILE_FORMATS_LABEL } from "@/utils/projects/source-files";
import { NEW_SESSION } from "../agent/useStudioSessionRoute";
import { buildStudioPath, studioProjectPath, type StudioLocation } from "../studio-location";

export type ProjectStart = "novel" | "screenplay" | "idea" | "blank" | "backup";

const STARTS: readonly { start: ProjectStart; Icon: typeof BookOpen }[] = [
  { start: "novel", Icon: BookOpen },
  { start: "screenplay", Icon: FileText },
  { start: "idea", Icon: Lightbulb },
  { start: "blank", Icon: SquareDashed },
  { start: "backup", Icon: Archive },
];

interface SourceDraft {
  text: string;
  file: File | null;
}

const EMPTY_SOURCE: SourceDraft = { text: "", file: null };

/** 项目建好后后续步骤（导入原文、建第 1 集）失败：保留输入，重试时沿用已建项目，不再建第二个。 */
interface Created {
  name: string;
  project: ProjectData;
}

function hasSourceExtension(file: File) {
  const name = file.name.toLowerCase();
  return SOURCE_FILE_EXTENSIONS.some((ext) => name.endsWith(ext));
}

function episodeLocation(project: string, episode: number, session: string | null = null): StudioLocation {
  return {
    project,
    view: "workbench",
    episode,
    stage: "script",
    selection: null,
    session,
    approvalId: null,
    settingsTab: null,
  };
}

export function NewProjectDialog({
  onClose,
  onImportBackup,
  importing,
}: {
  onClose: () => void;
  /** 打开备份选择；选好文件后由调用方关闭本弹窗并接管导入流程。 */
  onImportBackup: () => void;
  importing: boolean;
}) {
  const { t, i18n } = useTranslation(["dashboard", "common"]);
  const [, navigate] = useLocation();
  // 切到懒加载页面时，Suspense 会先隐藏弹窗，等新页面就绪才卸载。
  const visible = useRef(false);
  useLayoutEffect(() => {
    visible.current = true;
    return () => { visible.current = false; };
  }, []);
  const titleRef = useRef<HTMLInputElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const hintId = useId();
  const sourceId = useId();
  const ideaId = useId();
  const sessionVersion = useAuthStore((s) => s.sessionVersion);
  const agentReady = useConfigStatusStore((s) => s.isEmbeddedAgentConfigured);
  const agentKnown = useConfigStatusStore((s) => s.initialized);

  const [start, setStart] = useState<ProjectStart>("novel");
  const [basics, setBasics] = useState<CreationBasicsValue>({
    title: "",
    contentMode: null,
    aspectRatio: "9:16",
    generationRoute: null,
  });
  const [sources, setSources] = useState<Record<SourceKind, SourceDraft>>({
    novel: EMPTY_SOURCE, screenplay: EMPTY_SOURCE,
  });
  const sourceKind = start === "novel" || start === "screenplay" ? start : null;
  const { text: sourceText, file: sourceFile } = sourceKind ? sources[sourceKind] : EMPTY_SOURCE;
  function updateSource(change: Partial<SourceDraft>) {
    if (sourceKind) setSources(prev => ({ ...prev, [sourceKind]: { ...prev[sourceKind], ...change } }));
  }
  const [idea, setIdea] = useState("");
  const [created, setCreated] = useState<Created | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [sourceExists, setSourceExists] = useState(false);

  const confirmLeave = useConfirmLeave();
  const [open, setOpen] = useState(true);
  const requestClose = () => confirmLeave(() => setOpen(false));
  useLeaveGuard({
    dirty: open && Boolean(basics.title.trim() || basics.brief?.trim() || idea.trim() ||
      Object.values(sources).some(source => source.text.trim() || source.file)),
    // 主动提交后仍可切页，在途请求由原有的完成通知接管。
    allowNavigation: () => busy,
    // 创建可能触发计费的原文导入，不能当成离开时的保存操作。
    save: null,
  });

  const isAd = basics.contentMode === "ad";
  const adBlocked = isAd && !!sourceKind;
  const ideaBlocked = start === "idea" && agentKnown && !agentReady;

  const missing: string[] = [];
  if (start !== "backup") {
    if (!basics.title.trim()) missing.push(t("project_title"));
    if (!basics.contentMode) missing.push(t("content_mode"));
    if (!basics.generationRoute) missing.push(t("generation_route"));
    if (sourceKind && !sourceFile && !sourceText.trim()) missing.push(t("studio_new_source_label"));
    if (start === "idea" && !idea.trim()) missing.push(t("studio_new_idea_label"));
  }
  const blocked = missing.length > 0 || adBlocked || ideaBlocked || (start === "idea" && !agentKnown);
  const hint = missing.length > 0 ? t("wizard_missing", { items: formatNameList(missing, i18n.language) }) : null;

  function pickFile(file: File | undefined) {
    if (!file) return;
    if (!hasSourceExtension(file)) {
      setFailure(t("studio_new_source_unsupported", { formats: SOURCE_FILE_FORMATS_LABEL }));
      return;
    }
    setFailure(null);
    updateSource({ file });
  }

  function onDrop(event: DragEvent) {
    event.preventDefault();
    if (!busy) pickFile(event.dataTransfer.files[0]);
  }

  async function ensureProject(): Promise<Created> {
    if (created) {
      if (!sourceKind) return created;
      // 上次上传可能已落盘，重试前先核对原文清单。
      const { project } = await API.getWorkspace(created.name, { includeEpisodes: false });
      return { name: created.name, project };
    }
    const { contentMode, generationRoute } = basics;
    if (!contentMode || !generationRoute) throw new Error(t("wizard_missing", { items: t("content_mode") }));
    const resp = await API.createProject({
      title: basics.title.trim(),
      ...(start === "idea" && { from_idea: true }),
      content_mode: contentMode,
      aspect_ratio: basics.aspectRatio,
      generation_mode: generationRoute,
      style_template_id: DEFAULT_TEMPLATE_ID,
      ...(contentMode === "ad" && start === "blank" && basics.brief?.trim() ? { brief: basics.brief } : {}),
    });
    const next = { name: resp.name, project: resp.project };
    setCreated(next);
    return next;
  }

  /** 灵感起点只把请求预填进该项目的新会话输入框，由创作者自己发送；Agent 确认大纲后才把正文写进本集原文。 */
  function prefillIdea(project: string, episode: number) {
    const assistant = useAssistantStore.getState();
    const draftKey = composerDraftKey(project, null);
    const current = assistant.composerDrafts[draftKey]?.text.trimEnd();
    const request = t(isAd ? "studio_ad_idea_request" : "studio_idea_request", { idea: idea.trim(), episode });
    if (!current) {
      assistant.setComposerReference(draftKey, { kind: "episode", episode_id: episode });
    }
    assistant.setComposerDraft(draftKey, current ? `${current}\n${request}` : request);
  }

  async function finish({ name, project }: Created) {
    if (sourceKind) {
      if (project.whole_source_files?.length) return { target: studioProjectPath(name), existingSource: true };
      const file = sourceFile ?? new File([sourceText], "source.txt", { type: "text/plain" });
      const result = await API.uploadFile(name, "source", file, null, { onConflict: "fail", sourceKind });
      if (result.overview_error && sessionVersion === useAuthStore.getState().sessionVersion) {
        useAppStore.getState().pushToast(t("studio_new_story_skipped", { message: result.overview_error }), "warning");
      }
      // 整本原文落在项目根的原文视图，从这里续切分集。
      return { target: studioProjectPath(name) };
    }
    // 广告项目自带一集。其余起点由服务端在项目锁内复用或新建首集。
    const episode = project.episodes[0]?.episode ?? (await API.createEpisode(name, { if_empty: true })).episode;
    if (start === "idea" && sessionVersion === useAuthStore.getState().sessionVersion) prefillIdea(name, episode);
    return { target: buildStudioPath(episodeLocation(name, episode, start === "idea" ? NEW_SESSION : null)) };
  }

  function openProjectAction(target: string) {
    return { label: t("studio_new_open_created"), onClick: () => navigate(target) };
  }

  async function submit() {
    if (blocked || busy || start === "backup") return;
    setBusy(true);
    setFailure(null);
    let project: Created | null = null;
    try {
      project = await ensureProject();
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      const { target, existingSource } = await finish(project);
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      if (!visible.current) {
        // 工作台还在加载时后退会恢复原大厅，不能留下仍在提交的弹窗。
        onClose();
        const message = existingSource ? t("studio_new_existing_source") : t("studio_new_created", { title: basics.title });
        useAppStore.getState().pushNotification(message, existingSource ? "warning" : "success", {
          scope: "global", action: openProjectAction(target),
        });
        return;
      }
      if (existingSource) {
        setSourceExists(true);
        setFailure(t("studio_new_existing_source"));
        setBusy(false);
        return;
      }
      onClose();
      navigate(target);
    } catch (error) {
      if (sessionVersion !== useAuthStore.getState().sessionVersion) return;
      // 重试时读不到原文清单，不能据此判定上次上传失败。
      const knownProject = project ?? created;
      const checkingSource = created !== null && project === null;
      const rejected = !checkingSource && error instanceof ApiRequestError
        && error.status !== undefined && error.status >= 400 && error.status < 500;
      let detail: string;
      if (rejected) {
        const message = errMsg(error);
        detail = knownProject
          ? t(sourceKind ? "studio_new_source_failed" : "studio_new_episode_failed", { message })
          : t("create_project_failed", { message });
      } else {
        detail = knownProject
          ? t(sourceKind ? "studio_new_source_unknown" : "studio_new_episode_unknown", { title: basics.title })
          : t("studio_new_project_unknown");
      }
      setFailure(detail);
      if (!visible.current) {
        useAppStore.getState().pushNotification(detail, rejected ? "error" : "warning", {
          scope: "global", action: knownProject ? openProjectAction(studioProjectPath(knownProject.name)) : undefined,
        });
      }
      setBusy(false);
    } finally {
      // 首集或原文请求结束后再读列表。即使建项回执丢失，也能在大厅核对。
      if (sessionVersion === useAuthStore.getState().sessionVersion) void invalidateProjectList();
    }
  }

  const locked = busy || created !== null;
  const sourceField = sourceKind ? (
    adBlocked ? (
      <p role="status" className="rounded-lg bg-muted p-3 text-sm">{t("studio_new_ad_single")}</p>
    ) : (
      <div className="flex flex-col gap-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label htmlFor={sourceId} className="text-sm font-medium">{t("studio_new_source_label")}</label>
          <input
            ref={fileRef}
            type="file"
            hidden
            accept={SOURCE_FILE_ACCEPT}
            onChange={(event) => {
              pickFile(event.target.files?.[0]);
              event.target.value = "";
            }}
          />
          <Button variant="outline" size="sm" disabled={busy} onClick={() => fileRef.current?.click()}>
            {t("studio_new_source_pick")}
          </Button>
        </div>
        {sourceFile ? (
          <div
            onDragOver={(event) => event.preventDefault()}
            onDrop={onDrop}
            className="flex min-w-0 items-center gap-2 rounded-lg border border-border px-3 py-2 text-sm"
          >
            <FileText aria-hidden className="size-4 shrink-0 text-muted-foreground" />
            <span className="min-w-0 flex-1 truncate" title={sourceFile.name}>{sourceFile.name}</span>
            <Button
              variant="ghost"
              size="icon-xs"
              disabled={busy}
              aria-label={t("studio_new_source_clear", { name: sourceFile.name })}
              onClick={() => updateSource({ file: null })}
            >
              <X aria-hidden />
            </Button>
          </div>
        ) : (
          <Textarea
            id={sourceId}
            value={sourceText}
            disabled={busy}
            onChange={(event) => updateSource({ text: event.target.value })}
            onDragOver={(event) => event.preventDefault()}
            onDrop={onDrop}
            placeholder={`${t("source_drop")} · ${SOURCE_FILE_FORMATS_LABEL}`}
            className="min-h-28"
          />
        )}
        <p className="text-sm text-muted-foreground">
          {t(start === "novel" ? "source_kind_novel_desc" : "source_kind_screenplay_desc")} {t("source_story")}
        </p>
      </div>
    )
  ) : null;

  const ideaField =
    start === "idea" ? (
      <div className="flex flex-col gap-1.5">
        <label htmlFor={ideaId} className="text-sm font-medium">{t("studio_new_idea_label")}</label>
        <Textarea
          id={ideaId}
          value={idea}
          disabled={busy}
          onChange={(event) => setIdea(event.target.value)}
          placeholder={t(isAd ? "studio_new_ad_placeholder" : "studio_new_idea_placeholder")}
          className="min-h-16"
        />
        {ideaBlocked ? (
          <p role="status" className="flex flex-wrap items-center gap-2 rounded-lg bg-muted p-3 text-sm">
            {t("studio_new_idea_no_agent")}
            <Link href={settingsSectionPath("arcreel-agent")} className={buttonVariants({ variant: "outline", size: "sm" })}>
              {t("studio_new_idea_configure")}
            </Link>
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">{t(isAd ? "studio_new_ad_idea_hint" : "studio_new_idea_hint")}</p>
        )}
      </div>
    ) : null;

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && !busy) requestClose();
      }}
      onOpenChangeComplete={(next) => {
        if (!next) onClose();
      }}
    >
      <DialogContent size="xl" initialFocus={titleRef} className="h-[min(86dvh,62rem)]">
        <DialogHeader>
          <DialogTitle>{t("new_project")}</DialogTitle>
          <DialogDescription>{t("studio_new_desc")}</DialogDescription>
        </DialogHeader>
        <DialogBody>
          <div className="@container h-full">
            <div className="grid gap-5 @2xl:h-full @2xl:grid-cols-[13rem_minmax(0,1fr)] @2xl:grid-rows-1">
              <div role="radiogroup" aria-label={t("studio_new_starts")} className="surface-island flex h-fit flex-col gap-1 p-2 @2xl:max-h-full @2xl:overflow-y-auto">
                <span className="px-3 py-2 text-xs font-medium text-muted-foreground" aria-hidden>{t("studio_new_starts")}</span>
                {STARTS.map(({ start: value, Icon }) => {
                  const selected = value === start;
                  return (
                    <label
                      key={value}
                      className={cn(
                        "flex cursor-pointer items-start gap-2.5 rounded-lg border px-3 py-2 transition-colors has-focus-visible:ring-3 has-focus-visible:ring-ring/50",
                        selected ? "border-primary/60 bg-primary/10" : "border-transparent hover:bg-accent",
                        locked && !selected && "cursor-not-allowed opacity-60",
                      )}
                    >
                      <input
                        type="radio"
                        name={`${hintId}-start`}
                        value={value}
                        checked={selected}
                        disabled={locked && !selected}
                        onChange={() => {
                          setStart(value);
                          setFailure(null);
                        }}
                        className="sr-only"
                      />
                      <Icon aria-hidden className={cn("mt-0.5 size-4 shrink-0", selected ? "text-primary" : "text-muted-foreground")} />
                      <span className="flex min-w-0 flex-col">
                        <span className="text-sm font-medium">{t(`studio_new_start_${value}`)}</span>
                        <span className="text-xs text-muted-foreground">{t(`studio_new_start_${value}_desc`)}</span>
                      </span>
                    </label>
                  );
                })}
              </div>

              {start === "backup" ? (
                <div className="flex flex-col items-start gap-3 @2xl:overflow-y-auto">
                  <p className="text-sm">{t("studio_new_backup_hint")}</p>
                  <Button disabled={importing} onClick={() => confirmLeave(onImportBackup)}>
                    {importing ? <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" /> : <Archive aria-hidden data-icon="inline-start" />}
                    {t("studio_new_backup_pick")}
                  </Button>
                </div>
              ) : (
                <div className="flex min-w-0 flex-col gap-5 @2xl:overflow-y-auto @2xl:px-1 @2xl:[scrollbar-gutter:stable]">
                  {(failure || (created && !busy)) && (
                    <div role="alert" className="flex flex-col gap-2 rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm wrap-anywhere">
                      <p>{failure ?? t("studio_new_created", { title: basics.title })}</p>
                      {created && (
                        <div className="flex flex-wrap gap-2">
                          {!sourceExists && (
                            <Button size="sm" disabled={busy || blocked} onClick={() => void submit()}>
                              {t("common:retry")}
                            </Button>
                          )}
                          <Button
                            size="sm"
                            variant="outline"
                            disabled={busy}
                            onClick={() => navigate(studioProjectPath(created.name))}
                          >
                            {t("studio_new_open_created")}
                          </Button>
                        </div>
                      )}
                    </div>
                  )}
                  <fieldset disabled={locked} className="min-w-0">
                    <CreationBasics
                      value={basics}
                      onChange={setBasics}
                      titleRef={titleRef}
                      showBrief={start === "blank"}
                      routeNote={<p className="rounded-lg bg-muted px-3 py-2 text-xs text-subtle-foreground">{t("studio_new_route_locked")}</p>}
                    />
                  </fieldset>
                  {!sourceExists && sourceField}
                  {ideaField}
                  {start === "blank" && <p className="text-sm text-muted-foreground">{t(isAd ? "studio_new_blank_ad_hint" : "studio_new_blank_hint")}</p>}
                  <p className="text-sm text-muted-foreground">{t("studio_new_settings_later")}</p>
                </div>
              )}
            </div>
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" onClick={requestClose} disabled={busy}>
            {t("common:cancel")}
          </Button>
          <p id={hintId} className="min-w-0 flex-1 text-right text-xs text-muted-foreground">
            {start === "backup" ? null : hint}
          </p>
          {start !== "backup" && !created && (
            <Button onClick={() => void submit()} disabled={blocked || busy} aria-describedby={hint ? hintId : undefined}>
              {busy && <Loader2 data-icon="inline-start" className="animate-spin" aria-hidden />}
              {t(`studio_new_create_${start}`)}
              {/* 首次导入原文会调用文本模型生成故事设定，价格随模型而定。 */}
              {sourceKind ? ` · ${t("agent_approval_estimate_unknown")}` : null}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
