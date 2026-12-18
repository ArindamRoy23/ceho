import type { TopicService } from "./service";

const topics = [
  {
    topic_id: "access",
    subject: "Park access and circulation",
    updated_at: "2026-12-16T15:30:00Z",
  },
  {
    topic_id: "planting",
    subject: "Planting and biodiversity",
    updated_at: "2026-12-14T15:30:00Z",
  },
  { topic_id: "lighting", subject: "Evening lighting", updated_at: "2026-12-12T15:30:00Z" },
  { topic_id: "events", subject: "Community events", updated_at: "2026-12-10T15:30:00Z" },
  { topic_id: "budget", subject: "Budget and phasing", updated_at: "2026-12-08T15:30:00Z" },
];

const names = { mina: "Mina Patel", joel: "Joel Chen", iris: "Iris Bell" };
type Note = { markdown: string; speaker: keyof typeof names; memory: string; quote: string };
const notes: Record<string, Note[][]> = {
  access: [
    [
      {
        markdown:
          "The team agreed to open the **east gate** first, giving visitors a direct route from the tram stop.",
        speaker: "mina",
        memory:
          "Mina recommended opening the east gate first to connect the park to public transport.",
        quote: "Let’s open the east gate first. People can walk straight in from the tram stop.",
      },
      {
        markdown:
          "The riverside entrance will stay closed until the flood barrier has passed inspection.",
        speaker: "joel",
        memory: "Access from the river depends on the flood barrier inspection.",
        quote: "We can’t open the riverside gate until the inspector signs off on that barrier.",
      },
    ],
    [
      {
        markdown: "## Walking and cycling routes",
        speaker: "iris",
        memory: "The group reviewed how cyclists and pedestrians will share the site.",
        quote: "Can we look at the walking and cycling routes together?",
      },
      {
        markdown: "{@speaker:iris} proposed moving the cycle route to the outer edge of the park.",
        speaker: "iris",
        memory: "Iris proposed a perimeter route for bicycles.",
        quote: "I’d keep bikes on the outside path, along the fence.",
      },
      {
        markdown:
          "This would leave the central path clear for pedestrians and reduce conflicts near the playground.",
        speaker: "iris",
        memory: "The center path would be reserved for people on foot.",
        quote:
          "That leaves the middle for walkers. We won’t have bikes crossing right by the swings.",
      },
    ],
    [
      {
        markdown: "## Step-free access",
        speaker: "mina",
        memory: "The team discussed a step-free route through the park.",
        quote: "How do we make the whole walk step-free?",
      },
      {
        markdown:
          "The east gate and the café will be connected by a level path with seating every 50 metres.",
        speaker: "joel",
        memory: "Joel confirmed a level route with regular rest points.",
        quote: "It’s level all the way to the café. We can put a bench in every fifty metres.",
      },
      {
        markdown:
          "{@speaker:mina} will walk the route with the access group before the plans are finalised.",
        speaker: "mina",
        memory: "Mina will coordinate a site visit.",
        quote: "I’ll bring the access group along for a walk before we sign off.",
      },
    ],
  ],
  planting: [
    [
      {
        markdown: "The planting plan favours native grasses and wildflowers along the riverbank.",
        speaker: "iris",
        memory: "Iris favoured native species near the water.",
        quote: "I’d like native grasses and wildflowers all along the bank.",
      },
      {
        markdown: "The mature willows will be retained for shade.",
        speaker: "joel",
        memory: "Existing shade trees are part of the plan.",
        quote: "We should keep the willows. They give us shade right from day one.",
      },
    ],
  ],
  lighting: [
    [
      {
        markdown: "Low lights will mark the main path after dusk.",
        speaker: "mina",
        memory: "Mina suggested low path lighting.",
        quote: "Small lights along the main path will be enough after sunset.",
      },
      {
        markdown: "The riverbank will remain dark to protect the bat colony.",
        speaker: "iris",
        memory: "Iris raised concerns about bat habitat.",
        quote: "Keep the lights away from the water. The bats feed there.",
      },
    ],
  ],
  events: [
    [
      {
        markdown: "A Sunday market is planned for the opening weekend.",
        speaker: "joel",
        memory: "The opening programme includes a market.",
        quote: "Let’s run the market on the Sunday we open.",
      },
      {
        markdown: "Local growers will have priority for stalls.",
        speaker: "mina",
        memory: "Mina recommended reserving space for nearby farms.",
        quote: "Offer the stalls to local growers first.",
      },
    ],
  ],
  budget: [
    [
      {
        markdown: "The first phase covers paths, entrances and drainage.",
        speaker: "joel",
        memory: "Joel listed the funded improvements.",
        quote: "We have the funds for the paths, gates and drainage.",
      },
      {
        markdown: "The pavilion will need separate funding.",
        speaker: "joel",
        memory: "The pavilion falls outside the current budget.",
        quote: "We’ll need another grant for the pavilion.",
      },
    ],
  ],
};

export const sample: TopicService = {
  async projects() {
    return [{ project_id: "riverside", name: "Riverside Park" }];
  },
  async topics() {
    return topics;
  },
  async report(_, topic) {
    return {
      names,
      subject: topics.find((t) => t.topic_id === topic)!.subject,
      behind: topic === "budget",
      blocks: notes[topic].map((group, i) => ({
        id: String(i),
        sentences: group.map(({ markdown }, j) => {
          const id = i + "-" + j;
          return { id, markdown, citations: [id] };
        }),
      })),
    };
  },
  async citations(_, topic, id) {
    const [block, sentence] = id.split("-").map(Number);
    const note = notes[topic][block][sentence];
    const day = topics.find((t) => t.topic_id === topic)!.updated_at.slice(0, 10);
    const time = day + "T10:" + (12 + block * 5 + sentence);
    return [
      {
        id,
        memory: note.memory,
        turns: [
          {
            session_id: "17",
            turn_id: id,
            speaker_id: note.speaker,
            quote: note.quote,
            start_at: time + ":00Z",
            end_at: time + ":06Z",
            audio_available: topic === "access" && id === "0-0",
          },
        ],
      },
    ];
  },
  async audio(_, __, ___, turn, signal) {
    if (!turn.audio_available) throw new Error("Missing clip");
    const response = await fetch("/delibero/east-gate.mp3", { signal });
    return response.blob();
  },
};
