import { useState } from "react";
import { askGroq, checkRegistries } from "../api";
import type { DoctorReport, Session } from "../types";

type Props = {
  report: DoctorReport;
  sessionId: string;
  onResult: (result: Session) => void;
};

type Finding = DoctorReport["issues"][number];

// Render Groq's emphasis and code as React text, keeping commands and HTML literal.
function guidanceText(text: string): React.ReactNode {
  return text.split(/(```[^\n`]*\n[\s\S]*?```|`[^`\n]+`|\*\*[^\n]+?\*\*)/g).map((part, i) => {
    if (i % 2 === 0) return part;
    if (part.startsWith("```")) {
      return <code key={i} className="my-2 block overflow-x-auto whitespace-pre rounded bg-white p-2 text-xs">
        {part.slice(part.indexOf("\n") + 1, -3).trimEnd()}
      </code>;
    }
    if (part.startsWith("`")) {
      return <code key={i} className="rounded bg-white px-1 font-mono text-xs">{part.slice(1, -1)}</code>;
    }
    return <strong key={i}>{guidanceText(part.slice(2, -2))}</strong>;
  });
}

function ConflictAdvice({ sessionId, index, issue }: { sessionId: string; index: number; issue: Finding }) {
  const [answer, setAnswer] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);

  async function ask() {
    if (answer) {
      setOpen(!open);
      return;
    }
    setLoading(true);
    setError("");
    try {
      setAnswer(await askGroq(sessionId, index, issue));
      setOpen(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not reach Scout. Try again.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="mt-3 text-sm">
      <button type="button" className="btn-ghost" onClick={ask} disabled={loading}
        aria-expanded={open} aria-controls={"groq-advice-" + index}>
        {loading ? "Asking Groq…" : answer ? (open ? "Hide Groq answer" : "Show Groq answer")
          : error ? "Retry Groq" : issue.severity === "conflict" ? "Ask Groq how to resolve this conflict" : "Ask Groq about this finding"}
      </button>
      {!answer && <p className="mt-1 text-xs text-ink-600">Shares this finding’s package details, evidence, suggested fix and runtime with Groq.</p>}
      {error && <p className="mt-2 text-rust" role="alert">{error}</p>}
      <div id={"groq-advice-" + index} aria-live="polite">
        {open && <div className="mt-3 border-l-2 border-sea bg-sea/5 p-4">
          <h4 className="font-semibold text-sea">Groq guidance · {issue.package}</h4>
          <div className="mt-2 whitespace-pre-wrap leading-relaxed">{guidanceText(answer)}</div>
          <p className="mt-3 text-xs text-ink-600">Verify the advice before making changes. Scout hasn’t run any commands.</p>
        </div>}
      </div>
    </div>
  );
}

export default function DependencyDoctor({ report, sessionId, onResult }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const conflicts = report.issues.filter(issue => issue.severity === "conflict").length;
  const reviews = report.issues.length - conflicts;

  async function lookup() {
    setBusy(true);
    setError("");
    try {
      onResult(await checkRegistries(sessionId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Registry lookup failed. Retry later.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel min-w-0 p-6 md:p-8" aria-label="Dependency Doctor">
      <p className="section-label">Dependency Doctor</p>
      <h2 className="mt-2 font-display text-xl font-bold text-ink-900" aria-live="polite">
        {conflicts ? conflicts + (conflicts === 1 ? " conflict" : " conflicts")
          : !report.checked ? "No supported declarations"
          : reviews ? "Review recommended" : "No conflicts found in checked ranges"}
      </h2>
      <p className="mt-2 text-sm text-ink-600">
        {report.checked} packages checked · {reviews} to review · {report.online ? "Registry lookup attempted" : "Manifest and lockfile checks"}
      </p>
      <div className="mt-4 max-h-[32rem] space-y-4 overflow-y-auto [overflow-wrap:anywhere]">
        {report.issues.map((issue, i) => (
          <article key={JSON.stringify([i, issue])} className="border-t border-[#d0d7e0] pt-4">
            <p className="font-mono text-xs text-ink-600">{issue.ecosystem} · {issue.root}</p>
            <h3 className={issue.severity === "conflict" ? "font-semibold text-rust" : "font-semibold text-pollen"}>
              {issue.package} · {issue.title}
            </h3>
            <ul className="my-2 space-y-1 font-mono text-xs text-ink-700">
              {issue.evidence.map((line, index) => <li key={index}>{line}</li>)}
            </ul>
            <p className="text-sm text-ink-800"><strong>Suggested fix</strong> · {issue.fix}</p>
            <ConflictAdvice sessionId={sessionId} index={i} issue={issue} />
          </article>
        ))}
      </div>
      {report.links.length > 0 && (
        <details className="mt-4 text-sm">
          <summary className="cursor-pointer font-semibold text-sea">Dependency graph ({report.links.length} links)</summary>
          <ul className="mt-2 max-h-48 space-y-2 overflow-y-auto font-mono text-xs [overflow-wrap:anywhere]">
            {report.links.map((link, i) => <li key={i}>{link.root} · {link.parent} → {link.child} {link.spec}</li>)}
          </ul>
        </details>
      )}
      {report.notes.length > 0 && (
        <ul className="mt-3 max-h-28 overflow-y-auto text-xs text-ink-600 [overflow-wrap:anywhere]">
          {report.notes.map(note => <li key={note}>{note}</li>)}
        </ul>
      )}
      {report.checked > 0 && (
        <div className="mt-5 border-t border-[#d0d7e0] pt-4">
          <p className="mb-3 text-sm text-ink-600">
            Look up package names and versions on public PyPI and npm to check selected releases.
            Skip this for private packages. No files are changed or installed.
          </p>
          <button type="button" className="btn-ghost" disabled={busy} onClick={lookup}>
            {busy ? "Checking registries…" : report.online ? "Recheck registries" : "Check registries"}
          </button>
          {error && <p role="alert" className="mt-2 text-sm text-rust">{error}</p>}
        </div>
      )}
    </section>
  );
}
