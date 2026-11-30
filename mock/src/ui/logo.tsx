import { cn } from "@/lib/cn.ts";

/** Wordmark in currentColor, so it follows the surrounding theme. */
export function Logo({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-2 tracking-[0.2em]", className)}>
      <svg viewBox="0 0 24 24" className="size-[1.1em]" aria-hidden="true">
        <circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" strokeWidth="2" />
        <circle cx="12" cy="12" r="5" fill="none" stroke="currentColor" strokeWidth="2" opacity="0.55" />
        <circle cx="12" cy="12" r="1.6" fill="currentColor" />
      </svg>
      CEHO
    </span>
  );
}
