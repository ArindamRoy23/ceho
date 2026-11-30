import type { Account, Project, Session, TenantSettings } from "@/data/types.ts";

export const LANGUAGES = [
  { value: "en", label: "English" },
  { value: "nl", label: "Dutch" },
  { value: "de", label: "German" },
  { value: "fr", label: "French" },
  { value: "hi", label: "Hindi" },
  { value: "multi", label: "Multilingual (detect per turn)" },
] as const;

export const RECORDING_LOCATIONS = [
  { value: "eu-west", label: "EU West (Amsterdam)" },
  { value: "eu-central", label: "EU Central (Frankfurt)" },
  { value: "us-east", label: "US East (Virginia)" },
  { value: "ap-south", label: "Asia Pacific (Mumbai)" },
] as const;

export function seedAccounts(): Account[] {
  return [
    { id: "u-admin", login: "admin", password: "admin", name: "Asha Rao", role: "admin" },
    { id: "u-mina", login: "mina", password: "mina", name: "Mina Kapoor", role: "user" },
    { id: "u-joel", login: "joel", password: "joel", name: "Joel Varga", role: "user" },
    { id: "u-lena", login: "lena", password: "lena", name: "Lena Ortiz", role: "user" },
  ];
}

export function seedProjects(): Project[] {
  return [
    {
      id: "p-riverside",
      name: "Riverside housing consultation",
      details: "Resident listening sessions ahead of the 2027 zoning plan.",
      tags: [
        { id: "t-residents", name: "Residents", color: "sky" },
        { id: "t-council", name: "Council", color: "teal" },
        { id: "t-followup", name: "Follow-up", color: "amber" },
      ],
      memberIds: ["u-mina", "u-joel"],
    },
    {
      id: "p-clinic",
      name: "Clinic intake pilot",
      details: "Front-desk intake conversations at two partner clinics.",
      tags: [
        { id: "t-intake", name: "Intake", color: "violet" },
        { id: "t-triage", name: "Triage", color: "rose" },
        { id: "t-callback", name: "Callback", color: "amber" },
      ],
      memberIds: ["u-mina", "u-lena"],
    },
    {
      id: "p-offsite",
      name: "Board offsite 2027",
      details: "Nothing recorded yet.",
      tags: [],
      memberIds: ["u-mina"],
    },
    {
      id: "p-vendor",
      name: "Vendor review",
      details: "Quarterly supplier check-ins.",
      tags: [{ id: "t-q4", name: "Q4", color: "lime" }],
      memberIds: ["u-joel"],
    },
  ];
}

export function seedSessions(): Session[] {
  return [
    {
      id: "s-101",
      projectId: "p-riverside",
      name: "North ward residents evening",
      startedBy: "u-mina",
      startedAt: "2026-11-30T05:40:00.000Z",
      durationSeconds: 1460,
      status: "live",
      tagIds: ["t-residents"],
      speakerCount: 4,
    },
    {
      id: "s-102",
      projectId: "p-riverside",
      name: "Council liaison briefing",
      startedBy: "u-joel",
      startedAt: "2026-11-27T09:15:00.000Z",
      durationSeconds: 3125,
      status: "ended",
      tagIds: ["t-council", "t-followup"],
      speakerCount: 3,
    },
    {
      id: "s-103",
      projectId: "p-riverside",
      name: "South ward drop-in",
      startedBy: "u-mina",
      startedAt: "2026-11-25T16:00:00.000Z",
      durationSeconds: 840,
      status: "paused",
      tagIds: ["t-residents", "t-followup"],
      speakerCount: 2,
    },
    {
      id: "s-104",
      projectId: "p-riverside",
      name: "Landlord forum",
      startedBy: "u-joel",
      startedAt: "2026-11-24T11:30:00.000Z",
      durationSeconds: 95,
      status: "failed",
      tagIds: ["t-residents"],
      speakerCount: 1,
      failure: "Connection lost before the first turn finished.",
    },
    {
      id: "s-105",
      projectId: "p-riverside",
      name: "Youth panel",
      startedBy: "u-joel",
      startedAt: "2026-11-30T06:20:00.000Z",
      durationSeconds: 0,
      status: "connecting",
      tagIds: [],
      speakerCount: 0,
    },
    {
      id: "s-201",
      projectId: "p-clinic",
      name: "Clinic A, Monday desk",
      startedBy: "u-lena",
      startedAt: "2026-11-23T03:30:00.000Z",
      durationSeconds: 5410,
      status: "ended",
      tagIds: ["t-intake"],
      speakerCount: 5,
    },
    {
      id: "s-202",
      projectId: "p-clinic",
      name: "Clinic B, triage review",
      startedBy: "u-mina",
      startedAt: "2026-11-21T08:10:00.000Z",
      durationSeconds: 2290,
      status: "ended",
      tagIds: ["t-triage"],
      speakerCount: 3,
    },
    {
      id: "s-301",
      projectId: "p-vendor",
      name: "Packaging supplier",
      startedBy: "u-joel",
      startedAt: "2026-11-18T10:00:00.000Z",
      durationSeconds: 1880,
      status: "ended",
      tagIds: ["t-q4"],
      speakerCount: 2,
    },
  ];
}

export function seedSettings(): TenantSettings {
  return {
    language: "en",
    recordingLocation: "eu-west",
    recordingRetentionDays: 90,
    eventLifetimeDays: 30,
    tools: [
      {
        id: "retrieval",
        name: "Project retrieval",
        description: "Ask searches every published turn in the project. Always available.",
        alwaysOn: true,
        enabled: true,
      },
      {
        id: "mail",
        name: "Mail",
        description: "Placeholder slot. Answers may draw on connected mail, labeled as a tool result.",
        alwaysOn: false,
        enabled: false,
      },
      {
        id: "chat",
        name: "Chat",
        description: "Placeholder slot. Answers may draw on connected chat, labeled as a tool result.",
        alwaysOn: false,
        enabled: true,
      },
    ],
  };
}
