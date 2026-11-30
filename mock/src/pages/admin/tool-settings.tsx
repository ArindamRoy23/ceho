import { type FormEvent, useState } from "react";
import { useStore } from "@/data/store.tsx";
import type { ToolId } from "@/data/types.ts";
import { Notice, Panel, SaveBar, Switch } from "@/ui/index.ts";

export function ToolSettings() {
  const { settings, saveSettings } = useStore();
  const [tools, setTools] = useState(settings.tools);
  const [saved, setSaved] = useState(false);

  const dirty = tools.some(
    (tool, index) => tool.enabled !== settings.tools[index]?.enabled,
  );

  function toggle(id: ToolId, enabled: boolean) {
    setTools((current) => current.map((tool) => (tool.id === id ? { ...tool, enabled } : tool)));
    setSaved(false);
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    saveSettings({ ...settings, tools });
    setSaved(true);
  }

  return (
    <form className="grid max-w-2xl gap-6" onSubmit={onSubmit}>
      <Panel
        title="Tools this client may use"
        description="Slots, not a catalog. Retrieval over the project is always on. A tool result is labeled as a tool result."
      >
        <div className="divide-y divide-quiet">
          {tools.map((tool) => (
            <Switch
              key={tool.id}
              label={tool.name}
              description={tool.description}
              checked={tool.enabled}
              disabled={tool.alwaysOn}
              aside={
                tool.alwaysOn ? (
                  <span className="border border-quiet bg-quiet px-1.5 text-sm text-muted">Always on</span>
                ) : null
              }
              onChange={(enabled) => {
                toggle(tool.id, enabled);
              }}
            />
          ))}
        </div>
      </Panel>
      <Notice tone="info">
        Mail and chat are placeholders from the sketch. Named integrations do not ship with the first version.
      </Notice>
      <SaveBar
        dirty={dirty}
        saved={saved}
        onReset={() => {
          setTools(settings.tools);
          setSaved(false);
        }}
      />
    </form>
  );
}
