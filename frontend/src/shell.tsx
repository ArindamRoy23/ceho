import { Layers, UserRound } from "lucide-react";
import { useState } from "react";
import { Link, Navigate, Outlet, useNavigate } from "react-router";
import { useCredential } from "@/auth/credential-context.tsx";
import { Button } from "@/components/ui/button.tsx";

export function RequireAuth() {
  const { credential } = useCredential();
  if (!credential) {
    return <Navigate to="/login" replace />;
  }
  return <AppShell />;
}

function AppShell() {
  const { credential, setCredential } = useCredential();
  const navigate = useNavigate();
  const [accountOpen, setAccountOpen] = useState(false);

  function logOut() {
    setCredential(null);
    navigate("/login", { replace: true });
  }

  return (
    <div className="min-h-svh">
      <header className="border-b border-border bg-white">
        <div className="mx-auto flex min-h-[68px] max-w-6xl flex-wrap items-center justify-between gap-3 px-5 py-3 sm:px-8">
          <Link to="/" className="flex items-center gap-2 text-[23px] font-bold tracking-tight">
            <Layers size={26} strokeWidth={2.5} className="text-primary" aria-hidden="true" />
            CEHO
          </Link>
          <div className="flex items-center gap-3 text-sm">
            <Link to="/delibero" className="rounded-full border border-[#ccdbff] bg-secondary px-4 py-2 font-semibold text-primary hover:bg-[#dce7ff]">
              Delibero
            </Link>
            <div
              className="relative"
              onBlur={(event) => {
                if (!event.currentTarget.contains(event.relatedTarget)) setAccountOpen(false);
              }}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  setAccountOpen(false);
                  event.currentTarget.querySelector("button")?.focus();
                }
              }}
            >
              <button
                type="button"
                aria-label="Account menu"
                aria-expanded={accountOpen}
                className="flex h-10 w-10 cursor-pointer items-center justify-center rounded-full bg-secondary text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                onClick={() => setAccountOpen(!accountOpen)}
              >
                <UserRound size={19} aria-hidden="true" />
              </button>
              {accountOpen && (
                <div className="absolute right-0 z-10 mt-2 w-48 rounded-lg border border-border bg-white p-2 shadow-lg">
                  <p className="px-3 py-2 text-sm text-muted-foreground">User {credential?.user_id}</p>
                  <Button className="w-full justify-start" type="button" variant="ghost" onClick={logOut}>
                    Log out
                  </Button>
                </div>
              )}
            </div>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-5xl px-5 py-10 sm:px-8 sm:py-16">
        <Outlet />
      </main>
    </div>
  );
}
