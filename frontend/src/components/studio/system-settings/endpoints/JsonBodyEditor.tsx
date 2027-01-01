import { useState } from "react";
import { useTranslation } from "react-i18next";
import { tryParseJson } from "@/utils/json";
import { useVariableInsertion } from "./endpoint-form-primitives";
import { Textarea } from "@/components/ui/textarea";

function formatJson(value: unknown): string {
  return JSON.stringify(value === undefined ? {} : value, null, 2);
}

export function JsonBodyEditor({
  value,
  invalidText,
  onChange,
  readOnly,
  rows,
  ariaLabel,
}: {
  value: unknown;
  invalidText: string | null;
  onChange: (next: unknown, invalidText: string | null) => void;
  readOnly?: boolean;
  rows?: number;
  ariaLabel: string;
}) {
  const { t } = useTranslation("dashboard");
  const [edit, setEdit] = useState<{ value: unknown; text: string } | null>(null);
  // 保存回执可能只换了对象引用，保留提交后继续输入的原文。显式放弃由 formEpoch 重置。
  if (edit && !Object.is(edit.value, value) && formatJson(edit.value) !== formatJson(value)) setEdit(null);
  const invalid = invalidText !== null;
  const changeText = (text: string) => {
    const parsed = tryParseJson(text);
    if (!parsed.ok) {
      onChange(value, text);
      return;
    }
    setEdit({ value: parsed.value, text });
    onChange(parsed.value, null);
  };
  const onFocus = useVariableInsertion(readOnly ? undefined : changeText);

  return (
    <div>
      <Textarea
        mono
        value={invalidText ?? edit?.text ?? formatJson(value)}
        readOnly={readOnly}
        aria-label={ariaLabel}
        aria-invalid={invalid || undefined}
        spellCheck={false}
        rows={rows ?? 8}
        onFocus={onFocus}
        onChange={(e) => changeText(e.target.value)}
      />
      {invalid && (
        <span role="alert" className="mt-1.5 block text-xs text-warn">
          {t("ce_json_parse_error")}
        </span>
      )}
    </div>
  );
}
