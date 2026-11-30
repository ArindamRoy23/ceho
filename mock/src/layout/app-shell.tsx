import { Link, NavLink, Outlet, useNavigate } from "react-router";
import { useAuth, useSignedInAccount } from "@/auth/auth.tsx";
import { cn } from "@/lib/cn.ts";
import { Avatar, Button, Logo } from "@/ui/index.ts";

function TopLink({ to, children }: { to: string; children: string }) {
  return (
    <NavLink
      to={to}
      className={({ isActive }) =>
        cn(
          "border-b-2 py-1 transition-colors",
          isActive ? "border-action text-action" : "border-transparent text-muted hover:text-ink",
        )
      }
    >
      {children}
    </NavLink>
  );
}

export function AppShell() {
  const account = useSignedInAccount();
  const { signOut } = useAuth();
  const navigate = useNavigate();

  return (
    <div className="flex min-h-svh flex-col">
      <header className="border-b border-quiet bg-surface">
        <div className="mx-auto flex h-16 max-w-7xl items-center justify-between gap-6 px-6">
          <div className="flex items-center gap-8">
            <Link to="/projects" aria-label="CEHO home" className="text-lg">
              <Logo />
            </Link>
            <nav aria-label="Main" className="flex items-center gap-6">
              <TopLink to="/projects">Projects</TopLink>
              {account.role === "admin" ? <TopLink to="/admin">Control plane</TopLink> : null}
            </nav>
          </div>
          <div className="flex items-center gap-3">
            <Avatar name={account.name} />
            <div className="hidden text-sm leading-tight sm:grid">
              <span>{account.name}</span>
              <span className="text-muted">{account.role === "admin" ? "Admin" : "User"}</span>
            </div>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                signOut();
                navigate("/login", { replace: true });
              }}
            >
              Sign out
            </Button>
          </div>
        </div>
      </header>
      <div className="mx-auto w-full max-w-7xl flex-1 px-6 py-8">
        <Outlet />
      </div>
    </div>
  );
}
