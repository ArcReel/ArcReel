import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Textarea } from "@/components/ui/textarea";

function formatJson(value: unknown): string {
  return JSON.stringify(value ?? {}, null, 2);
}

export function JsonBodyEditor({
  value,
  onChange,
  readOnly,
  rows,
  ariaLabel,
}: {
  value: unknown;
  onChange: (next: unknown) => void;
  readOnly?: boolean;
  rows?: number;
  ariaLabel: string;
}) {
  const { t } = useTranslation("dashboard");
  const [edit, setEdit] = useState<{ value: unknown; text: string; invalid: boolean } | null>(null);
  // 保存回执可能只换了对象引用，保留提交后继续输入的原文。显式放弃由 formEpoch 重置。
  if (edit && !Object.is(edit.value, value) && formatJson(edit.value) !== formatJson(value)) setEdit(null);
  const invalid = edit?.invalid;

  return (
    <div>
      <Textarea
        mono
        value={edit?.text ?? formatJson(value)}
        readOnly={readOnly}
        aria-label={ariaLabel}
        aria-invalid={invalid || undefined}
        spellCheck={false}
        rows={rows ?? 8}
        onChange={(e) => {
          const text = e.target.value;
          let parsed: unknown;
          try {
            parsed = JSON.parse(text);
          } catch {
            setEdit({ value, text, invalid: true });
            return;
          }
          setEdit({ value: parsed, text, invalid: false });
          onChange(parsed);
        }}
      />
      {invalid && (
        <span role="alert" className="mt-1.5 block text-xs text-warn">
          {t("ce_json_parse_error")}
        </span>
      )}
    </div>
  );
}
