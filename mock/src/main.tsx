import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router";
import { AuthProvider } from "@/auth/auth.tsx";
import { StoreProvider } from "@/data/store.tsx";
import { appRoutes } from "@/routes.tsx";
import "./index.css";

const root = document.getElementById("root");
if (!root) {
  throw new Error("root element is missing");
}

const router = createBrowserRouter(appRoutes());

createRoot(root).render(
  <StrictMode>
    <StoreProvider>
      <AuthProvider>
        <RouterProvider router={router} />
      </AuthProvider>
    </StoreProvider>
  </StrictMode>,
);
