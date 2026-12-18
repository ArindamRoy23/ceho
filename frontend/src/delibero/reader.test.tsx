import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { writeCredential } from "@/auth/credential.ts";
import { CredentialProvider } from "@/auth/credential-provider.tsx";
import { appRoutes } from "@/routes.tsx";

const root = "/api/delibero/projects";
const topics = root + "/west%20side/topics";
const report = topics + "/garden";
const sentence = report + "/sentences/s2";
const sources = sentence + "/citations";
const at = "2026-12-09T13:25:00Z";
const turn = {
  session_id: "7",
  turn_id: "8",
  speaker_id: "1",
  quote: "Plant two trees.",
  start_at: at,
  end_at: "2026-12-09T13:25:04Z",
  audio_available: true,
};
const documentData = {
  head: "b1",
  blocks: { b1: { prev: null, next: null, sentence_head: "s2" } },
  sentences: {
    s1: { block_id: "b1", prev: "s2", next: null, markdown: "Work starts in June.", citations: [] },
    s2: {
      block_id: "b1",
      prev: null,
      next: "s1",
      markdown: "{@speaker:1} suggested **trees**.",
      citations: [
        { kind: "session_memory", id: "m1" },
        { kind: "session_memory", id: "m2" },
      ],
    },
  },
};
const garden = { topic_id: "garden", subject: "Community garden", updated_at: at };
const responses: Record<string, unknown> = {
  [root]: {
    projects: [
      { project_id: "west side", name: "West Side" },
      { project_id: "east", name: "East" },
    ],
  },
  [topics]: { topics: [garden, { topic_id: "park", subject: "City park", updated_at: at }] },
  [root + "/east/topics"]: { topics: [] },
  [report]: { ...garden, document: documentData, behind: true, speaker_names: { "1": "Ruth" } },
  [topics + "/park"]: {
    topic_id: "park",
    subject: "City park",
    behind: false,
    speaker_names: {},
    document: { head: null, blocks: {}, sentences: {} },
  },
  [sources]: {
    citations: [
      {
        id: "m1",
        memory: "Two trees were proposed.",
        turns: [
          turn,
          {
            ...turn,
            turn_id: "9",
            speaker_id: "2",
            quote: "And water them.",
            audio_available: false,
          },
        ],
      },
      { id: "m2", memory: null, turns: [] },
    ],
  },
};
const get = vi.fn(async (path: string, _options?: RequestInit) => {
  if (path.endsWith("/audio"))
    return new Response("clip", { headers: { "Content-Type": "audio/mpeg" } });
  return Object.hasOwn(responses, path)
    ? Response.json(responses[path])
    : new Response(null, { status: 404 });
});

function visit(path = "/delibero") {
  const router = createMemoryRouter(appRoutes(), { initialEntries: [path] });
  render(
    <CredentialProvider>
      <RouterProvider router={router} />
    </CredentialProvider>,
  );
  return userEvent.setup();
}

beforeEach(() => {
  writeCredential({
    credential: "demo-token",
    expires_at: "2099-01-01T00:00:00Z",
    user_id: 1,
    tenant_id: 1,
  });
  vi.stubGlobal("fetch", get);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  get.mockClear();
});

test("topics require a login before loading project data", async () => {
  sessionStorage.clear();
  visit();
  expect(await screen.findByLabelText("Email")).toBeInTheDocument();
  expect(get).not.toHaveBeenCalled();
});

test("reads linked sentences in order, searches topics and clears the previous project", async () => {
  const user = visit();
  const article = await screen.findByRole("article");
  expect(article).toHaveTextContent(/Ruth suggested trees.*Work starts in June/);
  expect(article).toHaveTextContent(/behind/i);
  expect(get).toHaveBeenCalledTimes(3);
  await user.type(screen.getByRole("searchbox"), "PARK");
  expect(screen.queryByRole("button", { name: /Community garden/ })).toBeNull();
  await user.click(screen.getByRole("button", { name: /City park/ }));
  expect(await screen.findByText(/no sentences/i)).toBeVisible();
  await user.selectOptions(screen.getByRole("combobox", { name: "Project" }), "east");
  expect(await screen.findByText(/no topics/i)).toBeVisible();
  expect(screen.queryByRole("article")).toBeNull();
});

test("hover resolves every memory and turn and plays authorized audio via Delibero only", async () => {
  const revoke = vi.fn();
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = () => "blob:clip";
      static revokeObjectURL = revoke;
    },
  );
  const user = visit();
  await user.hover(await screen.findByRole("button", { name: /Ruth suggested/ }));
  const popup = within(await screen.findByRole("dialog"));
  expect(await popup.findByText("Two trees were proposed.")).toBeVisible();
  expect(popup.getByText(/Plant two trees/)).toBeVisible();
  expect(popup.getByText(/And water them/)).toBeVisible();
  expect(popup.getByText(/unnamed speaker/i)).toBeVisible();
  expect(popup.getByText(/citation unavailable/i)).toBeVisible();
  expect(popup.getByText(/audio unavailable/i)).toBeVisible();
  await user.click(popup.getByRole("button", { name: /play audio/i }));
  const audio = await popup.findByLabelText(/audio clip/i);
  expect(audio).toHaveAttribute("src", "blob:clip");
  expect(get.mock.calls.map(([path]) => path)).toEqual([
    root,
    topics,
    report,
    sources,
    sentence + "/sessions/7/turns/8/audio",
  ]);
  for (const [, options] of get.mock.calls) {
    expect(new Headers(options?.headers).get("authorization")).toBe("Bearer demo-token");
    expect(options?.redirect).toBe("error");
  }
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(revoke).toHaveBeenCalledWith("blob:clip");
});

test("focus explains an uncited sentence without a request", async () => {
  visit();
  const text = await screen.findByRole("button", { name: /Work starts/ });
  act(() => text.focus());
  expect(await screen.findByText(/no citations/i)).toBeVisible();
  expect(get).toHaveBeenCalledTimes(3);
});

test("tap opens citations and a failed lookup can be retried", async () => {
  const user = visit();
  const text = await screen.findByRole("button", { name: /Ruth suggested/ });
  get.mockRejectedValueOnce(new Error("timeout"));
  await user.pointer({ keys: "[TouchA]", target: text });
  expect(await screen.findByRole("alert")).toBeVisible();
  await user.click(screen.getByRole("button", { name: /try again/i }));
  expect(await screen.findByText("Two trees were proposed.")).toBeVisible();
});

test("a cyclic document fails safely", async () => {
  const broken = structuredClone(documentData);
  Object.assign(broken.sentences.s1, { next: "s2" });
  get
    .mockResolvedValueOnce(Response.json(responses[root]))
    .mockResolvedValueOnce(Response.json(responses[topics]))
    .mockResolvedValueOnce(
      Response.json({ ...garden, document: broken, behind: false, speaker_names: {} }),
    );
  visit();
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByRole("article")).toBeNull();
});

test("the sample reader works without a credential or service", async () => {
  sessionStorage.clear();
  const user = visit("/delibero/demo");
  const article = await screen.findByRole("article");
  await user.hover(within(article).getAllByRole("button")[0]);
  expect(await screen.findByText("Session memory")).toBeVisible();
  expect(get).not.toHaveBeenCalled();
});

test("a denied report cannot leave the previous topic or its quotes on screen", async () => {
  const user = visit();
  await user.click(await screen.findByRole("button", { name: /Ruth suggested/ }));
  expect(await screen.findByText("Two trees were proposed.")).toBeVisible();
  get.mockResolvedValueOnce(Response.json(responses[report], { status: 404 }));
  await user.click(screen.getByRole("button", { name: /City park/ }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Content unavailable");
  expect(screen.queryByRole("article")).toBeNull();
  expect(screen.queryByText("Two trees were proposed.")).toBeNull();
});

test("an expired Delibero login clears the reader and asks for sign-in", async () => {
  get.mockResolvedValueOnce(new Response(null, { status: 401 }));
  visit();
  expect(await screen.findByLabelText("Email")).toBeVisible();
  expect(screen.queryByRole("article")).toBeNull();
});

test("a failed clip leaves the transcript and memory readable", async () => {
  const user = visit();
  await user.click(await screen.findByRole("button", { name: /Ruth suggested/ }));
  const play = await screen.findByRole("button", { name: /play audio/i });
  get.mockResolvedValueOnce(new Response("bad clip", { headers: { "Content-Type": "text/html" } }));
  await user.click(play);
  expect(await screen.findByRole("alert")).toHaveTextContent(/audio unavailable/i);
  expect(screen.getByText("Two trees were proposed.")).toBeVisible();
  expect(screen.getByText(/Plant two trees/)).toBeVisible();
});

test("a changing report cannot attach another sentence's evidence", async () => {
  const user = visit();
  const text = await screen.findByRole("button", { name: /Ruth suggested/ });
  get.mockResolvedValueOnce(
    Response.json({ citations: [{ id: "unrelated", memory: "Other report", turns: [turn] }] }),
  );
  await user.hover(text);
  expect(await screen.findAllByText("Citation unavailable.")).toHaveLength(2);
  expect(screen.queryByText("Other report")).toBeNull();
});

test("anonymous demo sentences have distinct reference numbers in reading order", async () => {
  visit("/delibero/demo");
  const sentences = within(await screen.findByRole("article")).getAllByRole("button");
  expect(sentences[0]).toHaveTextContent(/1$/);
  expect(sentences[1]).toHaveTextContent(/2$/);
});

test("direct Topics sign-in stays on Delibero and opens the authenticated report", async () => {
  sessionStorage.clear();
  get.mockResolvedValueOnce(
    Response.json({
      credential: "issued",
      expires_at: "2099-01-01T00:00:00Z",
      user_id: 7,
      tenant_id: 1,
    }),
  );
  const user = visit();
  await user.type(await screen.findByLabelText("Email"), "test@example.org");
  await user.type(screen.getByLabelText("Password"), "demo-password");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  expect(get.mock.calls[0][0]).toBe("/api/delibero/login");
  expect(get.mock.calls[0][1]?.method).toBe("POST");
  expect(get.mock.calls[0][1]?.redirect).toBe("error");
  expect(await screen.findByRole("article")).toHaveTextContent("Ruth suggested trees");
});
