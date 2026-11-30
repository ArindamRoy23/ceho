import { Outlet } from "react-router";
import { PageHeader, TabNav } from "@/ui/index.ts";

export function AdminPage() {
  return (
    <>
      <PageHeader
        title="Control plane"
        description="Tenant settings for hot capture, and which Sensemaker tools this client may use."
      >
        <TabNav
          label="Control plane sections"
          items={[
            { to: "/admin/membership", label: "Projects and membership" },
            { to: "/admin/capture", label: "Capture and retention" },
            { to: "/admin/tools", label: "Sensemaker tools" },
          ]}
        />
      </PageHeader>
      <Outlet />
    </>
  );
}
