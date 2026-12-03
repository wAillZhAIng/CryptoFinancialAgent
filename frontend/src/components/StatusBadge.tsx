import React from "react";

const STYLES: Record<string, string> = {
  running: "bg-emerald-500/15 text-emerald-400 border-emerald-500/30",
  active: "bg-emerald-500/15 text-emerald-400 border-emerald-500/30",
  filled: "bg-emerald-500/15 text-emerald-400 border-emerald-500/30",
  TOPUP: "bg-emerald-500/15 text-emerald-400 border-emerald-500/30",
  REBATE_TRANSFER: "bg-teal-500/15 text-teal-300 border-teal-500/30",
  REBATE_EARN: "bg-emerald-500/15 text-emerald-400 border-emerald-500/30",
  TRANSFER_TO_CREDITS: "bg-indigo-500/15 text-indigo-300 border-indigo-500/30",
  buy: "bg-emerald-500/15 text-emerald-400 border-emerald-500/30",
  reduce_only: "bg-amber-500/15 text-amber-400 border-amber-500/30",
  HOLD: "bg-amber-500/15 text-amber-400 border-amber-500/30",
  CAPTURE: "bg-sky-500/15 text-sky-400 border-sky-500/30",
  RELEASE: "bg-slate-500/15 text-slate-300 border-slate-500/30",
  circuit_broken: "bg-rose-500/15 text-rose-400 border-rose-500/30",
  rejected: "bg-rose-500/15 text-rose-400 border-rose-500/30",
  revoked: "bg-rose-500/15 text-rose-400 border-rose-500/30",
  sell: "bg-rose-500/15 text-rose-400 border-rose-500/30",
  stopped: "bg-slate-500/15 text-slate-300 border-slate-500/30",
};

export function StatusBadge({ value }: { value: string }) {
  const cls = STYLES[value] || STYLES[value.toLowerCase()] || STYLES.stopped;
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold uppercase tracking-wide border ${cls}`}
    >
      {value}
    </span>
  );
}
