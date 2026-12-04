"""Global singleton MarketDataHub shared across all tenants and bots."""

from __future__ import annotations

import logging
import math
import random
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

import ccxt.async_support as ccxt_async

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TickerSnapshot:
    symbol: str
    price: Decimal
    change_24h_pct: Decimal
    source: str
    updated_at: datetime


@dataclass
class CandleBar:
    time: int  # UTC unix seconds (strictly ascending for TradingView Lightweight Charts)
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


class MarketDataHub:
    """Maintains a single shared price & OHLCV feed for all tenants (zero duplicate WS cost)."""

    def __init__(
        self,
        seed: int | None = 42,
        *,
        source_mode: str = "simulated",
        exchange: str = "binance",
        proxy_url: str = "",
        timeout_ms: int = 8000,
    ) -> None:
        self._rng = random.Random(seed)
        self._source_mode = source_mode.lower()
        self._exchange = exchange.lower()
        self._proxy_url = proxy_url.strip()
        self._timeout_ms = timeout_ms
        self.active_source: str = "simulated"
        self._seeded_symbols: set[str] = set()
        self._live_backoff_until = 0.0
        now = datetime.now(UTC)
        initial_prices: dict[str, Decimal] = {
            "BTC/USDT": Decimal("95000.00"),
            "ETH/USDT": Decimal("3400.00"),
            "SOL/USDT": Decimal("220.00"),
            "BNB/USDT": Decimal("680.00"),
        }
        self._open_24h: dict[str, Decimal] = {}
        self._prices: dict[str, Decimal] = {}
        self._updated_at: dict[str, datetime] = {}
        self._history: dict[str, deque[Decimal]] = {}
        self._candles: dict[str, deque[CandleBar]] = {}
        self._hist_cache: dict[tuple[str, str, int], tuple[float, list[CandleBar]]] = {}

        for sym, target_price in initial_prices.items():
            self._init_symbol_series(sym, target_price, now)

    def _init_symbol_series(self, sym: str, target_price: Decimal, now: datetime) -> None:
        # Build 96 historical 15m candles (24h) leading smoothly into target_price
        bar_step = 900  # 15m
        current_slot = int(now.timestamp()) // bar_step * bar_step
        start_price = (target_price * Decimal("0.982")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        candles: deque[CandleBar] = deque(maxlen=240)
        history: deque[Decimal] = deque(maxlen=240)
        prev_close = start_price

        for i in range(96):
            ts = current_slot - (95 - i) * bar_step
            drift = Decimal("0.0002") + Decimal(str(self._rng.uniform(-0.0032, 0.0034)))
            close = (
                target_price
                if i == 95
                else max(
                    Decimal("0.01"),
                    (prev_close * (Decimal("1") + drift)).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    ),
                )
            )
            wick_up = Decimal(str(self._rng.uniform(0.0005, 0.003)))
            wick_dn = Decimal(str(self._rng.uniform(0.0005, 0.003)))
            high = (max(prev_close, close) * (Decimal("1") + wick_up)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            low = max(
                Decimal("0.01"),
                (min(prev_close, close) * (Decimal("1") - wick_dn)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
            )
            vol = Decimal(str(round(self._rng.uniform(12.0, 180.0), 2)))
            candles.append(
                CandleBar(
                    time=ts,
                    open=prev_close,
                    high=high,
                    low=low,
                    close=close,
                    volume=vol,
                )
            )
            history.append(close)
            prev_close = close

        self._open_24h[sym] = start_price
        self._prices[sym] = target_price
        self._updated_at[sym] = now
        self._history[sym] = history
        self._candles[sym] = candles

    def get_price(self, symbol: str) -> Decimal:
        sym = symbol.upper()
        if sym not in self._prices:
            self._init_symbol_series(sym, Decimal("100.00"), datetime.now(UTC))
        return self._prices[sym]

    def get_history(self, symbol: str) -> list[Decimal]:
        sym = symbol.upper()
        self.get_price(sym)
        return list(self._history[sym])

    async def fetch_historical_candles(
        self,
        symbol: str,
        *,
        timeframe: str = "15m",
        lookback_days: int = 7,
    ) -> list[CandleBar]:
        """Fetch multi-day (up to 90D) historical candles from CEX or deterministic fallback."""
        from cryptoagent.modules.backtest.engine import resample_candles

        sym = symbol.upper()
        tf = timeframe.strip().lower()
        step_map = {"15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}
        step_sec = step_map.get(tf)
        if step_sec is None:
            supported = ", ".join(sorted(step_map.keys()))
            raise ValueError(f"Unsupported timeframe '{timeframe}'. Supported: {supported}")

        days = max(1, min(90, int(lookback_days)))
        target_bars = min(2500, max(24, int(days * 86400 // step_sec)))

        if self._source_mode == "simulated":
            if days <= 2 and tf == "15m":
                return self.get_candles(sym, 240)
            return self._build_simulated_history(sym, step_sec, target_bars)

        cache_key = (sym, tf, days)
        now_mono = time.monotonic()
        cached = self._hist_cache.get(cache_key)
        if cached is not None and (now_mono - cached[0]) < 300.0:
            return list(cached[1])

        cls_map = {
            "binance": ccxt_async.binance,
            "okx": ccxt_async.okx,
            "bybit": ccxt_async.bybit,
        }
        ex_cls = cls_map.get(self._exchange, ccxt_async.binance)
        cfg: dict[str, object] = {"enableRateLimit": True, "timeout": self._timeout_ms}
        if self._proxy_url:
            cfg["aiohttp_proxy"] = self._proxy_url

        client = ex_cls(cfg)
        try:
            end_ms = int(datetime.now(UTC).timestamp() * 1000)
            cursor_ms = end_ms - target_bars * step_sec * 1000
            by_ts: dict[int, CandleBar] = {}
            for _ in range(3):
                batch = await client.fetch_ohlcv(
                    sym, timeframe=tf, since=cursor_ms, limit=1000
                )
                if not batch:
                    break
                for row in batch:
                    ts_sec = int(row[0] // 1000)
                    by_ts[ts_sec] = CandleBar(
                        time=ts_sec,
                        open=Decimal(str(row[1])).quantize(Decimal("0.01")),
                        high=Decimal(str(row[2])).quantize(Decimal("0.01")),
                        low=Decimal(str(row[3])).quantize(Decimal("0.01")),
                        close=Decimal(str(row[4])).quantize(Decimal("0.01")),
                        volume=Decimal(str(round(float(row[5]), 2))),
                    )
                last_ms = int(batch[-1][0])
                if len(batch) < 1000 or last_ms <= cursor_ms:
                    break
                cursor_ms = last_ms + step_sec * 1000
                if cursor_ms >= end_ms:
                    break

            bars = [by_ts[k] for k in sorted(by_ts.keys())][-target_bars:]
            if len(bars) >= 20:
                self._hist_cache[cache_key] = (now_mono, bars)
                return list(bars)
        except Exception as exc:
            logger.info(
                "Historical OHLCV fetch failed for %s (%s %dd): %s",
                sym,
                tf,
                days,
                type(exc).__name__,
            )
        finally:
            await client.close()

        return resample_candles(self.get_candles(sym, 240), tf)

    def _build_simulated_history(
        self, sym: str, step_sec: int, target_bars: int
    ) -> list[CandleBar]:
        now = datetime.now(UTC)
        end_slot = int(now.timestamp()) // step_sec * step_sec
        end_price = self.get_price(sym)
        rng = random.Random(hash((sym, step_sec, target_bars)) & 0xFFFFFFFF)
        bars: list[CandleBar] = []
        price = (end_price * Decimal("0.94")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        vol_scale = Decimal(str(math.sqrt(step_sec / 900.0)))
        for i in range(target_bars):
            ts = end_slot - (target_bars - 1 - i) * step_sec
            drift = Decimal("0.0001") + Decimal(str(rng.uniform(-0.0045, 0.0047))) * vol_scale
            close = (
                end_price
                if i == target_bars - 1
                else max(
                    Decimal("0.01"),
                    (price * (Decimal("1") + drift)).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    ),
                )
            )
            wick = Decimal(str(rng.uniform(0.0008, 0.004))) * vol_scale
            high = (max(price, close) * (Decimal("1") + wick)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            low = max(
                Decimal("0.01"),
                (min(price, close) * (Decimal("1") - wick)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
            )
            bars.append(
                CandleBar(
                    time=ts,
                    open=price,
                    high=high,
                    low=low,
                    close=close,
                    volume=Decimal(str(round(rng.uniform(15.0, 220.0), 2))),
                )
            )
            price = close
        return bars

    def get_candles(self, symbol: str, limit: int = 96) -> list[CandleBar]:
        sym = symbol.upper()
        self.get_price(sym)
        bars = list(self._candles[sym])
        return bars[-min(max(limit, 10), 240) :]

    def set_price(self, symbol: str, price: Decimal) -> None:
        sym = symbol.upper()
        self.get_price(sym)
        q_price = price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        now = datetime.now(UTC)
        self._prices[sym] = q_price
        self._updated_at[sym] = now
        self._history[sym].append(q_price)
        self._update_latest_candle(sym, q_price, now)

    def _update_latest_candle(self, sym: str, price: Decimal, now: datetime) -> None:
        bar_step = 900
        slot = int(now.timestamp()) // bar_step * bar_step
        candles = self._candles[sym]
        if candles and candles[-1].time == slot:
            last = candles[-1]
            last.high = max(last.high, price)
            last.low = min(last.low, price)
            last.close = price
            last.volume = (last.volume + Decimal(str(round(self._rng.uniform(0.5, 6.0), 2))))
        else:
            prev_close = candles[-1].close if candles else price
            next_ts = max(slot, (candles[-1].time + bar_step) if candles else slot)
            candles.append(
                CandleBar(
                    time=next_ts,
                    open=prev_close,
                    high=max(prev_close, price),
                    low=min(prev_close, price),
                    close=price,
                    volume=Decimal(str(round(self._rng.uniform(2.0, 25.0), 2))),
                )
            )

    def step_all(self) -> dict[str, Decimal]:
        """Advance simulated CEX prices by one tick (bounded +/-0.35% volatility)."""
        now = datetime.now(UTC)
        for sym, current in list(self._prices.items()):
            pct_move = Decimal(str(self._rng.uniform(-0.0035, 0.0035)))
            next_price = max(
                Decimal("0.01"),
                (current * (Decimal("1") + pct_move)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
            )
            self._prices[sym] = next_price
            self._updated_at[sym] = now
            self._history[sym].append(next_price)
            self._update_latest_candle(sym, next_price, now)
        return dict(self._prices)

    async def refresh_market_data(self) -> str:
        """Refresh prices from live CEX public API when enabled, with graceful offline fallback."""
        if self._source_mode == "simulated":
            self.active_source = "simulated"
            self.step_all()
            return self.active_source

        now_mono = time.monotonic()
        if now_mono < self._live_backoff_until:
            self.active_source = "simulated"
            self.step_all()
            return self.active_source

        cls_map = {
            "binance": ccxt_async.binance,
            "okx": ccxt_async.okx,
            "bybit": ccxt_async.bybit,
        }
        ex_cls = cls_map.get(self._exchange, ccxt_async.binance)
        cfg: dict[str, object] = {"enableRateLimit": True, "timeout": self._timeout_ms}
        if self._proxy_url:
            cfg["aiohttp_proxy"] = self._proxy_url

        client = ex_cls(cfg)
        try:
            symbols = list(self._prices.keys())
            tickers = await client.fetch_tickers(symbols)
            now = datetime.now(UTC)
            updated_any = False
            for sym in symbols:
                tk = tickers.get(sym)
                if not tk or not tk.get("last"):
                    continue
                last_price = Decimal(str(tk["last"])).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                pct = tk.get("percentage")
                if pct is not None:
                    pct_dec = Decimal(str(pct))
                    denom = Decimal("1") + (pct_dec / Decimal("100"))
                    if denom > 0:
                        self._open_24h[sym] = (last_price / denom).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                self._prices[sym] = last_price
                self._updated_at[sym] = now
                self._history[sym].append(last_price)
                self._update_latest_candle(sym, last_price, now)
                updated_any = True

            if updated_any:
                for sym in symbols:
                    if sym in self._seeded_symbols:
                        continue
                    try:
                        ohlcv = await client.fetch_ohlcv(sym, timeframe="15m", limit=240)
                        if ohlcv:
                            bars: deque[CandleBar] = deque(maxlen=240)
                            for row in ohlcv:
                                bars.append(
                                    CandleBar(
                                        time=int(row[0] // 1000),
                                        open=Decimal(str(row[1])).quantize(Decimal("0.01")),
                                        high=Decimal(str(row[2])).quantize(Decimal("0.01")),
                                        low=Decimal(str(row[3])).quantize(Decimal("0.01")),
                                        close=Decimal(str(row[4])).quantize(Decimal("0.01")),
                                        volume=Decimal(str(round(float(row[5]), 2))),
                                    )
                                )
                            self._candles[sym] = bars
                            # Replace synthetic bootstrap history with real closes so strategies
                            # never see a fake-vs-live price discontinuity.
                            self._history[sym] = deque((b.close for b in bars), maxlen=240)
                            self._seeded_symbols.add(sym)
                    except Exception:
                        continue

            if updated_any:
                self.active_source = f"live_{self._exchange}"
                return self.active_source
        except Exception as exc:
            logger.info(
                "Live CEX feed (%s) unavailable (%s); falling back to simulated feed for 60s",
                self._exchange,
                type(exc).__name__,
            )
            self._live_backoff_until = time.monotonic() + 60.0
        finally:
            await client.close()

        self.active_source = "simulated"
        self.step_all()
        return self.active_source

    def list_tickers(self) -> list[TickerSnapshot]:
        result: list[TickerSnapshot] = []
        for sym, price in sorted(self._prices.items()):
            base = self._open_24h.get(sym, price)
            pct = (
                ((price - base) / base * Decimal("100")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                if base > 0
                else Decimal("0.00")
            )
            result.append(
                TickerSnapshot(
                    symbol=sym,
                    price=price,
                    change_24h_pct=pct,
                    source=self.active_source,
                    updated_at=self._updated_at[sym],
                )
            )
        return result
