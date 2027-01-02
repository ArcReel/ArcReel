import { useLayoutEffect, useRef, type ReactNode } from "react";
import { cn } from "cn";

interface Segment<T> {
  value: T;
  label: string;
  disabled?: boolean;
  title?: string;
  badge?: ReactNode;
  meta?: ReactNode;
}

interface SegmentedControlProps<T> {
  options: readonly Segment<T>[];
  value: T;
  onChange: (value: T) => void;
  onPrefetch?: (value: T) => void;
  label: string;
  variant?: "pill" | "square";
  className?: string;
  navigation?: boolean;
}

export function useSegmentThumb<T extends HTMLElement>(value: string, count: number) {
  const group = useRef<T>(null);
  const thumb = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const root = group.current;
    const indicator = thumb.current;
    if (!root || !indicator) return;
    const items = root.querySelectorAll(":scope > button, :scope > a");
    const measure = () => {
      const active = root.querySelector(':scope > [data-selected], :scope > a[aria-current="page"]');
      if (!(active instanceof HTMLElement)) {
        indicator.style.width = "0";
        return;
      }
      const left = active.offsetLeft;
      const width = active.offsetWidth;
      const initial = !indicator.style.transform;
      if (initial) indicator.style.transition = "none";
      indicator.style.transform = `translateX(${left}px)`;
      indicator.style.width = `${width}px`;
      if (initial) {
        // 在恢复弹簧过渡前提交初始位置，避免首帧从最左侧滑入。
        indicator.getBoundingClientRect();
        indicator.style.removeProperty("transition");
      }
    };
    measure();
    const observer = new ResizeObserver(measure);
    // Earlier options may grow without the selected option changing width.
    items.forEach((item) => observer.observe(item));
    observer.observe(root);
    return () => observer.disconnect();
  }, [value, count]);

  return { group, thumb };
}

export function SegmentedControl<T extends string>({
  options, value, onChange, onPrefetch, label, variant = "pill", className, navigation = false,
}: SegmentedControlProps<T>) {
  const { group, thumb } = useSegmentThumb<HTMLDivElement>(value, options.length);
  const enabled = options.filter((option) => !option.disabled);
  const tabStop = enabled.find((option) => option.value === value) ?? enabled[0];
  return (
    <div ref={group} role="group" aria-label={label}
      className={cn("sg-seg relative inline-flex items-center gap-0.5 bg-accent p-[3px]",
        variant === "pill" ? "rounded-full" : "rounded-xl", className)}>
      <span ref={thumb} aria-hidden className="sg-seg-thumb" />
      {options.map((option) => {
        const selected = value === option.value;
        return (
          <button type="button" key={option.value}
            aria-label={option.label}
            disabled={option.disabled}
            title={option.title}
            aria-pressed={navigation ? undefined : selected}
            aria-current={navigation && selected ? "page" : undefined}
            data-stage={navigation ? option.value : undefined}
            data-selected={selected || undefined}
            tabIndex={option === tabStop ? 0 : -1}
            className={cn("sg-press relative inline-flex h-8 items-center justify-center gap-1.5 px-3 text-sm font-medium whitespace-nowrap transition-transform duration-150 focus-visible:ring-2 focus-visible:ring-ring",
              variant === "pill" ? "rounded-full" : "rounded-lg",
              option.disabled ? "cursor-not-allowed text-muted-foreground opacity-50" : !selected && "text-muted-foreground hover:text-foreground")}
            onClick={() => onChange(option.value)}
            onPointerEnter={onPrefetch ? () => onPrefetch(option.value) : undefined}
            onFocus={onPrefetch ? () => onPrefetch(option.value) : undefined}
            onKeyDown={(event) => {
              const index = enabled.indexOf(option);
              const next = { ArrowLeft: (index + enabled.length - 1) % enabled.length,
                ArrowRight: (index + 1) % enabled.length, Home: 0, End: enabled.length - 1 }[event.key];
              if (next === undefined) return;
              event.preventDefault();
              group.current?.querySelectorAll<HTMLButtonElement>("button:enabled")[next]?.focus();
              onChange(enabled[next].value);
            }}>
            {option.badge}
            <span className="sg-seg-label leading-none">{option.label}</span>
            {option.meta != null && <span className="sg-seg-meta text-xs leading-none text-muted-foreground tabular-nums">{option.meta}</span>}
          </button>
        );
      })}
    </div>
  );
}
