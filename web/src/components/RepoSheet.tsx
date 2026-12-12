import { useEffect, useRef, useState, type CSSProperties, type FormEvent, type KeyboardEvent } from "react";
import { ApiError, addRepo, refreshRepo, removeRepo, stopJob, type Job, type Limits, type Repo } from "../api";
import { count } from "../format";
import { personToken, TokenError } from "../turnstile";

type Kind = "path" | "url";

const KINDS: { id: Kind; label: string }[] = [
  { id: "path", label: "Folder on this Mac" },
  { id: "url", label: "Git URL" },
];

interface Props {
  repos: Repo[];
  // the newest job, running or finished
  job: Job | null;
  // what the server allows. a public demo only takes GitHub links
  limits?: Limits | null;
  onJob: (job: Job) => void;
  // the list of repos may have changed
  onChanged: () => void;
  onChoose: (name: string) => void;
  onClose: () => void;
}

// A sheet over the page for adding, refreshing and removing repositories.
// The work runs on the server; this starts it and shows how far it has got.
export function RepoSheet({ repos, job, limits = null, onJob, onChanged, onChoose, onClose }: Props) {
  // a public demo takes a GitHub link and nothing else: no folders, names or choices
  const github = limits?.add_paths === false;
  const manage = limits?.manage_repos ?? true;
  const [kind, setKind] = useState<Kind>(github ? "url" : "path");
  const [where, setWhere] = useState("");
  const [name, setName] = useState("");
  const [embed, setEmbed] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  const busy = job?.state === "running";

  useEffect(() => field.current?.focus(), [kind]);

  async function add(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setSending(true);
    try {
      // with Turnstile on, each add carries a fresh token
      const key = limits?.turnstile_site_key;
      const token = key ? await personToken(key) : undefined;
      onJob(await addRepo(kind === "path" ? { path: where.trim() } : { url: where.trim() }, name, embed, token));
      setWhere("");
      setName("");
    } catch (e) {
      setError(e instanceof ApiError || e instanceof TokenError ? e.message : "something went wrong in the page");
    } finally {
      setSending(false);
    }
  }

  // the sheet handles Escape itself, so the source panel under it stays open
  function keys(event: KeyboardEvent) {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onClose();
    }
  }

  function stepKind(event: KeyboardEvent) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    setKind(kind === "path" ? "url" : "path");
  }

  return (
    <div className="sheet-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-title" onKeyDown={keys}>
        <header>
          <h2 id="sheet-title">{github ? "Add a repository" : "Repositories"}</h2>
          <button
            type="button"
            className="quiet glyph close"
            onClick={onClose}
            aria-label="Close"
            title="Close (Esc)"
          >
            <svg viewBox="0 0 12 12" aria-hidden="true">
              <path
                d="M1.5 1.5l9 9m0-9l-9 9"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                strokeLinecap="round"
              />
            </svg>
          </button>
        </header>

        {job && (
          <JobView
            job={job}
            present={repos.some((r) => r.name === job.repo)}
            cloned={repos.find((r) => r.name === job.repo)?.cloned ?? false}
            onChoose={onChoose}
            onStopped={onJob}
          />
        )}

        <form className="add" onSubmit={add}>
          {!github && <h3>Add a repository</h3>}
          {!github && (
            <div
              className="tabs"
              role="radiogroup"
              aria-label="Where it is"
              onKeyDown={stepKind}
              style={
                {
                  "--count": KINDS.length,
                  "--at": KINDS.findIndex((k) => k.id === kind),
                } as CSSProperties
              }
            >
              <span className="thumb" aria-hidden="true" />
              {KINDS.map((k) => (
                <button
                  key={k.id}
                  type="button"
                  role="radio"
                  aria-checked={kind === k.id}
                  tabIndex={kind === k.id ? 0 : -1}
                  className={kind === k.id ? "tab on" : "tab"}
                  onClick={() => setKind(k.id)}
                >
                  {k.label}
                </button>
              ))}
            </div>
          )}
          <input
            ref={field}
            value={where}
            onChange={(e) => setWhere(e.target.value)}
            aria-label={github ? "GitHub link" : kind === "path" ? "Folder path" : "Git URL"}
            placeholder={kind === "path" ? "/Users/you/code/project" : "https://github.com/encode/httpx"}
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
          />
          {github ? (
            <p className="muted small hint">{githubHint(limits)}</p>
          ) : (
            <>
              <p className="muted small hint">
                {kind === "path"
                  ? "Paste the full path of a git repository. In Finder, right-click the folder, hold Option and pick Copy as Pathname."
                  : "Public repositories work. Private ones work if git on this Mac can already clone them."}
              </p>
              <div className="add-row">
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  aria-label="Name"
                  placeholder="Name (optional)"
                  spellCheck={false}
                  autoCapitalize="off"
                />
                <label className="check">
                  <input type="checkbox" checked={embed} onChange={(e) => setEmbed(e.target.checked)} />
                  Smart search
                </label>
              </div>
              <p className="muted small hint">
                Finds code by meaning, not only by matching words. Adds about a minute per 4,000 functions.
                Nothing here uses the Claude API.
              </p>
            </>
          )}
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          <div className="add-actions">
            <button
              type="submit"
              disabled={busy || sending || !where.trim() || (github && limits?.adds_left_today === 0)}
            >
              {sending ? "Adding…" : "Add"}
            </button>
          </div>
        </form>

        {manage && repos.length > 0 && (
          <section>
            <h3>Indexed</h3>
            <ul className="rows repo-list">
              {repos.map((repo) => (
                <RepoRow key={repo.name} repo={repo} busy={busy} onJob={onJob} onChanged={onChanged} />
              ))}
            </ul>
          </section>
        )}
      </div>
    </div>
  );
}

function RepoRow({
  repo,
  busy,
  onJob,
  onChanged,
}: {
  repo: Repo;
  busy: boolean;
  onJob: (job: Job) => void;
  onChanged: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(work: () => Promise<void>) {
    setError(null);
    try {
      await work();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "something went wrong in the page");
    }
  }

  return (
    <li>
      <div className="row-main">
        <strong>{repo.name}</strong>
        {repo.cloned && <span className="tag">cloned by Atlas</span>}
        {!repo.embedded_with.length && <span className="tag">keyword search</span>}
      </div>
      <div className="row-sub muted small">
        {repo.root_path && (
          <code className="repo-path" title={repo.root_path}>
            {/* the mark keeps the leading slash at the front when the path is cut from the left */}
            {"\u200E" + repo.root_path}
          </code>
        )}
        <span>
          {count(repo.files, "file")}, {count(repo.symbols, "symbol")}
        </span>
      </div>
      {confirming ? (
        <div className="confirm" role="group" aria-label={`Remove ${repo.name}`}>
          <span className="small">
            Remove {repo.name}?{" "}
            {repo.cloned
              ? "This deletes its index and the copy Atlas cloned."
              : "This deletes its index. Your folder stays as it is."}
          </span>
          <button type="button" className="quiet" onClick={() => setConfirming(false)}>
            Cancel
          </button>
          <button
            type="button"
            className="danger"
            onClick={() =>
              run(async () => {
                await removeRepo(repo.name);
                onChanged();
              })
            }
          >
            Remove
          </button>
        </div>
      ) : (
        <div className="row-actions">
          <button
            type="button"
            className="quiet"
            disabled={busy}
            title={repo.cloned ? "Pull the latest commit and index it" : "Index the folder again"}
            onClick={() => run(async () => onJob(await refreshRepo(repo.name)))}
          >
            Refresh
          </button>
          <button
            type="button"
            className="quiet danger-text"
            disabled={busy}
            onClick={() => setConfirming(true)}
          >
            Remove
          </button>
        </div>
      )}
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
    </li>
  );
}

type Stage = Job["stage"];

function JobView({
  job,
  present,
  cloned,
  onChoose,
  onStopped,
}: {
  job: Job;
  // the repo is still indexed. it may have been removed since
  present: boolean;
  cloned: boolean;
  onChoose: (name: string) => void;
  onStopped: (job: Job) => void;
}) {
  const fromUrl = job.action === "add" && !job.source.startsWith("/");
  const stages: Stage[] = [
    ...(fromUrl ? (["cloning"] as const) : []),
    ...(job.action === "refresh" && cloned ? (["updating"] as const) : []),
    "indexing",
    ...(job.embed ? (["embedding"] as const) : []),
  ];
  const at = Math.max(0, stages.indexOf(job.stage));
  const running = job.state === "running";
  const title = {
    running: job.action === "add" ? `Adding ${job.repo}` : `Refreshing ${job.repo}`,
    done: job.action === "add" ? `Added ${job.repo}` : `Refreshed ${job.repo}`,
    failed: job.action === "add" ? `Could not add ${job.repo}` : `Could not refresh ${job.repo}`,
    cancelled: `Stopped ${job.action === "add" ? "adding" : "refreshing"} ${job.repo}`,
  }[job.state];

  return (
    <section className="job" aria-live="polite">
      <h3>{title}</h3>
      <ol className="progress" aria-label="Progress">
        {stages.slice(0, at + 1).map((stage, i) => {
          const last = i === at;
          const state = !last
            ? "done"
            : running
              ? "current"
              : job.state === "failed"
                ? "bad"
                : job.state === "cancelled"
                  ? "cut"
                  : "done";
          // a job that found no files ends after indexing, with nothing to embed
          if (last && stage === "embedding" && job.state === "done" && job.total === 0 && job.done === 0)
            return (
              <li key={stage} className="done">
                Smart search is already up to date
              </li>
            );
          return (
            <li key={stage} className={state}>
              {says(stage, job, state === "done")}
              {state === "current" && "…"}
              {stage === "embedding" && state === "current" && job.total > 0 && (
                <progress value={job.done} max={job.total} aria-label="Smart search progress" />
              )}
            </li>
          );
        })}
      </ol>
      {job.detail && <p className={job.state === "failed" ? "error" : "note"}>{job.detail}</p>}
      <div className="job-actions">
        {running && (
          <button
            type="button"
            className="stop"
            disabled={job.stopping}
            onClick={async () => {
              try {
                onStopped(await stopJob(job.id));
              } catch {
                // it may have finished in the meantime; the next look will say so
              }
            }}
          >
            {job.stopping ? (job.stage === "indexing" ? "Stopping after indexing" : "Stopping") : "Stop"}
          </button>
        )}
        {job.state !== "running" && present && job.files !== null && job.files > 0 && (
          <button type="button" className="open" onClick={() => onChoose(job.repo)}>
            Open {job.repo}
          </button>
        )}
      </div>
    </section>
  );
}

function says(stage: Stage, job: Job, done: boolean): string {
  switch (stage) {
    case "starting":
      return "Starting";
    case "cloning":
      return done ? `Cloned ${job.source}` : `Cloning ${job.source}`;
    case "updating":
      return done ? "Pulled the latest commit" : "Pulling the latest commit";
    case "indexing":
      return done && job.files !== null
        ? `Indexed ${count(job.files, "file")}, ${count(job.symbols ?? 0, "symbol")}`
        : "Indexing";
    case "embedding":
      return done
        ? "Smart search is ready"
        : job.total
          ? `Building smart search: ${job.done.toLocaleString("en-US")} of ${job.total.toLocaleString("en-US")}`
          : "Building smart search";
  }
}

function githubHint(limits: Limits | null): string {
  const hours = limits?.repo_hours ?? 24;
  const mb = limits?.max_repo_mb;
  const left = limits?.adds_left_today;
  const parts = [
    `Paste a link to a public GitHub repository with Python or TypeScript code. Only you see it here and it is removed after ${hours} hours.`,
  ];
  if (mb) parts.push(`Repositories up to ${mb} MB.`);
  if (left === 0) parts.push("You have added as many as you can today.");
  else if (left != null) parts.push(`You can add ${left} more today.`);
  return parts.join(" ");
}
