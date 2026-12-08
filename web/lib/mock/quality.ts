// Mock of POST /quality/visit-times (service/loidis_service/quality.py). Made-up numbers only.

import type { QualityGroup, QualityResult, QualityPunctuality } from "../types";

const pct = (n: number, d: number) => Math.round((1000 * n) / d) / 10;
function punct(counts: number[], median: number, p90: number): QualityPunctuality {
  const keys = [
    ["early_15", "15 or more minutes early"], ["early_6_14", "6 to 14 minutes early"], ["on_time", "within 5 minutes"],
    ["late_6_10", "6 to 10 minutes late"], ["late_11_15", "11 to 15 minutes late"], ["late_16_30", "16 to 30 minutes late"],
    ["late_over_30", "more than 30 minutes late"],
  ];
  const n = counts.reduce((a, b) => a + b, 0);
  return {
    n, median, p90,
    buckets: keys.map(([key, label], i) => ({ key, label, n: counts[i], pct: pct(counts[i], n) })),
    up_to_5: counts[0] + counts[1] + counts[2], up_to_10: counts[0] + counts[1] + counts[2] + counts[3],
    up_to_15: n - counts[5] - counts[6], late_over_15: counts[5] + counts[6], early_over_5: counts[0] + counts[1],
    late_over_15_pct: pct(counts[5] + counts[6], n),
  };
}
const group = (key: string, visits: number, arr: number, med: number, late: number, missed: number, short: number): QualityGroup => ({
  key, visits, with_arrival: arr, median: med, p90: med * 4, up_to_15_pct: pct(arr - late, arr), late_over_15: late, missed, shortened: short,
});

export function mockQuality(withPlan: boolean): QualityResult {
  const all = punct([12, 50, 150, 70, 55, 50, 20], 4.2, 20);
  return {
    files: 1,
    period: { from: "2026-11-23", to: "2026-11-29" },
    counts: { rows: 1200, past: 520, future: 680, with_arrival: 407, missed: 9, no_checkin: 104, no_checkin_second_carer: 100, no_checkin_single: 4 },
    punctuality: all,
    back_to_back: {
      back_to_back: punct([6, 28, 80, 38, 36, 30, 12], 6.0, 22),
      other: punct([6, 22, 70, 32, 19, 20, 8], 3.0, 17),
      gap_minutes: 15,
    },
    duration: {
      n: 380, forgotten_checkouts: 17, median_diff: -3,
      buckets: [["shorter_over_10", "more than 10 minutes shorter", 46], ["shorter_6_10", "6 to 10 minutes shorter", 98], ["as_booked", "within 5 minutes of booked", 180], ["longer_6_10", "6 to 10 minutes longer", 26], ["longer_over_10", "more than 10 minutes longer", 30]]
        .map(([key, label, n]) => ({ key: key as string, label: label as string, n: n as number, pct: pct(n as number, 380) })),
      excluded_over_minutes: 90,
    },
    by_team: [group("Dorchester", 220, 160, 4.0, 30, 6, 40), group("Leeds", 200, 150, 5.0, 30, 2, 38), group("Weymouth", 100, 97, 3.5, 16, 1, 20)],
    by_day: [group("mon", 180, 140, 4, 25, 3, 45), group("tue", 170, 135, 4, 25, 3, 50), group("wed", 170, 132, 5, 26, 3, 47)],
    by_window: [group("07-10", 140, 105, 3, 14, 0, 30), group("10-14", 130, 100, 5, 22, 6, 40), group("14-18", 110, 85, 4, 18, 1, 28), group("18-23", 140, 117, 5, 22, 2, 30)],
    by_type: [group("Morning Visit", 180, 135, 4, 25, 3, 45), group("Lunch Visit", 110, 80, 5, 18, 3, 30), group("Tea Visit", 110, 85, 4, 15, 0, 25), group("Bed Visit", 120, 107, 4, 18, 3, 28)],
    visits: [],
    ...(withPlan ? { plan: { visits_with_arrival: 407, no_plan_found: 12, same_carer: 330, different_carer: 65, plan_visits: 1100 } } : {}),
  };
}
