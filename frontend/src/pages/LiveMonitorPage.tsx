import { useEffect, useState } from "react";
import { Brain, OctagonX, Pause, Play, RefreshCw, ShieldAlert, Sparkles } from "lucide-react";
import { StatusBadge } from "../components/StatusBadge";
import { TradingChart } from "../components/TradingChart";
import { useI18n } from "../i18n/translations";
import {
  api,
  type AiThoughtLogItem,
  type BotInstance,
  type BotPosition,
  type Candle,
  type CreditAccount,
  type ExchangeAccount,
  type LedgerEntry,
  type Order,
} from "../lib/api";

export function LiveMonitorPage({
  bots,
  selectedBotId,
  onSelectBot,
  keys,
  creditAccount,
  orders,
  ledger,
  onRefresh,
  onToast,
}: {
  bots: BotInstance[];
  selectedBotId: string;
  onSelectBot: (id: string) => void;
  keys: ExchangeAccount[];
  creditAccount: CreditAccount | null;
  orders: Order[];
  ledger: LedgerEntry[];
  onRefresh: () => Promise<void>;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const { t } = useI18n();
  const bot = bots.find((b) => b.id === selectedBotId) || bots[0] || null;
  const exAcct = bot ? keys.find((k) => k.id === bot.exchange_account_id) : null;

  const [candles, setCandles] = useState<Candle[]>([]);
  const [position, setPosition] = useState<BotPosition | null>(null);
  const [thoughts, setThoughts] = useState<AiThoughtLogItem[]>([]);
  const [bottomTab, setBottomTab] = useState<"orders" | "thoughts" | "ledger">("orders");
  const [busy, setBusy] = useState(false);
  const [thinkingBusy, setThinkingBusy] = useState(false);

  const symbol = bot?.symbol || "BTC/USDT";

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const [c, th] = await Promise.all([
          api.candles(symbol, 96),
          api.listAiThoughts(bot?.id, 25),
        ]);
        if (active) {
          setCandles(c);
          setThoughts(th);
        }
        if (bot) {
          const p = await api.botPosition(bot.id);
          if (active) setPosition(p);
        }
      } catch {
        // ignore transient errors
      }
    }
    load();
    const timer = setInterval(load, 5000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [symbol, bot?.id, orders.length]);

  async function handleAskAiNow() {
    if (!bot) return;
    setThinkingBusy(true);
    try {
      const item = await api.triggerBotAiThink(bot.id);
      setThoughts((prev) => [item, ...prev.filter((x) => x.id !== item.id)]);
      onToast(
        `AI 盘面推演完成 (${item.provider === "cloud_llm" ? item.model_name : "量化多因子推理"} · ${item.latency_ms}ms)`,
        "ok"
      );
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "AI 推演失败", "err");
    } finally {
      setThinkingBusy(false);
    }
  }

  async function trigger(side: "buy" | "sell") {
    if (!bot) return;
    setBusy(true);
    try {
      const res = await api.triggerTick(bot.id, { force_side: side });
      if (res.executed) {
        onToast(
          `${side.toUpperCase()} FILLED · Broker=${res.broker_id_used || "-"} · Fee=${res.platform_fee_captured}`,
          "ok"
        );
      } else {
        onToast(`Blocked: ${res.reason} (state=${res.bot_state})`, "err");
      }
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Trigger failed", "err");
    } finally {
      setBusy(false);
    }
  }

  async function handleReconcile() {
    setBusy(true);
    try {
      const res = await api.reconcileOrders();
      onToast(
        `Reconcile: checked=${res.checked_orders}, updated=${res.updated_orders}, fills=${res.new_fills}`,
        res.errors > 0 ? "err" : "ok"
      );
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Reconcile failed", "err");
    } finally {
      setBusy(false);
    }
  }

  async function control(action: "start" | "stop" | "cancel" | "flatten" | "kill") {
    if (!bot) return;
    if (action === "flatten") {
      const ok = window.confirm(
        `确认紧急平仓 (Emergency Flatten) ${bot.symbol}？将撤销该机器人挂单并以 Reduce-Only 市价单平掉全部持仓后停止。`
      );
      if (!ok) return;
    }
    setBusy(true);
    try {
      if (action === "start") {
        await api.startBot(bot.id);
        onToast("Bot started", "ok");
      } else if (action === "stop") {
        await api.stopBot(bot.id);
        onToast("Bot stopped & open orders canceled", "ok");
      } else if (action === "cancel") {
        const res = await api.cancelBotOrders(bot.id);
        onToast(`Canceled ${res.canceled_count} open order(s) for this bot`, "ok");
      } else if (action === "flatten") {
        const res = await api.flattenBot(bot.id);
        onToast(`Emergency Flatten: ${res.reason} (flattened=${res.flattened})`, "ok");
      } else {
        await api.killBot(bot.id);
        onToast("Kill switch engaged (circuit_broken)", "ok");
      }
      await onRefresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Action failed", "err");
    } finally {
      setBusy(false);
    }
  }

  const avail = Number(creditAccount?.available_balance || 0);
  const thresh = Number(creditAccount?.reduce_only_threshold || 5);
  const watermarkPct = Math.min(100, Math.max(4, (avail / Math.max(thresh * 3, 1)) * 100));
  const botOrders = bot ? orders.filter((o) => o.bot_id === bot.id) : orders;
  const activeSubTitle = String(
    (bot?.params_json as Record<string, unknown> | undefined)?._ai_active_sub_title_zh ||
      (bot?.params_json as Record<string, unknown> | undefined)?._ai_active_sub_strategy ||
      ""
  );

  function verdictBadge(v: string, mult: string) {
    if (v === "VETO") {
      return (
        <span className="px-1.5 py-0.5 rounded text-[10px] font-bold bg-rose-500/20 text-rose-300 border border-rose-500/35">
          VETO · 一票否决
        </span>
      );
    }
    if (v === "SCALE_DOWN") {
      return (
        <span className="px-1.5 py-0.5 rounded text-[10px] font-bold bg-amber-500/20 text-amber-300 border border-amber-500/35">
          SCALE DOWN · {(Number(mult) * 100).toFixed(0)}% 仓位
        </span>
      );
    }
    if (v === "SWITCH_STRATEGY") {
      return (
        <span className="px-1.5 py-0.5 rounded text-[10px] font-bold bg-cyan-500/20 text-cyan-300 border border-cyan-500/35">
          AI 动态切武器
        </span>
      );
    }
    if (v === "HOLD_WAIT") {
      return (
        <span className="px-1.5 py-0.5 rounded text-[10px] font-bold bg-slate-700/60 text-slate-300 border border-slate-600/50">
          HOLD · 观望等待
        </span>
      );
    }
    return (
      <span className="px-1.5 py-0.5 rounded text-[10px] font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/35">
        APPROVE · 放行
      </span>
    );
  }

  return (
    /* Scheme A: High-density institutional trading terminal */
    <div className="space-y-4">
      {/* Terminal Top Header */}
      <div className="bg-[#0e131d] border border-[#1d2638] rounded-xl px-4 py-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <select
            value={bot?.id || ""}
            onChange={(e) => onSelectBot(e.target.value)}
            className="bg-[#0a0d12] border border-[#24304a] rounded-lg px-3 py-1.5 text-xs font-semibold text-slate-100 focus:outline-none"
          >
            {bots.length === 0 ? (
              <option value="">{t("noBotsYet")}</option>
            ) : (
              bots.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.symbol} · {b.strategy_name}
                </option>
              ))
            )}
          </select>
          {exAcct && (
            <span className="text-[11px] font-mono px-2.5 py-1 rounded-md bg-[#161e2e] border border-[#24304a] text-slate-300">
              {exAcct.exchange.toUpperCase()} · UID:{exAcct.exchange_uid}
            </span>
          )}
          {bot && (
            <span className="text-[11px] font-mono px-2 py-1 rounded-md bg-indigo-500/15 border border-indigo-500/30 text-indigo-300">
              {bot.market_type.toUpperCase()} · TF {bot.timeframe || "15m"}
            </span>
          )}
          {bot?.strategy_name === "ai_strategist" && (
            <span className="text-[11px] font-bold px-2.5 py-1 rounded-md bg-cyan-500/15 border border-cyan-500/35 text-cyan-300 inline-flex items-center gap-1">
              <Sparkles className="w-3 h-3" />
              AI 当前子武器：{activeSubTitle || "自动择时中"}
            </span>
          )}
          {bot && <StatusBadge value={bot.state} />}
        </div>

        {bot && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              disabled={thinkingBusy}
              onClick={handleAskAiNow}
              className="px-3 py-1.5 rounded-lg bg-cyan-600/25 hover:bg-cyan-600/40 border border-cyan-400/45 text-cyan-200 text-xs font-bold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Brain className={`w-3.5 h-3.5 ${thinkingBusy ? "animate-pulse" : ""}`} />
              {thinkingBusy ? "AI 思考中..." : "⚡ 让 AI 立即推演盘面"}
            </button>
            {bot.mode === "paper" && (
              <>
                <button
                  disabled={busy}
                  onClick={() => trigger("buy")}
                  className="px-3 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/35 border border-emerald-500/40 text-emerald-300 text-xs font-semibold cursor-pointer"
                >
                  {t("triggerBuy")}
                </button>
                <button
                  disabled={busy}
                  onClick={() => trigger("sell")}
                  className="px-3 py-1.5 rounded-lg bg-rose-600/20 hover:bg-rose-600/35 border border-rose-500/40 text-rose-300 text-xs font-semibold cursor-pointer"
                >
                  {t("triggerSell")}
                </button>
              </>
            )}
            <button
              disabled={busy}
              onClick={handleReconcile}
              className="px-3 py-1.5 rounded-lg bg-indigo-600/20 hover:bg-indigo-600/35 border border-indigo-500/40 text-indigo-300 text-xs font-semibold inline-flex items-center gap-1 cursor-pointer"
            >
              <RefreshCw className="w-3.5 h-3.5" />
              {t("btnReconcile")}
            </button>
            <button
              disabled={busy}
              onClick={() => control(bot.state === "running" ? "stop" : "start")}
              className="px-3 py-1.5 rounded-lg bg-[#192235] hover:bg-[#23304b] text-slate-200 text-xs font-semibold inline-flex items-center gap-1 cursor-pointer"
            >
              {bot.state === "running" ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
              {bot.state === "running" ? t("btnStop") : t("btnStart")}
            </button>
            <button
              disabled={busy}
              onClick={() => control("cancel")}
              className="px-3 py-1.5 rounded-lg bg-amber-600/20 hover:bg-amber-600/35 border border-amber-500/40 text-amber-300 text-xs font-semibold cursor-pointer"
            >
              Cancel Orders
            </button>
            <button
              disabled={busy}
              onClick={() => control("flatten")}
              className="px-3 py-1.5 rounded-lg bg-orange-600/25 hover:bg-orange-600/40 border border-orange-500/50 text-orange-200 text-xs font-semibold cursor-pointer"
            >
              Flatten
            </button>
            <button
              disabled={busy}
              onClick={() => control("kill")}
              className="px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-500 text-white text-xs font-bold inline-flex items-center gap-1 cursor-pointer"
            >
              <OctagonX className="w-3.5 h-3.5" />
              {t("btnKill")}
            </button>
          </div>
        )}
      </div>

      {/* Main 70 / 30 Trading Split */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-8 bg-[#0a0d12] border border-[#1d2638] rounded-xl overflow-hidden">
          <TradingChart candles={candles} orders={botOrders} symbol={symbol} />
        </div>

        <div className="lg:col-span-4 space-y-4">
          {/* Hard Risk Firewall & Position */}
          <div className="bg-[#0e131d] border border-[#1d2638] rounded-xl p-4 space-y-3.5">
            <h3 className="text-xs font-bold text-slate-100 flex items-center gap-1.5">
              <ShieldAlert className="w-4 h-4 text-emerald-400" />
              {t("hardRiskPosition")}
            </h3>

            <div className="grid grid-cols-3 gap-2 text-xs bg-[#0a0d12] border border-[#1a2233] rounded-lg p-2.5">
              <div>
                <div className="text-[10px] text-slate-400">{t("currentPosition")}</div>
                <div className="font-bold tabular-nums text-emerald-400">
                  {Number(position?.position_qty || 0).toFixed(4)}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-slate-400">{t("markPrice")}</div>
                <div className="font-bold tabular-nums text-slate-100">
                  ${Number(position?.mark_price || 0).toLocaleString()}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-slate-400">{t("notionalValue")}</div>
                <div className="font-bold tabular-nums text-slate-100">
                  ${Number(position?.notional_usd || 0).toLocaleString()}
                </div>
              </div>
            </div>

            {/* Reduce-Only Credit Watermark Bar */}
            <div>
              <div className="flex justify-between text-[11px] mb-1">
                <span className="text-slate-400">{t("reduceOnlyWatermark")}</span>
                <span
                  className={`font-semibold tabular-nums ${
                    avail < thresh ? "text-amber-400" : "text-emerald-400"
                  }`}
                >
                  {avail.toFixed(2)} / {thresh.toFixed(2)}
                </span>
              </div>
              <div className="relative h-2.5 rounded-full bg-[#0a0d12] border border-[#1d2638] overflow-hidden">
                <div
                  className={`h-full transition-all ${
                    avail < thresh
                      ? "bg-gradient-to-r from-amber-500 to-rose-500"
                      : "bg-gradient-to-r from-emerald-500 to-teal-400"
                  }`}
                  style={{ width: `${watermarkPct}%` }}
                />
                <div
                  className="absolute top-0 bottom-0 w-0.5 bg-amber-300"
                  style={{ left: "33%" }}
                  title="Reduce-Only Threshold"
                />
              </div>
              <div className="flex justify-between text-[10px] mt-1">
                <span className="text-amber-400">{t("reduceOnlyZone")}</span>
                <span className="text-emerald-400">{t("safeZone")}</span>
              </div>
            </div>
          </div>

          {/* Live AI Thought Stream Sidebar Card */}
          <div className="bg-[#0e131d] border border-cyan-500/30 rounded-xl p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-xs font-bold text-slate-100 flex items-center gap-1.5">
                <Brain className="w-4 h-4 text-cyan-400" />
                AI 实时思考与复核流
              </h3>
              {bot && (
                <button
                  type="button"
                  disabled={thinkingBusy}
                  onClick={handleAskAiNow}
                  className="text-[11px] font-semibold text-cyan-300 hover:text-cyan-200 cursor-pointer disabled:opacity-50"
                >
                  {thinkingBusy ? "推理中..." : "立即推演 →"}
                </button>
              )}
            </div>

            {thoughts.length === 0 ? (
              <div className="rounded-lg bg-[#0a0d12] border border-dashed border-[#222f46] p-3 text-[11px] text-slate-400 leading-relaxed">
                当机器人触发开仓信号或切换策略时，AI 信号复核官的真实盘面推理将在此实时滚动；您也可以点击上方「⚡ 让 AI 立即推演盘面」立即查看当前盘面思考。
              </div>
            ) : (
              <div className="space-y-2.5 max-h-[250px] overflow-y-auto pr-1">
                {thoughts.slice(0, 5).map((th) => (
                  <div
                    key={th.id}
                    className="rounded-lg bg-[#0a0d12] border border-[#1d273b] p-2.5 space-y-1.5 text-[11px]"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                      {verdictBadge(th.verdict, th.size_multiplier)}
                      <span
                        className={`px-1.5 py-0.5 rounded font-mono text-[10px] ${
                          th.provider === "cloud_llm"
                            ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/30"
                            : "bg-slate-800 text-slate-400"
                        }`}
                      >
                        {th.provider === "cloud_llm" ? `☁️ ${th.model_name}` : "量化多因子推理"} ·{" "}
                        {th.latency_ms}ms
                      </span>
                    </div>
                    <p className="text-slate-200 leading-relaxed">{th.thought_zh}</p>
                    <div className="flex items-center justify-between text-[10px] text-slate-500">
                      <span>
                        {th.stage === "PRE_TRADE_VET"
                          ? "开仓前信号复核"
                          : th.stage === "STRATEGIST_DISPATCH"
                            ? `AI 主理人派发: ${th.selected_sub_strategy}`
                            : "即时盘面深度推演"}
                      </span>
                      <span>{new Date(th.created_at).toLocaleTimeString()}</span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Bottom Tabbed Execution Table */}
      <div className="bg-[#0e131d] border border-[#1d2638] rounded-xl p-4">
        <div className="flex gap-4 border-b border-[#1d2638] pb-2.5 mb-3 text-xs font-semibold">
          {(
            [
              ["orders", t("tabOrders")],
              ["thoughts", `🧠 AI 思考与复核记录 (${thoughts.length})`],
              ["ledger", t("tabLedger")],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              onClick={() => setBottomTab(id)}
              className={`pb-1 border-b-2 transition cursor-pointer ${
                bottomTab === id
                  ? "border-indigo-500 text-slate-100"
                  : "border-transparent text-slate-400 hover:text-slate-200"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {bottomTab === "orders" && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs tabular-nums">
              <thead>
                <tr className="text-slate-400 border-b border-[#1a2234]">
                  <th className="py-2 pr-4">{t("colClientOrderId")}</th>
                  <th className="py-2 pr-4">{t("colSide")}</th>
                  <th className="py-2 pr-4">{t("colPrice")}</th>
                  <th className="py-2 pr-4">{t("colQty")}</th>
                  <th className="py-2 pr-4">{t("colFeeHeld")}</th>
                  <th className="py-2 pr-4">{t("colFeeCaptured")}</th>
                  <th className="py-2">{t("colStatus")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#151c2c]">
                {botOrders.map((o) => (
                  <tr key={o.id}>
                    <td className="py-2 pr-4 font-mono text-indigo-300">{o.client_order_id}</td>
                    <td className="py-2 pr-4">
                      <StatusBadge value={o.side} />
                    </td>
                    <td className="py-2 pr-4">
                      {o.avg_fill_price ? `$${Number(o.avg_fill_price).toFixed(2)}` : "-"}
                    </td>
                    <td className="py-2 pr-4">
                      {Number(o.filled_qty).toFixed(4)} / {Number(o.qty).toFixed(4)}
                    </td>
                    <td className="py-2 pr-4 text-amber-300">{Number(o.platform_fee_held).toFixed(6)}</td>
                    <td className="py-2 pr-4 text-sky-300">{Number(o.platform_fee_captured).toFixed(6)}</td>
                    <td className="py-2">
                      <StatusBadge value={o.status} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {bottomTab === "thoughts" && (
          <div className="space-y-2.5">
            {thoughts.length === 0 ? (
              <div className="text-xs text-slate-400 py-6 text-center">
                暂无 AI 思考记录，点击右上角「⚡ 让 AI 立即推演盘面」立即触发一次实时推理。
              </div>
            ) : (
              thoughts.map((th) => (
                <div
                  key={th.id}
                  className="rounded-xl bg-[#0a0d12] border border-[#1a2234] p-3 flex flex-col sm:flex-row sm:items-start justify-between gap-3 text-xs"
                >
                  <div className="space-y-1.5 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      {verdictBadge(th.verdict, th.size_multiplier)}
                      <span className="font-mono text-indigo-300">{th.symbol}</span>
                      <span className="text-slate-400">
                        {th.stage === "PRE_TRADE_VET"
                          ? "开仓前信号复核"
                          : th.stage === "STRATEGIST_DISPATCH"
                            ? `AI 主理人调度 (${th.selected_sub_strategy})`
                            : "即时盘面推演"}
                      </span>
                      <span
                        className={`px-2 py-0.5 rounded font-mono text-[10px] ${
                          th.provider === "cloud_llm"
                            ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/30"
                            : "bg-slate-800 text-slate-400"
                        }`}
                      >
                        {th.provider === "cloud_llm" ? `CLOUD AI · ${th.model_name}` : "QUANT 多因子兜底"} ·{" "}
                        {th.latency_ms}ms · 置信度 {(Number(th.confidence) * 100).toFixed(0)}%
                      </span>
                    </div>
                    <p className="text-slate-200 leading-relaxed">{th.thought_zh}</p>
                  </div>
                  <div className="text-[11px] text-slate-500 whitespace-nowrap">
                    {new Date(th.created_at).toLocaleString()}
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {bottomTab === "ledger" && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs tabular-nums">
              <thead>
                <tr className="text-slate-400 border-b border-[#1a2234]">
                  <th className="py-2 pr-4">{t("colType")}</th>
                  <th className="py-2 pr-4">{t("colAmount")}</th>
                  <th className="py-2 pr-4">{t("colBalAfter")}</th>
                  <th className="py-2 pr-4">{t("colFrozenAfter")}</th>
                  <th className="py-2 pr-4">{t("colBrokerId")}</th>
                  <th className="py-2">{t("colTime")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#151c2c]">
                {ledger.slice(0, 20).map((e) => (
                  <tr key={e.id}>
                    <td className="py-2 pr-4">
                      <StatusBadge value={e.entry_type} />
                    </td>
                    <td className="py-2 pr-4">{Number(e.amount).toFixed(6)}</td>
                    <td className="py-2 pr-4">{Number(e.balance_after).toFixed(4)}</td>
                    <td className="py-2 pr-4">{Number(e.frozen_after).toFixed(4)}</td>
                    <td className="py-2 pr-4 font-mono text-teal-300">{e.broker_id_used || "-"}</td>
                    <td className="py-2 text-slate-400">{new Date(e.created_at).toLocaleTimeString()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
