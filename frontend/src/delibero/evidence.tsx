import { useCallback, useState } from "react";
import { AudioLines, BookOpen, MessageSquareQuote, X } from "lucide-react";
import { Read } from "./read";
import { speakerName, type Sentence } from "./report";
import type { Citation, TopicService, Turn } from "./service";

export type SourceContext = {
  service: TopicService;
  project: string;
  topic: string;
  numbers: ReadonlyMap<string, number>;
  names: Record<string, string>;
};

type Selection = SourceContext & { sentence: Sentence };

export function Evidence({ selection, close }: { selection: Selection; close: () => void }) {
  const { service, project, topic, sentence } = selection;
  const load = useCallback(
    (signal: AbortSignal) => service.citations(project, topic, sentence.id, signal),
    [service, project, topic, sentence.id],
  );
  return (
    <>
      <header>
        <strong>Sentence citations</strong>
        <button aria-label="Close citations" onClick={close}>
          <X size={18} />
        </button>
      </header>
      {sentence.citations.length === 0 ? (
        <p className="notice">No citations for this sentence.</p>
      ) : (
        <Read load={load} label="citations">
          {(citations) =>
            sentence.citations.map((id) => (
              <Memory
                key={id}
                citation={citations.find((c) => c.id === id)}
                selection={selection}
              />
            ))
          }
        </Read>
      )}
    </>
  );
}

function Memory({ citation, selection }: { citation?: Citation; selection: Selection }) {
  if (!citation?.memory) return <p className="notice">Citation unavailable.</p>;
  return (
    <section>
      <h3>
        <BookOpen />
        <span>Session memory</span> {selection.numbers.get(citation.id)}
      </h3>
      <p>{citation.memory}</p>
      <h3>
        <MessageSquareQuote />
        Transcript
      </h3>
      {citation.turns.length === 0 && <p>Transcript unavailable.</p>}
      {citation.turns.map((turn) => (
        <Transcript
          key={JSON.stringify([turn.session_id, turn.turn_id])}
          turn={turn}
          selection={selection}
        />
      ))}
    </section>
  );
}

const time = new Intl.DateTimeFormat("en-GB", { timeStyle: "medium", timeZone: "UTC" });
const date = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeZone: "UTC" });
type TurnProps = { turn: Turn; selection: Selection };

function Transcript({ turn, selection }: TurnProps) {
  const start = new Date(turn.start_at);
  return (
    <div className="transcript">
      <strong>{speakerName(selection.names, turn.speaker_id)}</strong>
      <p className="turn-time">
        Session {turn.session_id} · {date.format(start)} · {time.format(start)}–
        {time.format(new Date(turn.end_at))} UTC
      </p>
      <blockquote>“{turn.quote}”</blockquote>
      {turn.audio_available ? (
        <Playback turn={turn} selection={selection} />
      ) : (
        <small>Audio unavailable</small>
      )}
    </div>
  );
}

function Playback({ turn, selection }: TurnProps) {
  const { service, project, topic, sentence } = selection;
  const [requested, setRequested] = useState(false);
  const load = useCallback(
    (signal: AbortSignal) => service.audio(project, topic, sentence.id, turn, signal),
    [service, project, topic, sentence.id, turn],
  );
  if (!requested)
    return (
      <button className="play-clip" onClick={() => setRequested(true)}>
        <AudioLines size={16} /> Play audio
      </button>
    );
  return (
    <Read load={load} label="audio" unavailable="Audio unavailable.">
      {(clip) => <Player clip={clip} />}
    </Read>
  );
}

function Player({ clip }: { clip: Blob }) {
  const [failed, setFailed] = useState(false);
  const attach = useCallback(
    (audio: HTMLAudioElement | null) => {
      if (!audio) return;
      const src = URL.createObjectURL(clip);
      audio.src = src;
      return () => URL.revokeObjectURL(src);
    },
    [clip],
  );
  if (failed) return <p role="alert">Audio unavailable</p>;
  return (
    <audio ref={attach} aria-label="Audio clip" autoPlay controls onError={() => setFailed(true)} />
  );
}
