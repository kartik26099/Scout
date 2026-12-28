import { useState } from "react";
import { checkRegistries } from "../api";
import type { DoctorReport, Session } from "../types";

type Props = {
  report: DoctorReport;
  sessionId: string;
  onResult: (result: Session) => void;
};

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
          <article key={i} className="border-t border-[#d0d7e0] pt-4">
            <p className="font-mono text-xs text-ink-600">{issue.ecosystem} · {issue.root}</p>
            <h3 className={issue.severity === "conflict" ? "font-semibold text-rust" : "font-semibold text-pollen"}>
              {issue.package} · {issue.title}
            </h3>
            <ul className="my-2 space-y-1 font-mono text-xs text-ink-700">
              {issue.evidence.map((line, index) => <li key={index}>{line}</li>)}
            </ul>
            <p className="text-sm text-ink-800"><strong>Suggested fix</strong> · {issue.fix}</p>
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
