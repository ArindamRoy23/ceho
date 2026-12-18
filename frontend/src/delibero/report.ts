import { z } from "zod";

export const id = z
  .string()
  .trim()
  .min(1)
  .refine((value) => ![".", ".."].includes(value));
const link = z.object({ prev: id.nullable(), next: id.nullable() });
const sentence = link.extend({
  block_id: id,
  markdown: z.string().trim().min(1),
  citations: z.array(z.object({ kind: z.literal("session_memory"), id })),
});

const payload = z.object({
  topic_id: id,
  subject: z.string(),
  behind: z.boolean(),
  speaker_names: z.record(id, z.string()),
  document: z.object({
    head: id.nullable(),
    blocks: z.record(id, link.extend({ sentence_head: id })),
    sentences: z.record(id, sentence),
  }),
});

export type Sentence = { id: string; markdown: string; citations: string[] };
export type Report = ReturnType<typeof readReport>;

export function speakerName(names: Record<string, string>, speaker: string) {
  return (Object.hasOwn(names, speaker) && names[speaker]) || "Unnamed speaker";
}

// JSON object order is unrelated to report order. Reject cycles and broken links.
function* walk<T extends z.infer<typeof link>>(
  nodes: Record<string, T>,
  head: string | null,
  seen: Set<string>,
): Generator<[string, T]> {
  let previous = null;
  let current = head;
  while (current !== null) {
    const node = nodes[current];
    if (!Object.hasOwn(nodes, current) || seen.has(current) || node.prev !== previous) {
      throw new Error("Invalid report chain");
    }
    seen.add(current);
    yield [current, node];
    previous = current;
    current = node.next;
  }
}

export function readReport(data: unknown, topicId: string) {
  const { document, topic_id, subject, behind, speaker_names } = payload.parse(data);
  if (topic_id !== topicId) throw new Error("Unexpected topic");
  const seenBlocks = new Set<string>();
  const seenSentences = new Set<string>();
  const blocks = [];
  for (const [blockId, block] of walk(document.blocks, document.head, seenBlocks)) {
    const sentences: Sentence[] = [];
    for (const [id, node] of walk(document.sentences, block.sentence_head, seenSentences)) {
      if (node.block_id !== blockId) throw new Error("Unexpected sentence");
      sentences.push({ id, markdown: node.markdown, citations: node.citations.map((c) => c.id) });
    }
    blocks.push({ id: blockId, sentences });
  }
  if (
    seenBlocks.size !== Object.keys(document.blocks).length ||
    seenSentences.size !== Object.keys(document.sentences).length
  ) {
    throw new Error("Incomplete report");
  }
  return { subject, behind, names: speaker_names, blocks };
}

export function citationNumbers(report: Report) {
  const numbers = new Map<string, number>();
  for (const block of report.blocks) {
    for (const id of block.sentences.flatMap((sentence) => sentence.citations)) {
      if (!numbers.has(id)) numbers.set(id, numbers.size + 1);
    }
  }
  return numbers;
}
