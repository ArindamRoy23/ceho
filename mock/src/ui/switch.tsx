import { type ReactNode, useId } from "react";
import { cn } from "@/lib/cn.ts";

export function Switch({
  label,
  description,
  checked,
  disabled,
  onChange,
  aside,
}: {
  label: string;
  description?: ReactNode;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
  aside?: ReactNode;
}) {
  const id = useId();
  return (
    <div className="flex items-start justify-between gap-6 py-4">
      <div className="grid gap-1">
        <span className="flex items-center gap-2">
          <span id={`${id}-label`}>{label}</span>
          {aside}
        </span>
        {description ? (
          <span id={`${id}-description`} className="text-sm text-muted">
            {description}
          </span>
        ) : null}
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-labelledby={`${id}-label`}
        aria-describedby={description ? `${id}-description` : undefined}
        disabled={disabled}
        onClick={() => {
          onChange(!checked);
        }}
        className={cn(
          "relative mt-0.5 h-6 w-11 shrink-0 rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-60",
          checked ? "border-action bg-action" : "border-rule bg-quiet",
        )}
      >
        <span
          aria-hidden="true"
          className={cn(
            "absolute top-0.5 size-[18px] rounded-full bg-surface shadow-sm transition-[left]",
            checked ? "left-[22px]" : "left-0.5",
          )}
        />
      </button>
    </div>
  );
}
