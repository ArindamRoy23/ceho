import { Navigate, type RouteObject } from "react-router";
import { RequireAccount, RequireAdmin } from "@/auth/auth.tsx";
import { AppShell } from "@/layout/app-shell.tsx";
import { AdminPage } from "@/pages/admin/admin-page.tsx";
import { CaptureSettings } from "@/pages/admin/capture-settings.tsx";
import { MembershipSettings } from "@/pages/admin/membership-settings.tsx";
import { ToolSettings } from "@/pages/admin/tool-settings.tsx";
import { LoginPage } from "@/pages/login-page.tsx";
import { ProjectsPage } from "@/pages/projects-page.tsx";

export function appRoutes(): RouteObject[] {
  return [
    { path: "/login", element: <LoginPage /> },
    {
      element: <RequireAccount />,
      children: [
        {
          element: <AppShell />,
          children: [
            { path: "/", element: <Navigate to="/projects" replace /> },
            { path: "/projects", element: <ProjectsPage /> },
            { path: "/projects/:projectId", element: <ProjectsPage /> },
            {
              element: <RequireAdmin />,
              children: [
                {
                  path: "/admin",
                  element: <AdminPage />,
                  children: [
                    { index: true, element: <Navigate to="membership" replace /> },
                    { path: "membership", element: <MembershipSettings /> },
                    { path: "capture", element: <CaptureSettings /> },
                    { path: "tools", element: <ToolSettings /> },
                  ],
                },
              ],
            },
          ],
        },
      ],
    },
    { path: "*", element: <Navigate to="/" replace /> },
  ];
}
