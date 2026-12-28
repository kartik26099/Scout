import type { EnvironmentReport } from "../types";

const statusLabels: Record<string, string> = {
  match: "Matches", mismatch: "Version conflict", unknown: "Unverified",
  missing: "Not found", detected: "Detected",
};

function Status({ value }: { value: string }) {
  const color = value === "match" ? "text-sea" : value === "mismatch" ? "text-rust" : "text-ink-600";
  return <span className={"font-semibold " + color}>{statusLabels[value] ?? "Unverified"}</span>;
}

export default function EnvironmentComparison({report, path}: {
  report: EnvironmentReport; path?: string | null;
}) {
  return (
    <section className="panel min-w-0 p-6 md:p-8 [overflow-wrap:anywhere]" aria-label="Folder environments">
      <p className="section-label">Folder environments</p>
      <h2 className="mt-2 font-display text-xl font-bold">{report.items.length} found</h2>
      <p className="mt-1 font-mono text-xs text-ink-600">{path}</p>
      <p className="mt-3 text-sm text-ink-600">
        Compare installed metadata with each project’s direct requirements. The readiness score still describes the laptop.
      </p>
      {report.items.map((item, index) => (
        <article key={index} className="mt-4 border-t border-[#d0d7e0] pt-4 text-sm">
          <h3 className="font-semibold">{item.kind} {item.version}</h3>
          <p className="font-mono text-xs text-ink-600">{item.location}</p>
          {item.pin && <p>Version file · {item.pin}</p>}
          {!item.comparisons.length && <p className="mt-1 text-ink-600">No corresponding requirement detected.</p>}
          {item.comparisons.map((comp, i) => (
            <div className="mt-2" key={i}>
              {comp.root !== "." && <p className="font-mono text-xs">{comp.root}</p>}
              {comp.best && <p className="font-semibold text-sea">Closest match in this folder</p>}
              <p>Runtime {comp.need || "· no version specified"} · <Status value={comp.runtime}/></p>
              {item.pin && comp.need && <p>Version file · <Status value={comp.pin_status}/> (installation unverified)</p>}
              {comp.checks.length > 0 && (
                <details className="mt-2">
                  <summary className="cursor-pointer font-semibold text-sea">
                    {comp.matched} of {comp.checks.length} packages match
                  </summary>
                  <div className="max-h-64 overflow-auto">
                    <table className="mt-2 w-full text-left text-xs">
                      <thead><tr><th>Required</th><th>Found</th><th>Result</th></tr></thead>
                      <tbody>{comp.checks.map(check => (
                        <tr key={check.name} className="border-t border-[#e8ecf4]">
                          <td className="py-2 pr-2 font-mono">{check.name} {check.need}</td>
                          <td className="pr-2">{check.have || "—"}</td>
                          <td><Status value={check.status}/></td>
                        </tr>
                      ))}</tbody>
                    </table>
                  </div>
                </details>
              )}
            </div>
          ))}
        </article>
      ))}
      {report.notes.map(note => <p key={note} className="mt-3 text-sm text-ink-600">{note}</p>)}
    </section>
  );
}
