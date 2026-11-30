import { createContext, type ReactNode, useContext, useMemo, useState } from "react";
import { Navigate, Outlet } from "react-router";
import { useStore } from "@/data/store.tsx";
import type { Account } from "@/data/types.ts";

export const SIGNED_IN_KEY = "ceho-mock.account";

type Auth = {
  account: Account | null;
  signIn: (login: string, password: string) => Account | null;
  signOut: () => void;
};

const AuthContext = createContext<Auth | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const { accounts } = useStore();
  const [accountId, setAccountId] = useState(() => sessionStorage.getItem(SIGNED_IN_KEY));

  const auth = useMemo<Auth>(() => {
    const account = accounts.find((candidate) => candidate.id === accountId) ?? null;
    return {
      account,
      signIn(login, password) {
        const match = accounts.find(
          (candidate) => candidate.login === login.trim() && candidate.password === password,
        );
        if (!match) {
          return null;
        }
        sessionStorage.setItem(SIGNED_IN_KEY, match.id);
        setAccountId(match.id);
        return match;
      },
      signOut() {
        sessionStorage.removeItem(SIGNED_IN_KEY);
        setAccountId(null);
      },
    };
  }, [accounts, accountId]);

  return <AuthContext.Provider value={auth}>{children}</AuthContext.Provider>;
}

export function useAuth(): Auth {
  const auth = useContext(AuthContext);
  if (!auth) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return auth;
}

export function useSignedInAccount(): Account {
  const { account } = useAuth();
  if (!account) {
    throw new Error("useSignedInAccount must be used behind RequireAccount");
  }
  return account;
}

export function RequireAccount() {
  const { account } = useAuth();
  if (!account) {
    return <Navigate to="/login" replace />;
  }
  return <Outlet />;
}

export function RequireAdmin() {
  const { account } = useAuth();
  if (account?.role !== "admin") {
    return <Navigate to="/projects" replace />;
  }
  return <Outlet />;
}
