import { useState } from "react";
import { Link, Navigate, useParams } from "react-router";
import { useSignedInAccount } from "@/auth/auth.tsx";
import { canControlSession, sessionsMatchingTags, visibleProjects } from "@/data/access.ts";
import { useStore } from "@/data/store.tsx";
import type { Project, Session } from "@/data/types.ts";
import { ConfirmRemovalDialog } from "@/pages/projects/confirm-removal-dialog.tsx";
import { NewSessionDialog } from "@/pages/projects/new-session-dialog.tsx";
import { type SessionAction, SessionRow } from "@/pages/projects/session-row.tsx";
import {
  Avatar,
  Button,
  EmptyState,
  MicIcon,
  PageHeader,
  PlusIcon,
  RuledList,
  SectionLabel,
  SideNav,
  StatusBadge,
  Tag,
  TagToggle,
  UploadIcon,
} from "@/ui/index.ts";

export function ProjectsPage() {
  const account = useSignedInAccount();
  const { projects, sessions } = useStore();
  const { projectId } = useParams();
  const mine = visibleProjects(account, projects);
  const project = projectId ? mine.find((candidate) => candidate.id === projectId) : undefined;

  if (projectId && !project) {
    return <Navigate to="/projects" replace />;
  }

  const countFor = (id: string) => sessions.filter((session) => session.projectId === id).length;

  return (
    <div className="grid gap-8 lg:grid-cols-[16rem_1fr]">
      <aside className="grid content-start gap-3">
        <SectionLabel>{account.role === "admin" ? "All projects" : "Your projects"}</SectionLabel>
        {mine.length > 0 ? (
          <SideNav
            label="Projects"
            items={mine.map((item) => ({
              to: `/projects/${item.id}`,
              label: item.name,
              meta: countFor(item.id),
            }))}
          />
        ) : (
          <p className="text-sm text-muted">No projects yet.</p>
        )}
      </aside>
      <main>
        {project ? (
          <ProjectDetail key={project.id} project={project} />
        ) : (
          <ProjectOverview projects={mine} sessions={sessions} />
        )}
      </main>
    </div>
  );
}

function ProjectOverview({ projects, sessions }: { projects: Project[]; sessions: Session[] }) {
  return (
    <>
      <PageHeader title="Projects" description="Sessions are filed in a project. Tags on a project filter its sessions." />
      {projects.length === 0 ? (
        <EmptyState
          title="You are not in a project yet"
          body="An admin adds you to a project from the control plane."
        />
      ) : (
        <ul className="grid gap-4 md:grid-cols-2">
          {projects.map((project) => {
            const own = sessions.filter((session) => session.projectId === project.id);
            const live = own.some((session) => session.status === "live");
            return (
              <li key={project.id}>
                <Link
                  to={`/projects/${project.id}`}
                  className="grid h-full gap-3 border border-quiet bg-surface p-5 transition-colors hover:border-action"
                >
                  <div className="flex items-start justify-between gap-3">
                    <span className="text-[1.16625rem]">{project.name}</span>
                    {live ? <StatusBadge status="live" /> : null}
                  </div>
                  <p className="text-sm text-muted">{project.details}</p>
                  <div className="flex flex-wrap gap-1.5">
                    {project.tags.map((tag) => (
                      <Tag key={tag.id} name={tag.name} color={tag.color} />
                    ))}
                  </div>
                  <p className="text-sm text-muted">
                    {own.length === 1 ? "1 session" : `${own.length} sessions`} · {project.memberIds.length} members
                  </p>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}

type Pending = { kind: "discard" | "delete"; session: Session } | null;

function ProjectDetail({ project }: { project: Project }) {
  const account = useSignedInAccount();
  const { accounts, sessions, createSession, setSessionStatus, removeSession } = useStore();
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [creating, setCreating] = useState(false);
  const [pending, setPending] = useState<Pending>(null);

  const projectSessions = sessions.filter((session) => session.projectId === project.id);
  const shown = sessionsMatchingTags(projectSessions, selectedTags);
  const members = accounts.filter((candidate) => project.memberIds.includes(candidate.id));

  function onAction(session: Session, action: SessionAction) {
    switch (action) {
      case "play":
        setSessionStatus(session.id, "live");
        return;
      case "pause":
        setSessionStatus(session.id, "paused");
        return;
      case "stop":
        setSessionStatus(session.id, "ended");
        return;
      case "discard":
      case "delete":
        setPending({ kind: action, session });
        return;
    }
  }

  function toggleTag(tagId: string) {
    setSelectedTags((current) =>
      current.includes(tagId) ? current.filter((id) => id !== tagId) : [...current, tagId],
    );
  }

  return (
    <>
      <PageHeader
        title={project.name}
        description={project.details}
        actions={
          <>
            <Button icon={<UploadIcon />} disabled title="The first beta captures through WebRTC only">
              Upload recording
            </Button>
            <Button
              variant="primary"
              icon={<PlusIcon />}
              onClick={() => {
                setCreating(true);
              }}
            >
              New session
            </Button>
          </>
        }
      >
        <div className="flex items-center gap-2 text-sm text-muted">
          <div className="flex -space-x-2">
            {members.map((member) => (
              <Avatar key={member.id} name={member.name} />
            ))}
          </div>
          <span>{members.map((member) => member.name).join(", ") || "No members"}</span>
        </div>
      </PageHeader>

      <section className="grid gap-3 pb-6" aria-label="Filter sessions">
        <div className="flex items-center justify-between gap-4">
          <SectionLabel>Filter by tag</SectionLabel>
          {selectedTags.length > 0 ? (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setSelectedTags([]);
              }}
            >
              Clear filters
            </Button>
          ) : null}
        </div>
        {project.tags.length > 0 ? (
          <div className="flex flex-wrap gap-2">
            {project.tags.map((tag) => (
              <TagToggle
                key={tag.id}
                name={tag.name}
                color={tag.color}
                selected={selectedTags.includes(tag.id)}
                onToggle={() => {
                  toggleTag(tag.id);
                }}
              />
            ))}
          </div>
        ) : (
          <p className="text-sm text-muted">This project has no tags. An admin adds them.</p>
        )}
      </section>

      <div className="flex items-baseline justify-between pb-2">
        <h2 className="text-[1.16625rem]">Sessions</h2>
        <span className="text-sm text-muted">
          {selectedTags.length > 0
            ? `Showing ${shown.length} of ${projectSessions.length}`
            : `${projectSessions.length} total`}
        </span>
      </div>

      {projectSessions.length === 0 ? (
        <EmptyState
          icon={<MicIcon width={28} height={28} />}
          title="No sessions yet"
          body="Start a session to capture a conversation into this project."
          action={
            <Button
              variant="primary"
              icon={<PlusIcon />}
              onClick={() => {
                setCreating(true);
              }}
            >
              Start the first session
            </Button>
          }
        />
      ) : shown.length === 0 ? (
        <EmptyState title="No sessions match these tags" body="A session shows when it carries any selected tag." />
      ) : (
        <RuledList aria-label="Sessions">
          {shown.map((session) => (
            <SessionRow
              key={session.id}
              session={session}
              tags={project.tags}
              startedBy={accounts.find((candidate) => candidate.id === session.startedBy)}
              canControl={canControlSession(account, session)}
              onAction={(action) => {
                onAction(session, action);
              }}
            />
          ))}
        </RuledList>
      )}

      {creating ? (
        <NewSessionDialog
          projectName={project.name}
          tags={project.tags}
          onClose={() => {
            setCreating(false);
          }}
          onStart={(input) => {
            createSession(project.id, account.id, input);
            setCreating(false);
          }}
        />
      ) : null}

      {pending ? (
        <ConfirmRemovalDialog
          kind={pending.kind}
          session={pending.session}
          onClose={() => {
            setPending(null);
          }}
          onConfirm={() => {
            removeSession(pending.session.id);
            setPending(null);
          }}
        />
      ) : null}
    </>
  );
}
