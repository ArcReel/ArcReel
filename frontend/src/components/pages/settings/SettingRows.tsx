import { useId, type ReactNode } from "react";
import { cn } from "cn";

/** 设置页标题：页面名与一行范围说明。 */
export function SettingsPageHeader({ title, description }: { title: string; description?: string }) {
  return (
    <header className="flex flex-col gap-1">
      <h2 className="text-lg font-medium">{title}</h2>
      {description && <p className="max-w-[40em] text-sm text-muted-foreground">{description}</p>}
    </header>
  );
}

/** 一组相关设置：带标题的卡片，组内各行用分隔线隔开。 */
export function SettingCard({
  title,
  description,
  id,
  className,
  children,
}: {
  title?: string;
  description?: ReactNode;
  id?: string;
  className?: string;
  children: ReactNode;
}) {
  const headingId = useId();
  return (
    <section
      id={id}
      aria-labelledby={title ? headingId : undefined}
      className={cn("flex scroll-mt-6 flex-col gap-3", className)}
    >
      {title && (
        <div className="flex flex-col gap-0.5">
          <h3 id={headingId} className="text-sm font-medium">
            {title}
          </h3>
          {description && <p className="text-sm text-muted-foreground">{description}</p>}
        </div>
      )}
      <div className="flex flex-col divide-y divide-border rounded-lg border border-border bg-card">{children}</div>
    </section>
  );
}

export function SettingRow({
  label,
  description,
  children,
}: {
  label: ReactNode;
  description?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 px-4 py-3">
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        {label}
        {description && <div className="text-sm text-muted-foreground">{description}</div>}
      </div>
      {children && <div className="shrink-0">{children}</div>}
    </div>
  );
}
