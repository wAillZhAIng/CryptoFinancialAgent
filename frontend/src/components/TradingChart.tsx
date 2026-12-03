import React, { useEffect, useRef } from "react";
import {
  ColorType,
  createChart,
  type CandlestickData,
  type IChartApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import type { Candle, Order } from "../lib/api";

function computeEma(candles: Candle[], period: number): { time: UTCTimestamp; value: number }[] {
  if (candles.length === 0) return [];
  const k = 2 / (period + 1);
  let ema = Number(candles[0].close);
  return candles.map((c, idx) => {
    const close = Number(c.close);
    ema = idx === 0 ? close : close * k + ema * (1 - k);
    return { time: c.time as UTCTimestamp, value: Number(ema.toFixed(2)) };
  });
}

export function TradingChart({
  candles,
  orders,
  symbol,
}: {
  candles: Candle[];
  orders: Order[];
  symbol: string;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || candles.length === 0) return;

    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: "#0a0d12" },
        textColor: "#8f9ec2",
        fontSize: 11,
      },
      grid: {
        vertLines: { color: "#171e2e" },
        horzLines: { color: "#171e2e" },
      },
      crosshair: {
        vertLine: { color: "#3b82f6", width: 1, style: 2 },
        horzLine: { color: "#3b82f6", width: 1, style: 2 },
      },
      rightPriceScale: { borderColor: "#1e2638" },
      timeScale: { borderColor: "#1e2638", timeVisible: true, secondsVisible: false },
      width: el.clientWidth,
      height: 380,
    });
    chartRef.current = chart;

    const candleSeries = chart.addCandlestickSeries({
      upColor: "#00c087",
      downColor: "#f6465d",
      borderUpColor: "#00c087",
      borderDownColor: "#f6465d",
      wickUpColor: "#00c087",
      wickDownColor: "#f6465d",
    });

    const data: CandlestickData<Time>[] = candles.map((c) => ({
      time: c.time as UTCTimestamp,
      open: Number(c.open),
      high: Number(c.high),
      low: Number(c.low),
      close: Number(c.close),
    }));
    candleSeries.setData(data);

    const ema20Series = chart.addLineSeries({
      color: "#22d3ee",
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
    });
    ema20Series.setData(computeEma(candles, 12));

    const ema50Series = chart.addLineSeries({
      color: "#f59e0b",
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
    });
    ema50Series.setData(computeEma(candles, 26));

    // Map filled orders for this symbol to nearest candle timestamps as B / S execution pins
    const symOrders = orders
      .filter((o) => o.symbol.toUpperCase() === symbol.toUpperCase() && o.status === "filled")
      .slice(0, 20)
      .reverse();

    const times = candles.map((c) => c.time);
    const markers: SeriesMarker<Time>[] = [];
    for (const ord of symOrders) {
      const orderTs = Math.floor(new Date(ord.created_at).getTime() / 1000);
      let nearest = times[times.length - 1];
      let bestDiff = Math.abs(nearest - orderTs);
      for (const ts of times) {
        const diff = Math.abs(ts - orderTs);
        if (diff < bestDiff) {
          bestDiff = diff;
          nearest = ts;
        }
      }
      const isBuy = ord.side.toLowerCase() === "buy";
      markers.push({
        time: nearest as UTCTimestamp,
        position: isBuy ? "belowBar" : "aboveBar",
        color: isBuy ? "#00c087" : "#f6465d",
        shape: isBuy ? "arrowUp" : "arrowDown",
        text: isBuy ? "B" : "S",
      });
    }
    markers.sort((a, b) => Number(a.time) - Number(b.time));
    candleSeries.setMarkers(markers);

    chart.timeScale().fitContent();

    const observer = new ResizeObserver(() => {
      if (el.clientWidth > 0) {
        chart.applyOptions({ width: el.clientWidth });
      }
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      chart.remove();
      chartRef.current = null;
    };
  }, [candles, orders, symbol]);

  return (
    <div className="relative w-full">
      <div className="flex items-center gap-4 px-3 py-2 text-xs text-slate-400 border-b border-[#1b2234]">
        <span className="font-semibold text-slate-100">{symbol} · 15m</span>
        <span className="text-cyan-400">EMA 12</span>
        <span className="text-amber-400">EMA 26</span>
        <span className="ml-auto text-[11px] text-slate-500">TradingView Lightweight Charts</span>
      </div>
      <div ref={containerRef} className="w-full h-[380px]" />
    </div>
  );
}
