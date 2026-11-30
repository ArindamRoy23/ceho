import { createContext, type ReactNode, useContext, useMemo, useState } from "react";
import { seedAccounts, seedProjects, seedSessions, seedSettings } from "@/data/fixtures.ts";
import type {
  Account,
  Project,
  Session,
  SessionStatus,
  TagColor,
  TenantSettings,
} from "@/data/types.ts";

type NewSession = { name: string; tagIds: string[] };

type Store = {
  accounts: Account[];
  projects: Project[];
  sessions: Session[];
  settings: TenantSettings;
  createSession: (projectId: string, startedBy: string, input: NewSession) => Session;
  setSessionStatus: (sessionId: string, status: SessionStatus) => void;
  removeSession: (sessionId: string) => void;
  createProject: (name: string, details: string) => Project;
  addMember: (projectId: string, accountId: string) => void;
  removeMember: (projectId: string, accountId: string) => void;
  addTag: (projectId: string, name: string, color: TagColor) => void;
  removeTag: (projectId: string, tagId: string) => void;
  saveSettings: (settings: TenantSettings) => void;
};

const StoreContext = createContext<Store | null>(null);

let nextId = 1000;
function newId(prefix: string): string {
  nextId += 1;
  return `${prefix}-${nextId}`;
}

export function StoreProvider({ children }: { children: ReactNode }) {
  const [accounts] = useState(seedAccounts);
  const [projects, setProjects] = useState(seedProjects);
  const [sessions, setSessions] = useState(seedSessions);
  const [settings, setSettings] = useState(seedSettings);

  const store = useMemo<Store>(() => {
    function updateProject(projectId: string, change: (project: Project) => Project) {
      setProjects((current) =>
        current.map((project) => (project.id === projectId ? change(project) : project)),
      );
    }

    return {
      accounts,
      projects,
      sessions,
      settings,
      createSession(projectId, startedBy, input) {
        const session: Session = {
          id: newId("s"),
          projectId,
          name: input.name,
          startedBy,
          startedAt: new Date().toISOString(),
          durationSeconds: 0,
          status: "live",
          tagIds: input.tagIds,
          speakerCount: 0,
        };
        setSessions((current) => [session, ...current]);
        return session;
      },
      setSessionStatus(sessionId, status) {
        setSessions((current) =>
          current.map((session) => (session.id === sessionId ? { ...session, status } : session)),
        );
      },
      removeSession(sessionId) {
        setSessions((current) => current.filter((session) => session.id !== sessionId));
      },
      createProject(name, details) {
        const project: Project = { id: newId("p"), name, details, tags: [], memberIds: [] };
        setProjects((current) => [...current, project]);
        return project;
      },
      addMember(projectId, accountId) {
        updateProject(projectId, (project) =>
          project.memberIds.includes(accountId)
            ? project
            : { ...project, memberIds: [...project.memberIds, accountId] },
        );
      },
      removeMember(projectId, accountId) {
        updateProject(projectId, (project) => ({
          ...project,
          memberIds: project.memberIds.filter((id) => id !== accountId),
        }));
      },
      addTag(projectId, name, color) {
        updateProject(projectId, (project) => ({
          ...project,
          tags: [...project.tags, { id: newId("t"), name, color }],
        }));
      },
      removeTag(projectId, tagId) {
        updateProject(projectId, (project) => ({
          ...project,
          tags: project.tags.filter((tag) => tag.id !== tagId),
        }));
        setSessions((current) =>
          current.map((session) =>
            session.tagIds.includes(tagId)
              ? { ...session, tagIds: session.tagIds.filter((id) => id !== tagId) }
              : session,
          ),
        );
      },
      saveSettings(next) {
        setSettings(next);
      },
    };
  }, [accounts, projects, sessions, settings]);

  return <StoreContext.Provider value={store}>{children}</StoreContext.Provider>;
}

export function useStore(): Store {
  const store = useContext(StoreContext);
  if (!store) {
    throw new Error("useStore must be used inside StoreProvider");
  }
  return store;
}
