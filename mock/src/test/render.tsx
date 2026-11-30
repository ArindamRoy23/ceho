import { render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { AuthProvider, SIGNED_IN_KEY } from "@/auth/auth.tsx";
import { StoreProvider } from "@/data/store.tsx";
import { appRoutes } from "@/routes.tsx";

export function renderApp(path: string, options: { signedInAs?: string } = {}) {
  if (options.signedInAs) {
    sessionStorage.setItem(SIGNED_IN_KEY, options.signedInAs);
  }
  const router = createMemoryRouter(appRoutes(), { initialEntries: [path] });
  const user = userEvent.setup();
  render(
    <StoreProvider>
      <AuthProvider>
        <RouterProvider router={router} />
      </AuthProvider>
    </StoreProvider>,
  );
  return { router, user };
}
