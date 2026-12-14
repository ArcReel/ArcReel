import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { API } from "@/api";
import { useAppStore } from "@/stores/app-store";
import type {
  AnyEndpointDefinition,
  ComfyuiEndpointDefinition,
  ComfyuiMediaType,
  CustomEndpointInfo,
  EndpointValidateResponse,
} from "@/types";
import { errMsg } from "@/utils/async";
import { isComfyuiDefinition, reimportedDefinition, type ComfyuiImportDraft } from "./comfyui-import";
import { EndpointImportDialog } from "./EndpointImportDialog";

export interface Reimport {
  record: CustomEndpointInfo | null;
  definition: ComfyuiEndpointDefinition;
}

interface Props {
  reimport?: Reimport;
  onSaved?: (record: CustomEndpointInfo) => void;
  onReview: (draft: Omit<ComfyuiImportDraft, "token">) => void;
  onCancel: () => void;
}

// 每次打开都创建独立的导入会话。只有当前文件和媒体类型的识别结果能进入校对。
export function EndpointImport({ reimport, onSaved, onReview, onCancel }: Props) {
  const { t } = useTranslation("dashboard");
  const pushToast = useAppStore((s) => s.pushToast);
  const [mediaType, setMediaType] = useState<ComfyuiMediaType>(reimport?.definition.media_type ?? "video");
  const [fileName, setFileName] = useState("");
  const [validation, setValidation] = useState<EndpointValidateResponse | null>(null);
  const [busy, setBusy] = useState<"validate" | "infer" | "save" | null>(null);
  const [source, setSource] = useState<unknown>(null);
  const run = useRef(0);
  useEffect(() => () => { run.current++; }, []);

  const validate = async (source: unknown, media: ComfyuiMediaType) => {
    const id = ++run.current;
    setBusy("validate");
    setValidation(null);
    setSource(source);
    setMediaType(media);
    try {
      const result = await API.validateCustomEndpoint(source, { mediaType: media, excludeId: reimport?.record?.id });
      if (id === run.current) setValidation(result);
    } catch (error) {
      if (id === run.current) pushToast(errMsg(error, t("ce_import_read_failed")), "error");
    } finally {
      if (id === run.current) setBusy(null);
    }
  };

  const read = (text: string, name: string) => {
    setFileName(name);
    try {
      void validate(JSON.parse(text), mediaType);
    } catch {
      setValidation(null);
      pushToast(t("ce_import_read_failed"), "error");
    }
  };

  const definition = validation?.wrapped_definition ?? (
    validation && validation.errors.length === 0 && typeof source === "object" && source && "kind" in source ? source as AnyEndpointDefinition : null
  );

  const submit = async (overwrite?: number) => {
    if (!definition || !validation || busy) return;
    const id = ++run.current;
    try {
      if (isComfyuiDefinition(definition)) {
        setBusy("infer");
        const base = reimport
          ? reimportedDefinition(reimport.definition, definition, validation.import_shape === "endpoint_definition")
          : definition;
        const inference = await API.inferComfyuiBindings(base, { mediaType: base.media_type });
        if (id === run.current) onReview({ record: reimport?.record ?? null, definition: base, fileName, inference });
      } else if (onSaved && !reimport) {
        setBusy("save");
        const saved = overwrite === undefined
          ? await API.createCustomEndpoint(definition)
          : await API.updateCustomEndpoint(overwrite, definition);
        if (id === run.current) onSaved(saved);
      }
    } catch (error) {
      if (id === run.current) pushToast(errMsg(error, t("ce_import_failed")), "error");
    } finally {
      if (id === run.current) setBusy(null);
    }
  };

  return (
    <EndpointImportDialog
      open
      workflowOnly={!onSaved || !!reimport}
      fileName={fileName}
      definition={definition}
      validation={validation}
      busy={busy !== null}
      saving={busy === "save"}
      pending={busy === "validate"}
      mediaType={mediaType}
      onSourceChange={() => {
        run.current++;
        setBusy(null);
        setValidation(null);
        setSource(null);
        setFileName("");
      }}
      onSource={read}
      onMediaTypeChange={(media) => void validate(source, media)}
      onCreateCopy={() => void submit()}
      onOverwrite={(id) => void submit(id)}
      onBindNodes={() => void submit()}
      onCancel={onCancel}
    />
  );
}
