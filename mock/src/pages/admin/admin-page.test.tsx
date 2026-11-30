import { screen, within } from "@testing-library/react";
import { renderApp } from "@/test/render.tsx";

test("a user cannot open the control plane", () => {
  const { router } = renderApp("/admin/membership", { signedInAs: "u-mina" });

  expect(router.state.location.pathname).toBe("/projects");
});

test("admin adds a member and the project appears for them", async () => {
  const { user, router } = renderApp("/admin/membership", { signedInAs: "u-admin" });

  await user.click(screen.getByRole("button", { name: /Vendor review/ }));
  await user.selectOptions(screen.getByLabelText("Add member"), "u-mina");
  await user.click(screen.getByRole("button", { name: "Add" }));

  const members = screen.getByRole("list", { name: "Members" });
  expect(within(members).getByText("Mina Kapoor")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Sign out" }));
  await user.type(screen.getByLabelText("Id"), "mina");
  await user.type(screen.getByLabelText("Password"), "mina");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  await router.navigate("/projects");

  const nav = screen.getByRole("navigation", { name: "Projects" });
  expect(within(nav).getByRole("link", { name: /Vendor review/ })).toBeInTheDocument();
});

test("admin removes a member", async () => {
  const { user } = renderApp("/admin/membership", { signedInAs: "u-admin" });

  const members = screen.getByRole("list", { name: "Members" });
  await user.click(within(members).getByRole("button", { name: "Remove Joel Varga" }));

  expect(within(members).queryByText("Joel Varga")).not.toBeInTheDocument();
});

test("admin creates a project and it is selected", async () => {
  const { user } = renderApp("/admin/membership", { signedInAs: "u-admin" });

  await user.type(screen.getByLabelText("New project name"), "Tenant forum");
  await user.click(screen.getByRole("button", { name: "Create project" }));

  expect(screen.getByRole("heading", { name: "Tenant forum" })).toBeInTheDocument();
});

test("admin adds a tag to a project", async () => {
  const { user } = renderApp("/admin/membership", { signedInAs: "u-admin" });

  await user.type(screen.getByLabelText("New tag"), "Pilot");
  await user.click(screen.getByRole("button", { name: "Add tag" }));

  const tags = screen.getByRole("list", { name: "Tags" });
  expect(within(tags).getByText("Pilot")).toBeInTheDocument();
});

test.each([
  ["0", "must be a whole number of days from 1 to 3650"],
  ["", "must be a whole number of days from 1 to 3650"],
  ["4000", "must be a whole number of days from 1 to 3650"],
  ["2.5", "must be a whole number of days from 1 to 3650"],
])("recording retention %j is rejected", async (value, message) => {
  const { user } = renderApp("/admin/capture", { signedInAs: "u-admin" });

  const field = screen.getByLabelText("Recording retention (days)");
  await user.clear(field);
  if (value) {
    await user.type(field, value);
  }
  await user.click(screen.getByRole("button", { name: "Save" }));

  expect(screen.getByText(new RegExp(message))).toBeInTheDocument();
  expect(screen.queryByText("Settings saved.")).not.toBeInTheDocument();
});

test("capture settings save and stay saved across tabs", async () => {
  const { user } = renderApp("/admin/capture", { signedInAs: "u-admin" });
  const save = screen.getByRole("button", { name: "Save" });
  expect(save).toBeDisabled();

  await user.selectOptions(screen.getByLabelText("Language"), "nl");
  await user.selectOptions(screen.getByLabelText("Recording location"), "us-east");
  const lifetime = screen.getByLabelText("Published event lifetime (days)");
  await user.clear(lifetime);
  await user.type(lifetime, "14");
  await user.click(save);

  expect(screen.getByText("Settings saved.")).toBeInTheDocument();

  await user.click(screen.getByRole("link", { name: "Sensemaker tools" }));
  await user.click(screen.getByRole("link", { name: "Capture and retention" }));
  expect(screen.getByLabelText("Language")).toHaveValue("nl");
  expect(screen.getByLabelText("Recording location")).toHaveValue("us-east");
  expect(screen.getByLabelText("Published event lifetime (days)")).toHaveValue(14);
});

test("project retrieval cannot be turned off", () => {
  renderApp("/admin/tools", { signedInAs: "u-admin" });

  const retrieval = screen.getByRole("switch", { name: "Project retrieval" });
  expect(retrieval).toBeChecked();
  expect(retrieval).toBeDisabled();
});

test("admin enables a tool slot and saves", async () => {
  const { user } = renderApp("/admin/tools", { signedInAs: "u-admin" });

  const mail = screen.getByRole("switch", { name: "Mail" });
  expect(mail).not.toBeChecked();
  await user.click(mail);
  await user.click(screen.getByRole("button", { name: "Save" }));

  expect(screen.getByText("Settings saved.")).toBeInTheDocument();
  expect(screen.getByRole("switch", { name: "Mail" })).toBeChecked();
});
