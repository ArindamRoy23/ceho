import { useEffect, useState, type ReactNode } from "react";
import { Unavailable } from "./service";

type ReadProps<T> = {
  label: string;
  load: (signal: AbortSignal) => Promise<T>;
  unavailable?: string;
  children: (data: T) => ReactNode;
};

type Result<T> = { data: T } | { error: string };

export function Read<T>({
  label,
  load,
  children,
  unavailable = "Content unavailable.",
}: ReadProps<T>) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Result<T>>();

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    load(signal)
      .then((data) => {
        if (!signal.aborted) setResult({ data });
      })
      .catch((error: unknown) => {
        if (signal.aborted) return;
        const message =
          error instanceof Unavailable ? unavailable : "Could not load " + label + ".";
        setResult({ error: message });
      });
    return () => controller.abort();
  }, [load, label, attempt, unavailable]);

  if (!result)
    return (
      <p className="notice" role="status">
        Loading {label}…
      </p>
    );
  if ("error" in result)
    return (
      <div className="notice" role="alert">
        {result.error}{" "}
        <button
          onClick={() => {
            setResult(undefined);
            setAttempt(attempt + 1);
          }}
        >
          Try again
        </button>
      </div>
    );
  return children(result.data);
}
