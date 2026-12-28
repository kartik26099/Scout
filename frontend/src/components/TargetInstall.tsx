import { useEffect, useRef, useState } from "react";
import { AGENT_BASE, getSession } from "../api";
import type { Session } from "../types";

type Props = { session: Session; onResult: (result: Session) => void };

export default function TargetInstall({ session, onResult }: Props) {
  const [phase, setPhase] = useState<"idle" | "review" | "running" | "manual">("idle");
  const [error, setError] = useState("");
  const [manual, setManual] = useState("");
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  const destination = session.environments?.destination;
  const installed = session.install?.ok && session.install.destination;
  const endpoint = AGENT_BASE + "/approve-target";

  async function install() {
    setPhase("running");
    setError("");
    const attempt = crypto.randomUUID();
    const body = JSON.stringify({
      session_id: session.session_id, repo_url: session.repo_url, target_path: session.target_path,
      destination, approved: true, attempt_id: attempt,
    });
    try {
      const res = await fetch(endpoint, {
        method: "POST", headers: { "Content-Type": "application/json" }, body,
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setError(res.status === 404 ? "Reconnect using the latest Scout agent." : data.error || "Install request rejected.");
        setPhase("idle");
        return;
      }
    } catch {
      // A hosted browser may decline local network access. Keep approval on the laptop.
      const safe = body.replace(/[^ -~]/g, ch => "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0"))
                       .replaceAll("'", "''");
      setManual("Invoke-RestMethod -Uri 'http://127.0.0.1:9877/approve-target' -Method Post -ContentType 'application/json' -Body '" + safe + "'");
      setPhase("manual");
    }
    for (let i = 0; i < 300 && active.current; i++) {
      await new Promise(resolve => window.setTimeout(resolve, 3000));
      if (!active.current) return;
      try {
        const result = await getSession(session.session_id);
        if (result.status === "complete" && result.install?.attempt_id === attempt) {
          onResult(result);
          setPhase("idle");
          return;
        }
      } catch { /* Retry transient network failures. */ }
    }
    setError("No final result received. Check the agent terminal and folder before retrying.");
    setPhase("idle");
  }

  return (
    <section className="panel min-w-0 p-6 md:p-8 [overflow-wrap:anywhere]" aria-label="Install in target folder">
      <p className="section-label">Permanent project install</p>
      <h2 className="mt-2 font-display text-xl font-bold">{installed ? "Installed on this laptop" : "Install in target folder"}</h2>
      <p className="mt-2 text-sm">{session.repo_url}</p>
      <p className="my-3 font-mono text-xs text-sea">{installed || destination || session.target_path}</p>
      {!installed && !destination && (
        <p role="alert">{session.environments?.destination_error || "Reconnect using the latest agent and run a new scan."}</p>
      )}
      {!installed && destination && (
        <>
          <p className="text-sm text-ink-700">
            {session.install?.destination ? "Retry in the saved checkout." : "Keep a new clone here. Occupied folders use a repository subfolder."}
            {" "}Install Python packages in .venv and Node packages in node_modules for the root, backend and frontend.
            System tools such as Git and Python require separate approval and can affect the whole laptop.
          </p>
          {session.install?.attempted && !session.install.ok && (
            <details className="my-3 text-sm text-rust">
              <summary>Installation failed · view log</summary>
              <pre className="max-h-48 overflow-auto whitespace-pre-wrap text-xs">{session.install.logs}</pre>
            </details>
          )}
          {phase === "idle" && <button className="btn-primary mt-4" onClick={() => setPhase("review")}>Review installation</button>}
          {phase === "review" && (
            <div className="mt-4">
              <p className="text-sm">Only install repositories you trust. Python builds can run code on your laptop. This will not start the app.</p>
              <div className="mt-3 flex flex-wrap gap-2">
                <button className="btn-primary" onClick={install}>Approve and install here</button>
                <button className="btn-ghost" onClick={() => setPhase("idle")}>Cancel</button>
              </div>
            </div>
          )}
          {phase === "running" && <p role="status" className="mt-3">Waiting for the laptop agent to finish…</p>}
          {phase === "manual" && (
            <div className="mt-4 text-sm">
              <p>Browser could not reach the agent. If the install has not started, run this in PowerShell with the linked agent open. This page will check for the result.</p>
              <pre className="code-block my-2">{manual}</pre>
              <button className="btn-ghost" onClick={() => navigator.clipboard.writeText(manual)}>Copy PowerShell approval</button>
            </div>
          )}
        </>
      )}
      {error && <p className="mt-3 text-sm text-rust" role="alert">{error}</p>}
    </section>
  );
}
