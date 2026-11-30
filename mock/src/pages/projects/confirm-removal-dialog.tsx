import type { Session } from "@/data/types.ts";
import { Button, Dialog } from "@/ui/index.ts";

const copy = {
  discard: {
    title: "Discard this take?",
    body: "The take is dropped. It never becomes a report, and nothing from it reaches Sensemaker.",
    confirm: "Discard take",
  },
  delete: {
    title: "Delete this session?",
    body: "Its audio and turns are deleted, and Sensemaker drops everything it stored from this session.",
    confirm: "Delete session",
  },
} as const;

export function ConfirmRemovalDialog({
  kind,
  session,
  onConfirm,
  onClose,
}: {
  kind: keyof typeof copy;
  session: Session;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const { title, body, confirm } = copy[kind];
  return (
    <Dialog
      title={title}
      description={session.name}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger" onClick={onConfirm}>
            {confirm}
          </Button>
        </>
      }
    >
      <p>{body}</p>
    </Dialog>
  );
}
