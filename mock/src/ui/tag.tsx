import type { ReactNode } from "react";
import type { TagColor } from "@/data/types.ts";
import { cn } from "@/lib/cn.ts";

const swatch: Record<TagColor, string> = {
  sky: "bg-tag-sky",
  teal: "bg-tag-teal",
  amber: "bg-tag-amber",
  rose: "bg-tag-rose",
  violet: "bg-tag-violet",
  lime: "bg-tag-lime",
};

export function TagSwatch({ color, className }: { color: TagColor; className?: string }) {
  return (
    <span aria-hidden="true" className={cn("inline-block size-2.5 rounded-full", swatch[color], className)} />
  );
}

const shape = "inline-flex items-center gap-1.5 border px-2.5 text-sm";

/** A read-only tag label. */
export function Tag({ name, color, trailing }: { name: string; color: TagColor; trailing?: ReactNode }) {
  return (
    <span className={cn(shape, "h-6 border-quiet bg-surface text-ink")}>
      <TagSwatch color={color} />
      {name}
      {trailing}
    </span>
  );
}

/** A tag that toggles a filter. Selected is a blue box on a tint. */
export function TagToggle({
  name,
  color,
  selected,
  onToggle,
}: {
  name: string;
  color: TagColor;
  selected: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onToggle}
      className={cn(
        shape,
        "h-8 transition-colors",
        selected ? "border-action bg-action-tint text-action" : "border-rule bg-surface hover:bg-pressed",
      )}
    >
      <TagSwatch color={color} />
      {name}
    </button>
  );
}
