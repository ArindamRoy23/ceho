import { screen, within } from "@testing-library/react";
import { renderApp } from "@/test/render.tsx";

function sessionList() {
  return screen.getByRole("list", { name: "Sessions" });
}

test("user sees only the projects they belong to", () => {
  renderApp("/projects", { signedInAs: "u-mina" });

  const nav = screen.getByRole("navigation", { name: "Projects" });
  expect(within(nav).getByRole("link", { name: /Riverside housing/ })).toBeInTheDocument();
  expect(within(nav).queryByRole("link", { name: /Vendor review/ })).not.toBeInTheDocument();
});

test("user cannot open a project they are not a member of", () => {
  const { router } = renderApp("/projects/p-vendor", { signedInAs: "u-mina" });

  expect(router.state.location.pathname).toBe("/projects");
});

test("admin sees every project in the tenant", () => {
  renderApp("/projects", { signedInAs: "u-admin" });

  const nav = screen.getByRole("navigation", { name: "Projects" });
  expect(within(nav).getByRole("link", { name: /Vendor review/ })).toBeInTheDocument();
});

test("a tag filters the session list and clearing restores it", async () => {
  const { user } = renderApp("/projects/p-riverside", { signedInAs: "u-mina" });
  expect(within(sessionList()).getAllByRole("listitem")).toHaveLength(5);

  await user.click(screen.getByRole("button", { name: "Council" }));

  const rows = within(sessionList()).getAllByRole("listitem");
  expect(rows).toHaveLength(1);
  expect(rows[0]).toHaveTextContent("Council liaison briefing");

  await user.click(screen.getByRole("button", { name: "Clear filters" }));
  expect(within(sessionList()).getAllByRole("listitem")).toHaveLength(5);
});

test("a filter that matches nothing shows an empty state", async () => {
  const { user } = renderApp("/projects/p-clinic", { signedInAs: "u-mina" });

  await user.click(screen.getByRole("button", { name: "Callback" }));

  expect(screen.queryByRole("list", { name: "Sessions" })).not.toBeInTheDocument();
  expect(screen.getByText("No sessions match these tags")).toBeInTheDocument();
});

test("selecting two tags shows sessions carrying either", async () => {
  const { user } = renderApp("/projects/p-clinic", { signedInAs: "u-mina" });

  await user.click(screen.getByRole("button", { name: "Intake" }));
  expect(within(sessionList()).getAllByRole("listitem")).toHaveLength(1);

  await user.click(screen.getByRole("button", { name: "Triage" }));
  expect(within(sessionList()).getAllByRole("listitem")).toHaveLength(2);
});

test("a project with no sessions says so", () => {
  renderApp("/projects/p-offsite", { signedInAs: "u-mina" });

  expect(screen.getByText("No sessions yet")).toBeInTheDocument();
});

test("user controls only the sessions they started", () => {
  renderApp("/projects/p-riverside", { signedInAs: "u-mina" });

  const own = screen.getByRole("listitem", { name: "North ward residents evening" });
  expect(within(own).getByRole("button", { name: "Pause" })).toBeInTheDocument();

  const other = screen.getByRole("listitem", { name: "Council liaison briefing" });
  expect(within(other).queryByRole("button", { name: /Delete/ })).not.toBeInTheDocument();
});

test("admin controls any session in the tenant", () => {
  renderApp("/projects/p-riverside", { signedInAs: "u-admin" });

  const other = screen.getByRole("listitem", { name: "Council liaison briefing" });
  expect(within(other).getByRole("button", { name: "Delete" })).toBeInTheDocument();
});

test("pause, play, and stop move a session through its states", async () => {
  const { user } = renderApp("/projects/p-riverside", { signedInAs: "u-mina" });
  const row = () => screen.getByRole("listitem", { name: "North ward residents evening" });

  await user.click(within(row()).getByRole("button", { name: "Pause" }));
  expect(row()).toHaveTextContent("Paused");

  await user.click(within(row()).getByRole("button", { name: "Play" }));
  expect(row()).toHaveTextContent("Recording");

  await user.click(within(row()).getByRole("button", { name: "Stop" }));
  expect(row()).toHaveTextContent("Ended");
  expect(within(row()).queryByRole("button", { name: "Play" })).not.toBeInTheDocument();
});

test("discard drops the take from the list", async () => {
  const { user } = renderApp("/projects/p-riverside", { signedInAs: "u-mina" });
  const row = screen.getByRole("listitem", { name: "South ward drop-in" });

  await user.click(within(row).getByRole("button", { name: "Discard" }));
  await user.click(
    within(screen.getByRole("dialog")).getByRole("button", { name: "Discard take" }),
  );

  expect(
    screen.queryByRole("listitem", { name: "South ward drop-in" }),
  ).not.toBeInTheDocument();
});

test("a new session needs consent before capture starts", async () => {
  const { user } = renderApp("/projects/p-offsite", { signedInAs: "u-mina" });

  await user.click(screen.getByRole("button", { name: "New session" }));
  const dialog = screen.getByRole("dialog");
  await user.type(within(dialog).getByLabelText("Session name"), "Opening circle");
  const start = within(dialog).getByRole("button", { name: "Start recording" });
  expect(start).toBeDisabled();

  await user.click(within(dialog).getByRole("checkbox"));
  await user.click(start);

  const row = screen.getByRole("listitem", { name: "Opening circle" });
  expect(row).toHaveTextContent("Recording");
});
