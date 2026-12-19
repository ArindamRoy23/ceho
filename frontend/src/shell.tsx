import { Layers } from "lucide-react";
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
          <div className="flex items-center gap-2 text-sm sm:gap-4 text-muted-foreground">
            <Link to="/delibero" className="text-muted-foreground hover:text-primary">
              Delibero topics
            </Link>
            <span className="hidden sm:inline">User {credential?.user_id}</span>
            <Button type="button" variant="ghost" onClick={logOut}>
              Log out
            </Button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-5xl px-5 py-10 sm:px-8 sm:py-16">
        <Outlet />
      </main>
    </div>
  );
}
