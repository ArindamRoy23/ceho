import type { ComponentProps, ReactNode } from "react";
import { NavLink } from "react-router";
import { cn } from "@/lib/cn.ts";

export function PageHeader({
  title,
  description,
  actions,
  children,
}: {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="grid gap-3 pb-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="grid gap-1">
          <h1 className="text-[2.0731rem] leading-tight">{title}</h1>
          {description ? <p className="max-w-2xl text-muted">{description}</p> : null}
        </div>
        {actions ? <div className="flex items-center gap-2">{actions}</div> : null}
      </div>
      {children}
    </header>
  );
}

export function Panel({
  title,
  description,
  actions,
  className,
  children,
}: {
  title?: string;
  description?: ReactNode;
  actions?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section className={cn("border border-quiet bg-surface", className)}>
      {title ? (
        <div className="flex items-start justify-between gap-4 border-b border-quiet px-5 py-4">
          <div className="grid gap-0.5">
            <h2 className="text-[1.16625rem]">{title}</h2>
            {description ? <p className="text-sm text-muted">{description}</p> : null}
          </div>
          {actions}
        </div>
      ) : null}
      <div className="px-5 py-4">{children}</div>
    </section>
  );
}

/** A list read top to bottom, with rules between rows. */
export function RuledList({ className, ...props }: ComponentProps<"ul">) {
  return <ul className={cn("divide-y divide-quiet border-y border-quiet", className)} {...props} />;
}

export function EmptyState({
  title,
  body,
  action,
  icon,
}: {
  title: string;
  body?: ReactNode;
  action?: ReactNode;
  icon?: ReactNode;
}) {
  return (
    <div className="grid justify-items-center gap-2 border border-dashed border-rule px-6 py-12 text-center">
      {icon ? <div className="text-muted">{icon}</div> : null}
      <p className="text-[1.16625rem]">{title}</p>
      {body ? <p className="max-w-sm text-sm text-muted">{body}</p> : null}
      {action ? <div className="pt-2">{action}</div> : null}
    </div>
  );
}

type Tone = "info" | "success" | "warning" | "danger";

const tones: Record<Tone, string> = {
  info: "border-action bg-action-tint text-action",
  success: "border-success bg-success-tint text-success",
  warning: "border-warning bg-warning-tint text-warning",
  danger: "border-danger bg-danger-tint text-danger",
};

export function Notice({ tone = "info", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <p
      role={tone === "danger" ? "alert" : "status"}
      className={cn("border-l-2 px-4 py-2.5 text-sm", tones[tone])}
    >
      {children}
    </p>
  );
}

export type NavItem = { to: string; label: string; meta?: ReactNode; end?: boolean };

/** Side navigation. The current item is a blue box on a tint. */
export function SideNav({ label, items }: { label: string; items: NavItem[] }) {
  return (
    <nav aria-label={label}>
      <ul className="grid gap-1">
        {items.map((item) => (
          <li key={item.to}>
            <NavLink
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                cn(
                  "flex items-center justify-between gap-3 border px-3 py-2 transition-colors",
                  isActive
                    ? "border-action bg-action-tint text-action"
                    : "border-transparent hover:bg-quiet",
                )
              }
            >
              <span className="truncate">{item.label}</span>
              {item.meta ? <span className="shrink-0 text-sm text-muted">{item.meta}</span> : null}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** Route tabs. The current tab carries a blue rule. */
export function TabNav({ label, items }: { label: string; items: NavItem[] }) {
  return (
    <nav aria-label={label} className="border-b border-quiet">
      <ul className="-mb-px flex flex-wrap gap-6">
        {items.map((item) => (
          <li key={item.to}>
            <NavLink
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                cn(
                  "inline-block border-b-2 py-2.5 transition-colors",
                  isActive ? "border-action text-action" : "border-transparent text-muted hover:text-ink",
                )
              }
            >
              {item.label}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}

export function SectionLabel({ children }: { children: ReactNode }) {
  return <h3 className="text-sm uppercase tracking-wider text-muted">{children}</h3>;
}

export function Avatar({ name }: { name: string }) {
  const initials = name
    .split(/\s+/)
    .map((part) => part[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
  return (
    <span
      aria-hidden="true"
      className="inline-flex size-8 shrink-0 items-center justify-center rounded-full bg-quiet text-sm"
    >
      {initials}
    </span>
  );
}
