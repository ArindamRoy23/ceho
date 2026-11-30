import { type FormEvent, useState } from "react";
import { Navigate, useNavigate } from "react-router";
import { useAuth } from "@/auth/auth.tsx";
import { Button, Logo, Notice, TextField } from "@/ui/index.ts";

export function LoginPage() {
  const { account, signIn } = useAuth();
  const navigate = useNavigate();
  const [login, setLogin] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);

  if (account) {
    return <Navigate to="/projects" replace />;
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (signIn(login, password)) {
      navigate("/projects", { replace: true });
      return;
    }
    setError("That id and password do not match an account.");
  }

  return (
    <main className="grid min-h-svh place-items-center p-6">
      <div className="grid w-full max-w-sm gap-8">
        <Logo className="justify-self-center text-[2.0731rem]" />
        <form
          className="grid gap-5 border border-quiet bg-surface p-8"
          onSubmit={onSubmit}
          aria-labelledby="sign-in-title"
        >
          <h1 id="sign-in-title" className="text-[1.555rem]">
            Sign in
          </h1>
          <TextField
            label="Id"
            name="login"
            autoComplete="username"
            value={login}
            onChange={(event) => {
              setLogin(event.target.value);
            }}
            required
          />
          <TextField
            label="Password"
            name="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => {
              setPassword(event.target.value);
            }}
            required
          />
          {error ? <Notice tone="danger">{error}</Notice> : null}
          <Button type="submit" variant="primary">
            Sign in
          </Button>
        </form>
        <div className="grid gap-1 text-center text-sm text-muted">
          <p>Mock accounts, nothing is saved.</p>
          <p>
            Admin <code className="text-ink">admin / admin</code> · User{" "}
            <code className="text-ink">mina / mina</code> or <code className="text-ink">joel / joel</code>
          </p>
        </div>
      </div>
    </main>
  );
}
