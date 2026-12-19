import { useCallback, useMemo, useState } from "react";
import { Link } from "react-router";
import {
  ArrowLeft,
  BookOpenText,
  CheckCircle2,
  ChevronDown,
  Clock3,
  FileText,
  Folder,
  MousePointer2,
  Search,
} from "lucide-react";
import { loginToDelibero } from "@/api/client";
import { SignInForm } from "@/pages/login-page";
import { useCredential } from "@/auth/credential-context";
import { Read } from "./read";
import { delibero, type Project, type Topic, type TopicService } from "./service";
import { SentenceText } from "./sentence";
import { citationNumbers, type Report } from "./report";
import "@fontsource-variable/dm-sans";
import "./reader.css";

export function TopicsPage() {
  const { credential, setCredential } = useCredential();
  const token = credential?.credential;
  const service = useMemo(
    () => token && delibero(token, () => setCredential(null)),
    [token, setCredential],
  );
  if (!service) return <SignInForm authenticate={loginToDelibero} />;
  return <Reader service={service} />;
}

export function Reader({ service, demo = false }: { service: TopicService; demo?: boolean }) {
  return (
    <main className="delibero">
      <header className="reader-bar">
        <div className="wordmark">
          <svg width="34" height="34" viewBox="0 0 40 40" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M11.2 26.4c-3.5-.5-5.4-3.3-5.2-7 .1-3.7 2.4-6.6 5.6-6.5 3.1.1 4.4 2.6 4.2 5.3l1.8 2.1-2.1 1.1c.1 2.3-1.2 4.4-3.3 4.8" />
            <path d="M28.8 26.4c3.5-.5 5.4-3.3 5.2-7-.1-3.7-2.4-6.6-5.6-6.5-3.1.1-4.4 2.6-4.2 5.3l-1.8 2.1 2.1 1.1c-.1 2.3 1.2 4.4 3.3 4.8" />
            <path d="M2.8 34.2c1.2-4.3 4.3-6.6 8.9-6.6 3.1 0 5.5 1 7.2 3.2M37.2 34.2c-1.2-4.3-4.3-6.6-8.9-6.6-3.1 0-5.5 1-7.2 3.2" />
            <path d="M14.1 8.8c1.4-1.5 3.4-2.2 5.7-2.1 2.5.1 4.5 1 5.8 2.7M18.2 3.7c1.3-.4 2.7-.3 4 .1" />
          </svg>
          Delibero
        </div>
        <span className="reader-feature" aria-current="page">Topics</span>
        {demo && <span className="sample">Sample data</span>}
        <Link to="/">
          <ArrowLeft size={16} />
          CEHO
        </Link>
      </header>
      <Read label="projects" load={service.projects}>
        {(projects) =>
          projects.length ? (
            <Workspace projects={projects} service={service} />
          ) : (
            <p className="notice">No projects available.</p>
          )
        }
      </Read>
    </main>
  );
}

function Workspace({ projects, service }: { projects: Project[]; service: TopicService }) {
  const [project, select] = useState(projects[0].project_id);
  const load = useCallback(
    (signal: AbortSignal) => service.topics(project, signal),
    [project, service],
  );
  return (
    <div className="workspace">
      <label className="project-select">
        <Folder size={18} />
        <select aria-label="Project" value={project} onChange={(e) => select(e.target.value)}>
          {projects.map((p) => (
            <option key={p.project_id} value={p.project_id}>
              {p.name}
            </option>
          ))}
        </select>
        <ChevronDown size={16} />
      </label>
      <Read key={project} load={load} label="topics">
        {(topics) =>
          topics.length ? (
            <Topics service={service} project={project} topics={topics} />
          ) : (
            <p className="notice">No topics in this project yet.</p>
          )
        }
      </Read>
    </div>
  );
}

type Scope = { service: TopicService; project: string };
const date = new Intl.DateTimeFormat("en-US", { dateStyle: "medium" });

function Topics({ topics, project, service }: Scope & { topics: Topic[] }) {
  const [current, select] = useState(topics[0]);

  const load = useCallback(
    (signal: AbortSignal) => service.report(project, current.topic_id, signal),
    [service, project, current.topic_id],
  );
  return (
    <>
      <TopicList topics={topics} current={current} select={select} />
      <div className="reading-pane">
        <Read key={current.topic_id} load={load} label="report">
          {(report) => (
            <Article report={report} current={current} project={project} service={service} />
          )}
        </Read>
      </div>
    </>
  );
}

type TopicListProps = { topics: Topic[]; current: Topic; select: (topic: Topic) => void };

function TopicList({ topics, current, select }: TopicListProps) {
  const [search, setSearch] = useState("");
  const query = search.trim().toLowerCase();
  const shown = topics.filter((t) => t.subject.toLowerCase().includes(query));
  return (
    <nav className="topic-list" aria-label="Topics">
      <h2>
        Topics <span>{topics.length}</span>
      </h2>
      <label>
        <Search size={16} />
        <input
          type="search"
          aria-label="Search topics"
          placeholder="Search topics"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </label>
      <div className="topic-choices">
        {shown.map((t) => (
          <button key={t.topic_id} aria-current={current === t} onClick={() => select(t)}>
            <FileText size={18} />
            <span>
              {t.subject}
              <small>{date.format(new Date(t.updated_at))}</small>
            </span>
          </button>
        ))}
        {!shown.length && <p className="notice">No matching topics.</p>}
      </div>
    </nav>
  );
}

function Article({
  report,
  current,
  project,
  service,
}: Scope & { report: Report; current: Topic }) {
  const [active, setActive] = useState<string | null>(null);
  const source = useMemo(() => {
    const numbers = citationNumbers(report);
    return { project, service, topic: current.topic_id, names: report.names, numbers };
  }, [project, service, current.topic_id, report]);
  return (
    <article>
      <div className="report-label">
        <BookOpenText size={18} />
        Topic report
      </div>
      <h1>{report.subject}</h1>
      <div className="report-meta">
        {report.behind ? (
          <span className="behind">
            <Clock3 />
            Behind
          </span>
        ) : (
          <span>
            <CheckCircle2 />
            Up to date
          </span>
        )}
        Updated {date.format(new Date(current.updated_at))}
      </div>
      {report.behind && (
        <p className="lag">This edition doesn’t include the latest project activity.</p>
      )}
      {!report.blocks.length ? (
        <p className="notice">No sentences in this report yet.</p>
      ) : (
        <p className="hint">
          <MousePointer2 size={16} />
          Hover or tap a sentence to see its citations.
        </p>
      )}
      {report.blocks.map((block) => (
        <div className="report-block" key={block.id}>
          {block.sentences.map((sentence) => (
            <SentenceText
              key={sentence.id}
              sentence={sentence}
              source={source}
              open={active === sentence.id}
              setActive={setActive}
            />
          ))}
        </div>
      ))}
    </article>
  );
}
