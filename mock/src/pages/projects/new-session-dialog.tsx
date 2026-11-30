import { type FormEvent, useState } from "react";
import type { Tag } from "@/data/types.ts";
import { Button, Checkbox, Dialog, MicIcon, SectionLabel, TagToggle, TextField } from "@/ui/index.ts";

export function NewSessionDialog({
  projectName,
  tags,
  onStart,
  onClose,
}: {
  projectName: string;
  tags: Tag[];
  onStart: (input: { name: string; tagIds: string[] }) => void;
  onClose: () => void;
}) {
  const [name, setName] = useState("");
  const [tagIds, setTagIds] = useState<string[]>([]);
  const [consented, setConsented] = useState(false);
  const ready = name.trim() !== "" && consented;

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (ready) onStart({ name: name.trim(), tagIds });
  }

  return (
    <Dialog title="New session" description={`Filed in ${projectName}. Captured live over WebRTC.`} onClose={onClose}>
      <form className="grid gap-5" onSubmit={onSubmit}>
        <TextField
          label="Session name"
          value={name}
          onChange={(event) => {
            setName(event.target.value);
          }}
          required
          autoFocus
        />
        {tags.length > 0 ? (
          <div className="grid gap-2">
            <SectionLabel>Tags</SectionLabel>
            <div className="flex flex-wrap gap-2">
              {tags.map((tag) => (
                <TagToggle
                  key={tag.id}
                  name={tag.name}
                  color={tag.color}
                  selected={tagIds.includes(tag.id)}
                  onToggle={() => {
                    setTagIds((current) =>
                      current.includes(tag.id) ? current.filter((id) => id !== tag.id) : [...current, tag.id],
                    );
                  }}
                />
              ))}
            </div>
          </div>
        ) : null}
        <div className="border-l-2 border-action bg-action-tint px-4 py-3">
          <Checkbox
            label="Everyone in the room knows this session is recorded and has agreed. Each person who joins sees this prompt before capture starts."
            checked={consented}
            onChange={(event) => {
              setConsented(event.target.checked);
            }}
          />
        </div>
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" icon={<MicIcon />} disabled={!ready}>
            Start recording
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
