export type Role = "admin" | "user";

export type Account = {
  id: string;
  login: string;
  password: string;
  name: string;
  role: Role;
};

export type TagColor = "sky" | "teal" | "amber" | "rose" | "violet" | "lime";

export const TAG_COLORS: readonly TagColor[] = ["sky", "teal", "amber", "rose", "violet", "lime"];

export type Tag = {
  id: string;
  name: string;
  color: TagColor;
};

export type Project = {
  id: string;
  name: string;
  details: string;
  tags: Tag[];
  memberIds: string[];
};

export type SessionStatus = "connecting" | "live" | "paused" | "ended" | "failed";

export type Session = {
  id: string;
  projectId: string;
  name: string;
  startedBy: string;
  startedAt: string;
  durationSeconds: number;
  status: SessionStatus;
  tagIds: string[];
  speakerCount: number;
  failure?: string;
};

export type ToolId = "retrieval" | "mail" | "chat";

export type SensemakerTool = {
  id: ToolId;
  name: string;
  description: string;
  alwaysOn: boolean;
  enabled: boolean;
};

export type TenantSettings = {
  language: string;
  recordingLocation: string;
  recordingRetentionDays: number;
  eventLifetimeDays: number;
  tools: SensemakerTool[];
};
