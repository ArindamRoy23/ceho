import { Layers } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link, Navigate } from "react-router";
import { login } from "@/api/client.ts";
import { useCredential } from "@/auth/credential-context.tsx";
import { FormField } from "@/components/form-field.tsx";
import { Button } from "@/components/ui/button.tsx";
import { Card, CardContent, CardHeader } from "@/components/ui/card.tsx";

export function LoginPage() {
  const { credential } = useCredential();
  if (credential) return <Navigate to="/" replace />;
  return <SignInForm authenticate={login} />;
}

export function SignInForm({ authenticate }: { authenticate: typeof login }) {
  const { setCredential } = useCredential();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const issued = await authenticate(email, password);
      setCredential(issued);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "login failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto flex min-h-svh max-w-md flex-col justify-center px-5 py-12">
      <div className="mb-8 flex items-center gap-2 text-[23px] font-bold tracking-tight">
        <Layers size={26} strokeWidth={2.5} className="text-primary" aria-hidden="true" />
        CEHO
      </div>
      <Card>
        <CardHeader>
          <p className="text-xs font-bold uppercase tracking-[0.13em] text-primary">Welcome</p>
          <h1 className="mt-2 text-3xl font-semibold tracking-tight">Sign in</h1>
          <p className="mt-2 text-sm text-muted-foreground">Sign in to join your conversations.</p>
        </CardHeader>
        <CardContent>
          <form className="grid gap-4" onSubmit={onSubmit}>
            <FormField
              id="email"
              label="Email"
              type="email"
              autoComplete="username"
              value={email}
              onChange={(event) => {
                setEmail(event.target.value);
              }}
              required
            />
            <FormField
              id="password"
              label="Password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => {
                setPassword(event.target.value);
              }}
              required
            />
            {error ? <p role="alert">{error}</p> : null}
            <Button type="submit" disabled={busy}>
              Sign in
            </Button>
          </form>
        </CardContent>
      </Card>
      <Link className="mt-6 text-center text-sm font-medium text-primary hover:underline underline-offset-4" to="/delibero/demo">
        Explore sample Delibero topics
      </Link>
    </main>
  );
}
