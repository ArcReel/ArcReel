import { useLayoutEffect, useRef, useState } from "react";
import { Pencil } from "lucide-react";

export function EditableTitle({ value, heading, label, maxLength, onSave }: {
  value: string;
  heading: string;
  label: string;
  maxLength?: number;
  onSave: (title: string) => Promise<boolean>;
}) {
  const [draft, setDraft] = useState<{ base: string; text: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const restoreFocusOnCommit = useRef(false);
  const focusInput = useRef(false);

  // Enter 后等待输入框卸载、保存完成再归还焦点，避免异步保存跨帧时按钮仍然禁用。
  useLayoutEffect(() => {
    if (draft !== null || saving || !restoreFocusOnCommit.current) return;
    restoreFocusOnCommit.current = false;
    if (document.activeElement === document.body || document.activeElement === null) trigger.current?.focus();
  }, [draft, saving]);

  async function save() {
    if (draft === null || saving) return;
    const { base, text } = draft;
    const title = text.trim();
    setDraft(null);
    if (title === base || title === value) return;
    setSaving(true);
    try {
      if (!await onSave(title)) {
        const shouldFocus = restoreFocusOnCommit.current || document.activeElement === document.body || document.activeElement === null;
        restoreFocusOnCommit.current = false;
        focusInput.current = shouldFocus;
        setDraft({ base, text: title });
      }
    } finally {
      setSaving(false);
    }
  }

  return draft === null ? (
    <button type="button" ref={trigger} aria-label={label} title={heading} disabled={saving}
      className="group flex max-w-full items-center gap-1 rounded-md text-left hover:text-primary focus-visible:ring-2 focus-visible:ring-ring"
      onClick={() => { focusInput.current = true; setDraft({ base: value, text: value }); }}>
      <span className="truncate">{heading}</span>
      <Pencil aria-hidden className="size-3.5 shrink-0 text-muted-foreground [@media(hover:hover)_and_(pointer:fine)]:opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100" />
    </button>
  ) : (
    <input aria-label={label} maxLength={maxLength} value={draft.text} className="w-full rounded-lg bg-card px-2 py-1 outline-none ring-2 ring-inset ring-primary"
      ref={(input) => {
        if (input && focusInput.current) {
          focusInput.current = false;
          input.focus();
          input.select();
        }
      }}
      onChange={(event) => setDraft((current) => current ? { ...current, text: event.target.value } : null)}
      onBlur={() => void save()}
      onKeyDown={(event) => {
        if (event.nativeEvent.isComposing) return;
        if (event.key === "Enter") {
          restoreFocusOnCommit.current = true;
          event.currentTarget.blur();
        }
        if (event.key === "Escape") {
          event.stopPropagation();
          event.preventDefault();
          restoreFocusOnCommit.current = true;
          setDraft(null);
        }
      }} />
  );
}
