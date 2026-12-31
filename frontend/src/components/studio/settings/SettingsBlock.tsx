import type { ReactNode } from "react";

export function TabHeader({ title, description }: { title: string; description?: ReactNode }) {
  return (
    <header className="flex flex-col gap-1 px-2 pt-2">
      <h2 className="text-lg font-medium">{title}</h2>
      {description && <p className="max-w-[40em] text-sm text-muted-foreground">{description}</p>}
    </header>
  );
}

export function SettingsBlock({
  title,
  titleId,
  description,
  aside,
  children,
}: {
  title: string;
  titleId?: string;
  description?: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="surface-island flex flex-col gap-4 p-5 max-md:p-3 max-md:wrap-anywhere">
      <div className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 id={titleId} className="text-sm font-medium text-foreground">
            {title}
          </h3>
          {aside}
        </div>
        {description && <p className="max-w-[40em] text-sm text-muted-foreground">{description}</p>}
      </div>
      {children}
    </section>
  );
}
