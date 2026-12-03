import React from "react";
import { HelpCircle } from "lucide-react";

export function InfoTooltip({ text }: { text: string }) {
  return (
    <span className="relative inline-flex items-center group ml-1 align-middle">
      <HelpCircle className="w-3.5 h-3.5 text-slate-500 group-hover:text-indigo-400 cursor-help transition" />
      <span className="pointer-events-none opacity-0 group-hover:opacity-100 transition-opacity duration-150 absolute bottom-full left-1/2 -translate-x-1/2 mb-2 w-60 p-2.5 rounded-xl bg-[#090d16] border border-indigo-500/40 text-[11px] leading-relaxed text-slate-200 shadow-2xl z-50 font-normal normal-case tracking-normal">
        {text}
      </span>
    </span>
  );
}
