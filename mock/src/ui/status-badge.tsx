import type { SessionStatus } from "@/data/types.ts";
import { cn } from "@/lib/cn.ts";

const look: Record<SessionStatus, { label: string; text: string; dot: string; pulse?: boolean }> = {
  connecting: { label: "Connecting", text: "text-warning bg-warning-tint", dot: "bg-tag-amber", pulse: true },
  live: { label: "Recording", text: "text-success bg-success-tint", dot: "bg-success", pulse: true },
  paused: { label: "Paused", text: "text-warning bg-warning-tint", dot: "bg-warning" },
  ended: { label: "Ended", text: "text-muted bg-quiet", dot: "bg-muted" },
  failed: { label: "Failed", text: "text-danger bg-danger-tint", dot: "bg-danger" },
};

export function StatusBadge({ status }: { status: SessionStatus }) {
  const { label, text, dot, pulse } = look[status];
  return (
    <span className={cn("inline-flex h-6 items-center gap-1.5 px-2 text-sm", text)}>
      <span aria-hidden="true" className={cn("size-2 rounded-full", dot, pulse && "live-pulse")} />
      {label}
    </span>
  );
}
