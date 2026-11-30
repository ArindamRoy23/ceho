import type { Account, Project, Session } from "@/data/types.ts";

export function visibleProjects(account: Account, projects: Project[]): Project[] {
  if (account.role === "admin") {
    return projects;
  }
  return projects.filter((project) => project.memberIds.includes(account.id));
}

export function canControlSession(account: Account, session: Session): boolean {
  return account.role === "admin" || session.startedBy === account.id;
}

export function sessionsMatchingTags(sessions: Session[], tagIds: string[]): Session[] {
  if (tagIds.length === 0) {
    return sessions;
  }
  return sessions.filter((session) => tagIds.some((tagId) => session.tagIds.includes(tagId)));
}
