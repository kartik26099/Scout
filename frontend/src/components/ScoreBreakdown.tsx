import type { Session } from "../types";

export default function ScoreBreakdown({score}: {score: NonNullable<Session["score"]>}) {
  const { breakdown, change } = score;
  if (!breakdown?.length) return null;
  const maximum = breakdown.reduce((sum, item) => sum + item.weight, 0);
  const earned = breakdown.reduce((sum, item) => sum + item.points, 0);
  return <div className="w-full min-w-0 text-sm [overflow-wrap:anywhere]">
    {change && <p role="status" className="mb-3 font-semibold">
      {change.delta > 0 ? "+" : ""}{change.delta} percentage points · {change.categories.join(", ")}
    </p>}
    <details>
      <summary className="cursor-pointer font-semibold text-sea">View score breakdown</summary>
      <p className="mt-3 text-xs text-ink-600">{Number(earned.toFixed(2))} of {maximum} applicable points.
        Unverified checks earn no credit without evidence. Only verified setups can reach 100%.</p>
      {breakdown.map(p => <div key={p.label} className="mt-4">
        <div className="flex justify-between gap-2 font-semibold">
          <span>{p.label}</span><span className="font-mono">{p.weight ? p.points + "/" + p.weight : "N/A"}</span>
        </div>
        {p.weight > 0 && <>
          <div className="my-1.5 h-1.5 overflow-hidden rounded-full bg-[#dde3eb]">
            <div className={"h-full " + (p.status === "Verified" ? "bg-sea" : p.status === "Blocked" ? "bg-rust" : "bg-pollen")}
              style={{width: (p.points / p.weight * 100) + "%"}} />
          </div>
          <p className="text-xs text-ink-600">{p.status} · {p.detail}</p>
        </>}
      </div>)}
    </details>
  </div>;
}
