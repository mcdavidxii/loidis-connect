"use client";

import type { LearnResult, LearnedTimes } from "@/lib/types";
import { Badge, Button, Notice } from "./ui";

const pct = (x: number) => `${Math.round(x * 100)}%`;
const mins = (x: number) => `${Math.round(x * 10) / 10} min`;

// A preview of what was learned from visit times reports. Nothing is applied until the coordinator says so.
export function VisitTimesPreview({
  result,
  applied,
  onApply,
  onDismiss,
}: {
  result: LearnResult;
  applied: boolean;
  onApply: (l: LearnedTimes) => void;
  onDismiss: () => void;
}) {
  const info = result.visit_times_info;
  const lt = result.learned_times;
  if (!info || !lt) return null;
  const matchedPct = info.matched + info.unmatched > 0 ? info.matched / (info.matched + info.unmatched) : 0;
  const p = lt.punctuality;
  const b = p.back_to_back;
  const sugg = p.suggested_allowance;
  return (
    <div className="mt-4 rounded-xl bg-hover px-4 py-3 text-sm" data-testid="visit-times-preview">
      <h3 className="mb-2 text-sm font-semibold">Learned from visit times</h3>
      <ul className="space-y-1">
        <li>
          {lt.source_weeks.length} week{lt.source_weeks.length === 1 ? "" : "s"} of visit times, {info.rows} rows. {pct(matchedPct)} matched to a booking ({info.matched} matched, {info.unmatched} not).
        </li>
        <li>{info.pairs_learned} client pair{info.pairs_learned === 1 ? "" : "s"} with learned travel (seen at least 3 times).</li>
        <li>{info.overruns_learned} visit{info.overruns_learned === 1 ? "" : "s"} that regularly overrun and would get a buffer before the carer&apos;s next visit.</li>
        {lt.peak_extra.length > 0 && <li>{lt.peak_extra.length} slow-period figure{lt.peak_extra.length === 1 ? "" : "s"} (extra travel time at busy times).</li>}
        {p.n > 0 && (
          <li>
            Arrival times ({p.n} visits): median {mins(p.median)} after the booked start; {pct(p.within_10)} within 10 min, {pct(p.within_15)} within 15 min.
          </li>
        )}
        <li>{info.missed} missed visit{info.missed === 1 ? "" : "s"} (not used for learning).</li>
      </ul>
      {b && sugg !== undefined && (
        <p className="mt-2">
          Real arrivals: {pct(b.within_15)} of {b.basis === "back_to_back" ? "back-to-back visits" : "visits"} within 15 min – suggested allowance {sugg} min. This is only a suggestion: the setting is in Settings &gt; Agency.
        </p>
      )}
      <p className="mt-2 text-muted">Booked visit lengths are never shortened. Nothing changes until you apply these figures, and they never change a care plan.</p>
      {info.matched === 0 && (
        <div className="mt-2">
          <Notice tone="warn" title="No visits matched">
            None of the visit times rows matched the bookings, so there is nothing to learn from. Check that the bookings cover the same weeks.
          </Notice>
        </div>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {applied ? (
          <Badge tone="ok">Applied</Badge>
        ) : (
          <>
            <Button variant="primary" onClick={() => onApply(lt)} disabled={info.matched === 0}>
              Apply learned times
            </Button>
            <Button onClick={onDismiss}>Don&apos;t apply</Button>
          </>
        )}
      </div>
    </div>
  );
}
