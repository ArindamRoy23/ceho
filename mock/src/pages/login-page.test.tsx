import { screen } from "@testing-library/react";
import { renderApp } from "@/test/render.tsx";

test("signed out visitor is sent to the login form", async () => {
  const { router } = renderApp("/projects");

  expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  expect(router.state.location.pathname).toBe("/login");
});

test("wrong password shows an error and stays on login", async () => {
  const { user, router } = renderApp("/login");

  await user.type(screen.getByLabelText("Id"), "mina");
  await user.type(screen.getByLabelText("Password"), "nope");
  await user.click(screen.getByRole("button", { name: "Sign in" }));

  expect(screen.getByRole("alert")).toHaveTextContent("id and password do not match");
  expect(router.state.location.pathname).toBe("/login");
});

test("user sign in lands on projects without the control plane", async () => {
  const { user, router } = renderApp("/login");

  await user.type(screen.getByLabelText("Id"), "mina");
  await user.type(screen.getByLabelText("Password"), "mina");
  await user.click(screen.getByRole("button", { name: "Sign in" }));

  expect(router.state.location.pathname).toMatch(/^\/projects/);
  expect(screen.queryByRole("link", { name: "Control plane" })).not.toBeInTheDocument();
});

test("admin sign in on the same form shows the control plane", async () => {
  const { user } = renderApp("/login");

  await user.type(screen.getByLabelText("Id"), "admin");
  await user.type(screen.getByLabelText("Password"), "admin");
  await user.click(screen.getByRole("button", { name: "Sign in" }));

  expect(screen.getByRole("link", { name: "Control plane" })).toBeInTheDocument();
});

test("sign out returns to login", async () => {
  const { user, router } = renderApp("/projects", { signedInAs: "u-mina" });

  await user.click(screen.getByRole("button", { name: "Sign out" }));

  expect(router.state.location.pathname).toBe("/login");
});
