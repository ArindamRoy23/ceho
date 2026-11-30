import type { ComponentProps, ReactNode } from "react";
import { Link, type LinkProps } from "react-router";
import { cn } from "@/lib/cn.ts";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "md" | "sm";

const base =
  "inline-flex items-center justify-center gap-2 whitespace-nowrap border transition-colors disabled:cursor-not-allowed disabled:opacity-45";

const variants: Record<ButtonVariant, string> = {
  primary:
    "rounded-full border-action bg-action text-white hover:bg-ink hover:border-ink disabled:hover:bg-action disabled:hover:border-action",
  secondary: "border-rule bg-surface text-ink hover:bg-pressed",
  ghost: "border-transparent bg-transparent text-ink hover:bg-quiet",
  danger: "border-danger bg-surface text-danger hover:bg-danger-tint",
};

const sizes: Record<ButtonSize, string> = {
  md: "h-10 px-5 text-base",
  sm: "h-8 px-3 text-sm",
};

type Shared = { variant?: ButtonVariant; size?: ButtonSize; icon?: ReactNode };

export function buttonClass(variant: ButtonVariant = "secondary", size: ButtonSize = "md") {
  return cn(base, variants[variant], sizes[size]);
}

export function Button({
  variant = "secondary",
  size = "md",
  icon,
  className,
  children,
  type = "button",
  ...props
}: ComponentProps<"button"> & Shared) {
  return (
    <button type={type} className={cn(buttonClass(variant, size), className)} {...props}>
      {icon}
      {children}
    </button>
  );
}

export function ButtonLink({
  variant = "secondary",
  size = "md",
  icon,
  className,
  children,
  ...props
}: LinkProps & Shared) {
  return (
    <Link className={cn(buttonClass(variant, size), className)} {...props}>
      {icon}
      {children}
    </Link>
  );
}

export function IconButton({
  label,
  variant = "ghost",
  className,
  children,
  ...props
}: Omit<ComponentProps<"button">, "aria-label"> & { label: string; variant?: ButtonVariant }) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      className={cn(base, variants[variant], "size-8 p-0", className)}
      {...props}
    >
      {children}
    </button>
  );
}
