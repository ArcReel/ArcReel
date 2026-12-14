import { useLayoutEffect, useRef, type ReactNode } from "react";
import { cn } from "cn";

interface Segment<T> {
  value: T;
  label: string;
  badge?: ReactNode;
  meta?: ReactNode;
}

interface SegmentedControlProps<T> {
  options: readonly Segment<T>[];
  value: T;
  onChange: (value: T) => void;
  label: string;
  variant?: "pill" | "square";
  className?: string;
  navigation?: boolean;
}

export function SegmentedControl<T extends string>({
  options, value, onChange, label, variant = "pill", className, navigation = false,
}: SegmentedControlProps<T>) {
  const group = useRef<HTMLDivElement>(null);
  const thumb = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const root = group.current;
    const indicator = thumb.current;
    if (!root || !indicator) return;
    const buttons = root.querySelectorAll("button");
    const measure = () => {
      const active = root.querySelector("button[data-selected]");
      if (!(active instanceof HTMLElement)) return;
      const left = active.offsetLeft;
      const width = active.offsetWidth;
      indicator.style.transform = `translateX(${left}px)`;
      indicator.style.width = `${width}px`;
    };
    measure();
    const observer = new ResizeObserver(measure);
    // Earlier options may grow without the selected option changing width.
    buttons.forEach((button) => observer.observe(button));
    observer.observe(root);
    return () => observer.disconnect();
  }, [value, options.length]);

  return (
    <div ref={group} role="group" aria-label={label}
      className={cn("sg-seg relative inline-flex items-center gap-0.5 bg-accent p-[3px]",
        variant === "pill" ? "rounded-full" : "rounded-xl", className)}>
      <span aria-hidden ref={thumb} className="sg-seg-thumb" />
      {options.map((option, index) => {
        const selected = value === option.value;
        return (
          <button type="button" key={option.value}
            aria-label={option.label}
            aria-pressed={navigation ? undefined : selected}
            aria-current={navigation && selected ? "page" : undefined}
            data-stage={navigation ? option.value : undefined}
            data-selected={selected || undefined}
            tabIndex={selected ? 0 : -1}
            className={cn("sg-press relative inline-flex h-8 items-center justify-center gap-1.5 px-3 text-sm font-medium whitespace-nowrap transition-transform duration-150 focus-visible:ring-2 focus-visible:ring-ring",
              variant === "pill" ? "rounded-full" : "rounded-lg",
              !selected && "text-muted-foreground hover:text-foreground")}
            onClick={() => onChange(option.value)}
            onKeyDown={(event) => {
              const next = { ArrowLeft: (index + options.length - 1) % options.length,
                ArrowRight: (index + 1) % options.length, Home: 0, End: options.length - 1 }[event.key];
              if (next === undefined) return;
              event.preventDefault();
              group.current?.querySelectorAll("button")[next]?.focus();
              onChange(options[next].value);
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
