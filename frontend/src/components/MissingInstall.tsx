import { useState } from "react";
import { AGENT_BASE, API_BASE } from "../api";
import type { EnvironmentReport } from "../types";

type Review = { ticket: string; path: string; specs: Record<string, string>; scope: string };
type Props = {
  sessionId: string;
  root: string;
  options: { id?: string | null; label: string; missing: number; best?: boolean; selected?: boolean; readiness?: number; reason?: string }[];
  onReport: (report: EnvironmentReport) => void;
};

export default function MissingInstall({ sessionId, root, options, onReport }: Props) {
  const [chosen, setChosen] = useState("");
  const [review, setReview] = useState<Review>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [result, setResult] = useState("");
  const selected = options.find(o => chosen && o.id === chosen) ??
    options.find(o => o.selected && o.id) ?? options.find(o => o.best && !o.reason) ?? options.find(o => !o.reason);

  async function select(id: string) {
    const option = options.find(o => o.id === id);
    setReview(undefined);
    setError("");
    setResult("");
    if (option?.readiness == null) {
      setChosen(id);
      setResult("Reference only. This selection won't change the project score.");
      return;
    }
    setBusy("Updating readiness…");
    try {
      const res = await fetch(API_BASE + "/sessions/" + sessionId + "/readiness", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ root, env_id: id }),
      });
      if (!res.ok) throw new Error();
      const report: EnvironmentReport = await res.json();
      onReport(report);
      setChosen(id);
      setResult("Overall readiness · " + report.score?.percent + "%");
    } catch {
      setError("Could not update readiness. Refresh the scan and try again.");
    } finally {
      setBusy("");
    }
  }

  async function request(approval?: Review) {
    if (!selected?.id || selected.reason || busy) return;
    setError("");
    setResult("");
    setBusy(approval ? "Installing and checking packages…" : "Checking the laptop…");
    try {
      const response = await fetch(AGENT_BASE + "/environment-packages", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId, root, env_id: selected.id,
          action: approval ? "install" : "review", approved: !!approval, ticket: approval?.ticket }),
      });
      const data = await response.json();
      if (!response.ok) {
        setError(data.error || "Reconnect the latest agent and run a fresh scan.");
        setReview(undefined);
        return;
      }
      if (!approval) {
        setChosen(selected.id);
        setReview(data);
      } else {
        const report: EnvironmentReport = data.report;
        const row = report.items.find(i => i.env_id === selected.id)?.comparisons.find(c => c.root === root);
        const names = Object.keys(approval.specs);
        const verified = names.filter(name => row?.checks.some(c => c.name === name && c.status === "match"));
        setResult(verified.length === names.length
          ? "Installed and verified in " + selected.label + " · " + names.join(", ")
          : "Copied packages. Verified " + verified.length + " of " + names.length + ". Check the comparison below.");
        setReview(undefined);
        onReport(report);
      }
    } catch {
      setReview(undefined);
      setError("Unable to confirm the result. Allow local network access, keep the latest agent running and rescan before retrying.");
    } finally {
      setBusy("");
    }
  }

  if (!selected) return <p className="mb-4 text-sm text-rust">No writable environment with a verified runtime. Reconnect the latest agent and scan a compatible environment.</p>;
  return <div className="mb-5 border border-[#d0d7e0] p-4 text-sm">
    <label className="block font-semibold">Environment for scoring and installation
      <select className="field mt-2 w-full font-normal" disabled={!!busy} value={selected.id ?? ""}
        onChange={e => select(e.target.value)}>
        {options.map((o, i) => <option key={i} value={o.id ?? ""} disabled={!o.id || (!!o.reason && o.readiness == null)}>
          {o.label}{o.readiness != null ? " · " + o.readiness + "%" : " · Reference"}{o.best ? " · Recommended" : ""} · {o.reason || o.missing + " missing"}
        </option>)}
      </select>
    </label>
    <p className="my-2 text-ink-700">Only missing direct libraries are added. Existing versions, conflicts and unverified packages are left alone. This skips transitive dependencies, command launchers and setup scripts.</p>
    {busy ? <p role="status">{busy}</p> : review ? <>
      <p className="font-mono text-xs text-sea">{review.path}</p>
      {Object.keys(review.specs).length ? <>
        <ul className="my-3 max-h-44 overflow-auto font-mono text-xs">{Object.values(review.specs).map(s => <li key={s}>{s}</li>)}</ul>
        {review.scope === "global" && <p className="mb-2 font-semibold text-rust">This is a shared environment. Other projects may see the new packages.</p>}
        <p>Install only packages you trust. Review expires after five minutes.</p>
        <button className="btn-primary mr-2 mt-3" onClick={() => request(review)}>Approve and install {Object.keys(review.specs).length} missing</button>
      </> : <p>No missing packages found on the laptop. Rescan to update the table.</p>}
      <button className="btn-ghost mt-3" onClick={() => setReview(undefined)}>Cancel</button>
    </> : selected.reason ? <p>{selected.reason} · Installation unavailable.</p> : selected.missing ? <button className="btn-primary" onClick={() => request()}>Review {selected.missing} missing</button>
      : <p>No missing direct packages in this environment.</p>}
    {error && <p role="alert" className="mt-2 text-rust">{error}</p>}
    {result && <p role="status" className="mt-2 text-sea">{result}</p>}
  </div>;
}
