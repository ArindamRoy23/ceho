import { type FormEvent, useState } from "react";
import { useStore } from "@/data/store.tsx";
import { TAG_COLORS, type TagColor } from "@/data/types.ts";
import { cn } from "@/lib/cn.ts";
import { Avatar, Button, EmptyState, IconButton, Panel, PlusIcon, RuledList, SectionLabel, SelectField, Tag, TextField, TrashIcon } from "@/ui/index.ts";

export function MembershipSettings() {
  const { accounts, projects, sessions, createProject, addMember, removeMember, addTag, removeTag } = useStore();
  const [selectedId, setSelectedId] = useState(projects[0]?.id ?? "");
  const [projectName, setProjectName] = useState("");
  const [details, setDetails] = useState("");
  const [memberId, setMemberId] = useState("");
  const [tagName, setTagName] = useState("");
  const [tagColor, setTagColor] = useState<TagColor>("sky");

  const selected = projects.find((project) => project.id === selectedId) ?? projects[0];

  function onCreateProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = projectName.trim();
    if (!name) return;
    const project = createProject(name, details.trim() || "No description yet.");
    setSelectedId(project.id);
    setProjectName("");
    setDetails("");
  }

  function onAddMember(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected || !memberId) return;
    addMember(selected.id, memberId);
    setMemberId("");
  }

  function onAddTag(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = tagName.trim();
    if (!selected || !name) return;
    addTag(selected.id, name, tagColor);
    setTagName("");
    setTagColor(TAG_COLORS[(TAG_COLORS.indexOf(tagColor) + 1) % TAG_COLORS.length] ?? "sky");
  }

  const candidates = selected
    ? accounts.filter((account) => account.role !== "admin" && !selected.memberIds.includes(account.id))
    : [];

  return (
    <div className="grid gap-8 lg:grid-cols-[18rem_1fr]">
      <aside className="grid content-start gap-6">
        <div className="grid gap-2">
          <SectionLabel>Projects</SectionLabel>
          <ul className="grid gap-1" aria-label="Projects">
            {projects.map((project) => {
              const count = sessions.filter((session) => session.projectId === project.id).length;
              const active = project.id === selected?.id;
              return (
                <li key={project.id}>
                  <button
                    type="button"
                    aria-pressed={active}
                    onClick={() => {
                      setSelectedId(project.id);
                      setMemberId("");
                    }}
                    className={cn(
                      "flex w-full items-center justify-between gap-3 border px-3 py-2 text-left transition-colors",
                      active ? "border-action bg-action-tint text-action" : "border-transparent hover:bg-quiet",
                    )}
                  >
                    <span className="truncate">{project.name}</span>
                    <span aria-hidden="true" className="text-sm text-muted">
                      {count}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
        <form className="grid gap-3 border-t border-quiet pt-5" onSubmit={onCreateProject}>
          <SectionLabel>New project</SectionLabel>
          <TextField
            label="New project name"
            value={projectName}
            onChange={(event) => {
              setProjectName(event.target.value);
            }}
            required
          />
          <TextField
            label="Details"
            value={details}
            onChange={(event) => {
              setDetails(event.target.value);
            }}
          />
          <Button type="submit" variant="primary" icon={<PlusIcon />} disabled={!projectName.trim()}>
            Create project
          </Button>
        </form>
      </aside>

      {selected ? (
        <div className="grid content-start gap-6">
          <div className="grid gap-1">
            <h2 className="text-[1.555rem] leading-tight">{selected.name}</h2>
            <p className="text-muted">{selected.details}</p>
          </div>

          <Panel
            title="Membership"
            description="Hot is the only membership list. Removing someone makes this project unreachable to them in Sensemaker."
          >
            {selected.memberIds.length === 0 ? (
              <EmptyState title="No members yet" body="Add the people who work in this project." />
            ) : (
              <RuledList aria-label="Members">
                {selected.memberIds.map((id) => {
                  const member = accounts.find((account) => account.id === id);
                  return (
                    <li key={id} className="flex items-center justify-between gap-3 py-3">
                      <span className="flex items-center gap-3">
                        <Avatar name={member?.name ?? "Unknown"} />
                        <span>
                          <span className="block">{member?.name ?? "Unknown account"}</span>
                          <span className="text-sm text-muted">{member?.login}</span>
                        </span>
                      </span>
                      <IconButton
                        label={`Remove ${member?.name ?? "member"}`}
                        variant="danger"
                        onClick={() => {
                          removeMember(selected.id, id);
                        }}
                      >
                        <TrashIcon />
                      </IconButton>
                    </li>
                  );
                })}
              </RuledList>
            )}
            <form className="mt-4 flex flex-wrap items-end gap-3" onSubmit={onAddMember}>
              <SelectField
                className="min-w-56 flex-1"
                label="Add member"
                value={memberId}
                placeholder={candidates.length === 0 ? "Everyone is already a member" : "Choose an account"}
                options={candidates.map((account) => ({
                  value: account.id,
                  label: `${account.name} (${account.login})`,
                }))}
                onChange={(event) => {
                  setMemberId(event.target.value);
                }}
              />
              <Button type="submit" variant="primary" disabled={!memberId}>
                Add
              </Button>
            </form>
          </Panel>

          <Panel title="Tags" description="Tags filter sessions inside the project. They are not topics.">
            {selected.tags.length === 0 ? (
              <p className="pb-3 text-sm text-muted">No tags yet.</p>
            ) : (
              <RuledList aria-label="Tags">
                {selected.tags.map((tag) => (
                  <li key={tag.id} className="flex items-center justify-between gap-3 py-3">
                    <Tag name={tag.name} color={tag.color} />
                    <IconButton
                      label={`Remove tag ${tag.name}`}
                      variant="danger"
                      onClick={() => {
                        removeTag(selected.id, tag.id);
                      }}
                    >
                      <TrashIcon />
                    </IconButton>
                  </li>
                ))}
              </RuledList>
            )}
            <form className="mt-4 flex flex-wrap items-end gap-3" onSubmit={onAddTag}>
              <TextField
                className="min-w-48 flex-1"
                label="New tag"
                value={tagName}
                onChange={(event) => {
                  setTagName(event.target.value);
                }}
              />
              <label className="grid gap-1.5 text-sm text-muted">
                Colour
                <span className="flex h-10 items-center gap-1 border-x border-rule bg-surface px-2">
                  {TAG_COLORS.map((color) => (
                    <button
                      key={color}
                      type="button"
                      aria-label={color}
                      aria-pressed={tagColor === color}
                      onClick={() => {
                        setTagColor(color);
                      }}
                      className={cn(
                        "size-5 rounded-full",
                        color === "sky" && "bg-tag-sky",
                        color === "teal" && "bg-tag-teal",
                        color === "amber" && "bg-tag-amber",
                        color === "rose" && "bg-tag-rose",
                        color === "violet" && "bg-tag-violet",
                        color === "lime" && "bg-tag-lime",
                        tagColor === color ? "ring-2 ring-action ring-offset-2" : "",
                      )}
                    />
                  ))}
                </span>
              </label>
              <Button type="submit" disabled={!tagName.trim()}>
                Add tag
              </Button>
            </form>
          </Panel>
        </div>
      ) : (
        <EmptyState title="No projects yet" body="Create one to start adding members." />
      )}
    </div>
  );
}
