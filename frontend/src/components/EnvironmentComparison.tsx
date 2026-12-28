import MissingInstall from "./MissingInstall";
import { useState } from "react";
import type { EnvironmentReport } from "../types";

type Environment = EnvironmentReport["items"][number];
type Comparison = Environment["comparisons"][number];
type Column = { item: Environment; row: Comparison };

const labels: Record<string, string> = {
  match: "Match", mismatch: "Conflict", unknown: "Unverified", missing: "Missing", detected: "Detected",
};

function Result({ status, version }: { status: string; version?: string | null }) {
  const color = status === "match" ? "text-sea" : status === "mismatch" || status === "missing" ? "text-rust" : "text-ink-600";
  return <span className={color}>
    {version && <span className="block font-mono text-xs text-ink-900">{version}</span>}
    <span className="font-semibold">{labels[status] || "Unverified"}</span>
  </span>;
}

function title(item: Environment) {
  return item.location && item.location !== "." && !item.location.startsWith(item.kind + " ")
    ? item.kind + " · " + item.location : item.kind + (item.version ? " " + item.version : "");
}

type InstallProps = { sessionId: string; onReport: (report: EnvironmentReport) => void };

function Matrix({ columns, ecosystem, root, sessionId, onReport }: InstallProps & { columns: Column[]; ecosystem: string; root: string }) {
  const [gaps, setGaps] = useState(false);
  const [query, setQuery] = useState("");
  const data = columns.map(({ item, row }) => ({
    item, row, byName: new Map(row.checks.map(c => [c.name, c])),
  }));
  const names = Array.from(new Set(columns.flatMap(({row}) => row.checks.map(c => c.name)))).sort();
  const visible = names.filter(name => name.includes(query.toLowerCase().trim()) &&
    (!gaps || data.some(col => col.byName.has(name) && col.byName.get(name)?.status !== "match")));
  const best = columns.filter(c => c.row.best);
  const language = ecosystem === "npm" ? "Node.js / TypeScript" : "Python";
  return (
    <article className="mt-6 border-t border-[#d0d7e0] pt-5">
      <h3 className="font-display text-lg font-semibold">{language} · {root === "." ? "Project root" : root}</h3>
      <div className="my-3 border-l-2 border-sea bg-sea/5 px-4 py-3 text-sm">
        {best.length > 0 ? best.map(({ item, row }, i) => (
          <p key={i}>
            <strong className="text-sea">{row.tied ? "Joint best match" : "Recommended"} · {title(item)}</strong>
            <span className="block">{row.reason}</span>
          </p>
        )) : <p>{ecosystem === "npm"
          ? "Use a compatible Node version and install dependencies in the project folder. Global npm packages do not satisfy local imports."
          : "No verified runtime match. Create a virtual environment with a compatible Python version."}</p>}
      </div>
      {names.length > 0 && <MissingInstall sessionId={sessionId} root={root} onReport={onReport}
        options={columns.map(({item, row}) => ({
          id: item.env_id, label: title(item), best: row.best, selected: row.selected, readiness: row.readiness,
          missing: row.checks.filter(c => c.status === "missing").length,
          reason: !item.env_id ? "Read only" : row.runtime === "unknown" ? "Unverified runtime" :
            row.runtime === "mismatch" || row.pin_status === "mismatch" ? "Runtime conflict" : undefined,
        }))} />}
      {names.length > 0 && <div className="mb-3 flex flex-wrap items-center gap-4 text-sm">
        <input className="field max-w-60 py-2" placeholder="Filter packages" aria-label={"Filter " + language + " packages"} value={query} onChange={e => setQuery(e.target.value)} />
        <label className="flex items-center gap-2"><input type="checkbox" checked={gaps} onChange={e => setGaps(e.target.checked)} />Only gaps</label>
        <span className="text-xs text-ink-600">{visible.length} of {names.length} packages</span>
      </div>}
      <div className="max-h-[32rem] overflow-auto border border-[#d0d7e0]" tabIndex={0}>
        <table className="w-full border-separate border-spacing-0 text-left text-sm">
          <thead className="sticky top-0 z-10 bg-white">
            <tr>
              <th className="sticky left-0 z-10 min-w-36 bg-white p-3">Project needs</th>
              {data.map(({item,row},i) => (
                <th key={i} className={"min-w-44 p-3 align-top " + (row.best ? "bg-[#e7f5f2]" : "bg-white")}>
                  <span className="block">{title(item)}</span>
                  {row.readiness != null && <span className="block text-sea">{row.readiness}% overall{row.selected ? " · Selected" : ""}</span>}
                  <span className="text-xs font-normal text-ink-600">
                    {item.active ? "Active · " : ""}{item.inherits ? "Inherits system · " : ""}
                    {item.scope === "global" && ecosystem === "npm" ? "Global tools · " : ""}
                    {row.matched}/{row.checks.length} match
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            <tr className="bg-[#f4f5f7]">
              <th className="sticky left-0 bg-[#f4f5f7] p-3">Runtime <span className="block font-mono text-xs">{data[0].row.need || "Any"}</span></th>
              {data.map(({item,row},i) => <td key={i} className="p-3">
                <Result status={row.runtime} version={item.version}/>
                {item.uses_path && <small className="block">From PATH</small>}
                {item.pin && <small className="block">File requests {item.pin} · {labels[row.pin_status]}</small>}
              </td>)}
            </tr>
            {visible.map(name => {
              const specs = new Set(data.map(c => c.byName.get(name)?.need).filter(Boolean));
              return <tr key={name}>
                <th className="sticky left-0 border-t border-[#e8ecf4] bg-white p-3">
                  {name}<span className="block font-mono text-xs font-normal">{specs.size === 1 ? [...specs][0] : "Conditional"}</span>
                </th>
                {data.map(({row,byName},i) => {
                  const c = byName.get(name);
                  return <td key={i} className={"border-t border-[#e8ecf4] p-3 " + (row.best ? "bg-sea/5" : "")}>
                    {c ? <><Result status={c.status} version={c.have}/>{specs.size > 1 && <small className="block">Needs {c.need}</small>}</> : "Not required"}
                  </td>;
                })}
              </tr>;
            })}
          </tbody>
        </table>
      </div>
    </article>
  );
}

export default function EnvironmentComparison({report, path, sessionId, onReport}: InstallProps & {
  report: EnvironmentReport; path?: string | null;
}) {
  const groups = new Map<string, Column[]>();
  const other: Environment[] = [];
  for (const item of report.items) {
    if (!["python", "npm"].includes(item.ecosystem) || !item.comparisons.length) {
      other.push(item);
      continue;
    }
    for (const row of item.comparisons) {
      const key = item.ecosystem + "/" + row.root;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key)!.push({item,row});
    }
  }
  return (
    <section id="environments" className="panel col-span-full min-w-0 scroll-mt-24 p-6 md:p-8 [overflow-wrap:anywhere]">
      <p className="section-label">Dependency inventory</p>
      <h2 className="mt-2 font-display text-xl font-bold">Compare environments ({report.items.length})</h2>
      {path && <p className="mt-1 font-mono text-xs text-ink-600">{path}</p>}
      <p className="mt-3 text-sm text-ink-600">
        Scout ranks compatible runtimes by direct package matches and prefers isolated environments on ties.
        Each percentage shows overall readiness if you choose that environment and keep the other selections. This leaves the full project install destination unchanged.
      </p>
      {!report.inventory && <p className="mt-2 text-sm text-rust">Reconnect the updated agent and rescan for system-wide results.</p>}
      {[...groups].map(([key, columns]) => <Matrix key={key} sessionId={sessionId} onReport={onReport} columns={columns} ecosystem={columns[0].item.ecosystem} root={columns[0].row.root}/>)}
      {other.length > 0 && <details className="mt-4 text-sm"><summary className="cursor-pointer font-semibold">Other environments ({other.length})</summary>
        {other.map((item,i) => <div key={i} className="mt-2">{title(item)} {item.pin && " · version file " + item.pin}
          {item.comparisons.map((row,j) => <p key={j}>Requires {row.need || "any version"} · <Result status={item.pin ? row.pin_status : row.runtime}/></p>)}
        </div>)}
      </details>}
      {report.notes.map(note => <p key={note} className="mt-3 text-sm text-ink-600">{note}</p>)}
    </section>
  );
}
