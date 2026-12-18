import { z } from "zod";
import { id, readReport, type Report } from "./report";

const timestamp = z.iso.datetime({ offset: true });
const projects = z.object({ projects: z.array(z.object({ project_id: id, name: z.string() })) });
const topics = z.object({
  topics: z.array(z.object({ topic_id: id, subject: z.string(), updated_at: timestamp })),
});
const turn = z.object({
  session_id: id,
  turn_id: id,
  speaker_id: id,
  quote: z.string(),
  start_at: timestamp,
  end_at: timestamp,
  audio_available: z.boolean(),
});
const citation = z.object({ id, memory: z.string().nullable(), turns: z.array(turn) });
const evidence = z.object({ citations: z.array(citation) });
export type Turn = z.infer<typeof turn>;
export type Citation = z.infer<typeof citation>;
export type Topic = z.infer<typeof topics>["topics"][number];
export type Project = z.infer<typeof projects>["projects"][number];

export type TopicService = {
  projects(signal: AbortSignal): Promise<Project[]>;
  topics(project: string, signal: AbortSignal): Promise<Topic[]>;
  report(project: string, topic: string, signal: AbortSignal): Promise<Report>;
  citations(
    project: string,
    topic: string,
    sentence: string,
    signal: AbortSignal,
  ): Promise<Citation[]>;
  audio(
    project: string,
    topic: string,
    sentence: string,
    turn: Turn,
    signal: AbortSignal,
  ): Promise<Blob>;
};

export class Unavailable extends Error {}

export function delibero(token: string, onExpired: () => void): TopicService {
  async function get(signal: AbortSignal, ...parts: string[]) {
    const path = ["/api/delibero/projects", ...parts.map(encodeURIComponent)].join("/");
    const response = await fetch(path, {
      headers: { Authorization: "Bearer " + token },
      signal: AbortSignal.any([signal, AbortSignal.timeout(20000)]),
      cache: "no-store",
      redirect: "error",
    });
    if (response.status === 401 && !signal.aborted) onExpired();
    if (response.status === 404) throw new Unavailable();
    if (!response.ok) throw new Error("Delibero request failed");
    return response;
  }

  return {
    async projects(signal) {
      const response = await get(signal);
      return projects.parse(await response.json()).projects;
    },
    async topics(project, signal) {
      const response = await get(signal, project, "topics");
      return topics.parse(await response.json()).topics;
    },
    async report(project, topic, signal) {
      const response = await get(signal, project, "topics", topic);
      return readReport(await response.json(), topic);
    },
    async citations(project, topic, sentence, signal) {
      const response = await get(
        signal,
        project,
        "topics",
        topic,
        "sentences",
        sentence,
        "citations",
      );
      return evidence.parse(await response.json()).citations;
    },
    async audio(project, topic, sentence, turn, signal) {
      const response = await get(
        signal,
        project,
        "topics",
        topic,
        "sentences",
        sentence,
        "sessions",
        turn.session_id,
        "turns",
        turn.turn_id,
        "audio",
      );
      const clip = await response.blob();
      if (!clip.size || !clip.type.startsWith("audio/")) throw new Unavailable();
      return clip;
    },
  };
}
