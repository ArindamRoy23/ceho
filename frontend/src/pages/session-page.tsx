import { useParams } from "react-router";
import { useCredential } from "@/auth/credential-context.tsx";
import { useMicrophoneCall } from "@/call/useMicrophoneCall.ts";
import { Button } from "@/components/ui/button.tsx";
import { Card, CardContent, CardHeader } from "@/components/ui/card.tsx";
import { positiveInt } from "@/lib/positive-int.ts";

export function SessionPage() {
  const { credential } = useCredential();
  const params = useParams();
  const sessionId = positiveInt(params.sessionId ?? "");
  const call = useMicrophoneCall(sessionId, credential?.credential ?? null);

  if (sessionId === null) {
    return <p role="alert">Enter a session id.</p>;
  }

  return (
    <Card className="mx-auto max-w-2xl">
      <CardHeader>
        <p className="text-xs font-bold uppercase tracking-[0.13em] text-primary">Live conversation</p>
        <h1 className="mt-2 text-3xl font-semibold tracking-tight">Session {sessionId}</h1>
      </CardHeader>
      <CardContent>
        <p className="text-sm text-muted-foreground">
          Peer <span role="status" className="ml-2 inline-block rounded-md bg-secondary px-2 py-1 font-medium text-secondary-foreground">
            {call.status}
          </span>
        </p>
        {call.error ? <p role="alert">{call.error}</p> : null}
        {call.status === "closed" ? <p>The session stays active.</p> : null}
        <Button className="w-fit" type="button" variant="secondary" onClick={call.stop} disabled={call.status === "closed"}>
          Stop microphone
        </Button>
      </CardContent>
    </Card>
  );
}
