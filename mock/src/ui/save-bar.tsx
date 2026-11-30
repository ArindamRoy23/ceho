import { Button } from "@/ui/button.tsx";
import { Notice } from "@/ui/layout.tsx";

export function SaveBar({
  dirty,
  saved,
  onReset,
}: {
  dirty: boolean;
  saved: boolean;
  onReset: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-4 border-t border-quiet pt-5">
      <div>{saved && !dirty ? <Notice tone="success">Settings saved.</Notice> : null}</div>
      <div className="flex gap-2">
        <Button onClick={onReset} disabled={!dirty}>
          Reset
        </Button>
        <Button type="submit" variant="primary" disabled={!dirty}>
          Save
        </Button>
      </div>
    </div>
  );
}
