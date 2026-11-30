import type { ReactNode } from "react";
import type { Account, Session, Tag as TagRecord } from "@/data/types.ts";
import { formatDuration, formatWhen } from "@/lib/format.ts";
import {
  Button,
  DiscardIcon,
  PauseIcon,
  PlayIcon,
  StatusBadge,
  StopIcon,
  Tag,
  TrashIcon,
  UsersIcon,
} from "@/ui/index.ts";

export type SessionAction = "play" | "pause" | "stop" | "discard" | "delete";

function actionsFor(session: Session): SessionAction[] {
  switch (session.status) {
    case "connecting":
      return ["discard"];
    case "live":
      return ["pause", "stop", "discard"];
    case "paused":
      return ["play", "stop", "discard"];
    case "ended":
    case "failed":
      return ["delete"];
  }
}

const actionLook: Record<SessionAction, { label: string; icon: ReactNode; danger?: boolean }> = {
  play: { label: "Play", icon: <PlayIcon /> },
  pause: { label: "Pause", icon: <PauseIcon /> },
  stop: { label: "Stop", icon: <StopIcon /> },
  discard: { label: "Discard", icon: <DiscardIcon />, danger: true },
  delete: { label: "Delete", icon: <TrashIcon />, danger: true },
};

export function SessionRow({
  session,
  tags,
  startedBy,
  canControl,
  onAction,
}: {
  session: Session;
  tags: TagRecord[];
  startedBy: Account | undefined;
  canControl: boolean;
  onAction: (action: SessionAction) => void;
}) {
  const sessionTags = tags.filter((tag) => session.tagIds.includes(tag.id));
  const open = session.status === "live" || session.status === "paused";

  return (
    <li aria-label={session.name} className="grid gap-3 py-4 md:grid-cols-[1fr_auto] md:items-center">
      <div className="grid gap-2">
        <div className="flex flex-wrap items-center gap-3">
          <StatusBadge status={session.status} />
          <span className="text-[1.16625rem]">{session.name}</span>
        </div>
        <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted">
          <span>{formatWhen(session.startedAt)}</span>
          <span>{session.status === "connecting" ? "Not started" : formatDuration(session.durationSeconds)}</span>
          <span className="inline-flex items-center gap-1">
            <UsersIcon />
            {session.speakerCount === 1 ? "1 voice" : `${session.speakerCount} voices`}
          </span>
          <span>Started by {startedBy?.name ?? "unknown"}</span>
          {open ? <span>Finished turns are published as they land</span> : null}
        </p>
        {session.failure ? <p className="text-sm text-danger">{session.failure}</p> : null}
        {sessionTags.length > 0 ? (
          <div className="flex flex-wrap gap-1.5">
            {sessionTags.map((tag) => (
              <Tag key={tag.id} name={tag.name} color={tag.color} />
            ))}
          </div>
        ) : null}
      </div>
      {canControl ? (
        <div className="flex flex-wrap gap-2 md:justify-end">
          {actionsFor(session).map((action) => {
            const { label, icon, danger } = actionLook[action];
            return (
              <Button
                key={action}
                size="sm"
                variant={danger ? "danger" : "secondary"}
                icon={icon}
                onClick={() => {
                  onAction(action);
                }}
              >
                {label}
              </Button>
            );
          })}
        </div>
      ) : null}
    </li>
  );
}
