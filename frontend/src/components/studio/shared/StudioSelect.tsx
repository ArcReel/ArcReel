import type { ReactNode } from "react";
import { cn } from "cn";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

type Option = { value: string; label: string; triggerLabel?: string; disabled?: boolean };

export function StudioSelect({
  label,
  value,
  options,
  onChange,
  icon,
  className,
  disabled,
}: {
  label: string;
  value: string;
  options: Option[];
  onChange: (value: string) => void;
  icon?: ReactNode;
  className?: string;
  disabled?: boolean;
}) {
  const selected = options.find((option) => option.value === value);
  const title = selected?.label ?? value;
  return (
    <Select
      items={options}
      value={value}
      disabled={disabled}
      onValueChange={(next) => {
        if (next != null) onChange(next);
      }}
    >
      <SelectTrigger
        aria-label={label}
        title={title}
        className={cn(
          "sg-press min-w-0 max-w-full gap-1 rounded-full border-transparent bg-muted/70 text-xs hover:bg-accent dark:bg-muted/70 dark:hover:bg-accent",
          className,
        )}
      >
        {icon}
        <SelectValue>{selected?.triggerLabel ?? (title || label)}</SelectValue>
      </SelectTrigger>
      <SelectContent
        alignItemWithTrigger={false}
        className="w-max max-w-[min(24rem,90vw)] min-w-(--anchor-width) rounded-xl p-1"
      >
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value} disabled={option.disabled}>
            <span className="truncate" title={option.label}>
              {option.label}
            </span>
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
