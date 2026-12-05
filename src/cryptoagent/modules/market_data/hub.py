"""Global singleton MarketDataHub shared across all tenants and bots."""

from __future__ import annotations

import logging
import math
import random
import time
import zlib
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

import ccxt.async_support as ccxt_async

logger = logging.getLogger(__name__)

_BUF_BARS = 1000
_MAX_HIST_BARS = 9000
_STEP_MAP = {"15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}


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
        raw_mode = source_mode.lower()
        self._source_mode = "simulated" if raw_mode == "synthetic" else raw_mode
        self._exchange = exchange.lower()
        self._proxy_url = proxy_url.strip()
        self._timeout_ms = timeout_ms
        self.active_source: str = "simulated"
        self._seeded_symbols: set[str] = set()
        self._live_backoff_until = 0.0
        self._last_ohlcv_slot: dict[str, int] = {}
        self._symbol_source: dict[str, str] = {}
        self._funding_latest: dict[str, Decimal] = {}
        self._funding_hist_cache: dict[tuple[str, int], tuple[float, dict[int, Decimal]]] = {}
        self._tf_cache: dict[tuple[str, str], tuple[float, list[CandleBar]]] = {}
        self._last_funding_poll = 0.0
        self.last_history_source: str = "simulated"
        self.last_history_bars: int = 0
        self.last_history_expected: int = 0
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
        self._hist_cache: dict[tuple[str, str, str, int], tuple[float, list[CandleBar]]] = {}
        self._core_symbols: set[str] = set(initial_prices.keys())

        for sym, target_price in initial_prices.items():
            self._init_symbol_series(sym, target_price, now)
            self._symbol_source[sym] = "simulated"

    def _init_symbol_series(self, sym: str, target_price: Decimal, now: datetime) -> None:
        # Build 96 historical 15m candles (24h) leading smoothly into target_price
        bar_step = 900  # 15m
        current_slot = int(now.timestamp()) // bar_step * bar_step
        start_price = (target_price * Decimal("0.982")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        candles: deque[CandleBar] = deque(maxlen=_BUF_BARS)
        history: deque[Decimal] = deque(maxlen=_BUF_BARS)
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

    # ------------------------------------------------------------------ helpers
    def _make_public_client(self, market_type: str = "spot"):
        cls_map = {
            "binance": ccxt_async.binance,
            "okx": ccxt_async.okx,
            "bybit": ccxt_async.bybit,
        }
        ex_cls = cls_map.get(self._exchange, ccxt_async.binance)
        cfg: dict[str, object] = {"enableRateLimit": True, "timeout": self._timeout_ms}
        options: dict[str, object] = {}
        if market_type == "perp":
            options["defaultType"] = "swap"
            if self._exchange == "binance":
                options["fetchMarkets"] = {"types": ["linear"]}
        elif self._exchange == "binance":
            options["fetchMarkets"] = {"types": ["spot"]}
        if options:
            cfg["options"] = options
        if self._proxy_url:
            cfg["aiohttp_proxy"] = self._proxy_url
        return ex_cls(cfg)

    @staticmethod
    def _rows_to_bars(rows: list[list[float]]) -> list[CandleBar]:
        return [
            CandleBar(
                time=int(row[0] // 1000),
                open=Decimal(str(row[1])).quantize(Decimal("0.01")),
                high=Decimal(str(row[2])).quantize(Decimal("0.01")),
                low=Decimal(str(row[3])).quantize(Decimal("0.01")),
                close=Decimal(str(row[4])).quantize(Decimal("0.01")),
                volume=Decimal(str(round(float(row[5]), 2))),
            )
            for row in rows
        ]

    def _mark_all_simulated(self) -> None:
        for sym in list(self._prices.keys()):
            self._symbol_source[sym] = "simulated"

    # ------------------------------------------------------------- public API
    def get_price(self, symbol: str) -> Decimal:
        sym = symbol.upper()
        if sym not in self._prices:
            self._init_symbol_series(sym, Decimal("100.00"), datetime.now(UTC))
            self._symbol_source[sym] = "simulated"
        return self._prices[sym]

    def is_known_symbol(self, symbol: str) -> bool:
        return symbol.upper() in self._core_symbols

    def symbol_source(self, symbol: str) -> str:
        return self._symbol_source.get(symbol.upper(), "simulated")

    def is_symbol_live_and_fresh(
        self, symbol: str, max_age_seconds: float = 90.0
    ) -> tuple[bool, str]:
        """Per-symbol fail-closed feed health: known, truly live, and recently updated."""
        sym = symbol.upper()
        if sym not in self._core_symbols:
            return False, "unknown_symbol"
        src = self._symbol_source.get(sym, "simulated")
        if not src.startswith("live_"):
            return False, f"source_{src}"
        updated = self._updated_at.get(sym)
        if updated is None:
            return False, "no_data"
        age = (datetime.now(UTC) - updated).total_seconds()
        if age > max_age_seconds:
            return False, f"stale_{int(age)}s"
        return True, src

    def get_history(self, symbol: str) -> list[Decimal]:
        sym = symbol.upper()
        self.get_price(sym)
        return list(self._history[sym])

    def get_funding_rate(self, symbol: str) -> Decimal:
        return self._funding_latest.get(symbol.upper(), Decimal("0.00012"))

    def get_candles(self, symbol: str, limit: int = 96) -> list[CandleBar]:
        sym = symbol.upper()
        self.get_price(sym)
        bars = list(self._candles[sym])
        return bars[-min(max(limit, 10), _BUF_BARS) :]

    def get_closed_candles(self, symbol: str, timeframe: str = "15m") -> list[CandleBar]:
        """Return only CLOSED candles aligned to UTC bucket boundaries for the timeframe."""
        from cryptoagent.modules.backtest.engine import resample_candles

        sym = symbol.upper()
        tf = timeframe.strip().lower()
        self.get_price(sym)
        step = _STEP_MAP.get(tf, 900)
        now_ts = int(datetime.now(UTC).timestamp())
        is_live = self._symbol_source.get(sym, "simulated").startswith("live_")

        if tf != "15m" and is_live:
            cached = self._tf_cache.get((sym, tf))
            if cached is not None and (time.monotonic() - cached[0]) < 600.0:
                native = [b for b in cached[1] if b.time + step <= now_ts]
                if native:
                    return native

        bars = list(self._candles[sym])
        if is_live and bars and bars[-1].time + 900 > now_ts:
            bars = bars[:-1]
        if tf == "15m":
            return bars
        return resample_candles(bars, tf)

    async def prefetch_timeframe(self, symbol: str, timeframe: str) -> None:
        """Pull native higher-timeframe candles in live mode so slow bots warm up correctly."""
        sym = symbol.upper()
        tf = timeframe.strip().lower()
        if tf == "15m" or tf not in _STEP_MAP or self._source_mode == "simulated":
            return
        if not self._symbol_source.get(sym, "simulated").startswith("live_"):
            return
        cached = self._tf_cache.get((sym, tf))
        if cached is not None and (time.monotonic() - cached[0]) < 60.0:
            return
        client = self._make_public_client("spot")
        try:
            rows = await client.fetch_ohlcv(sym, timeframe=tf, limit=300)
            if rows:
                self._tf_cache[(sym, tf)] = (time.monotonic(), self._rows_to_bars(rows))
        except Exception as exc:
            logger.info("prefetch_timeframe failed %s %s: %s", sym, tf, type(exc).__name__)
        finally:
            await client.close()

    async def fetch_historical_candles(
        self,
        symbol: str,
        *,
        timeframe: str = "15m",
        lookback_days: int = 7,
        market_type: str = "spot",
    ) -> list[CandleBar]:
        """Fetch up to 90D of historical candles (spot or perp) from CEX with honest fallback."""
        from cryptoagent.modules.backtest.engine import resample_candles

        sym = symbol.upper()
        tf = timeframe.strip().lower()
        step_sec = _STEP_MAP.get(tf)
        if step_sec is None:
            supported = ", ".join(sorted(_STEP_MAP.keys()))
            raise ValueError(f"Unsupported timeframe '{timeframe}'. Supported: {supported}")
        mtype = "perp" if market_type == "perp" else "spot"

        days = max(1, min(90, int(lookback_days)))
        target_bars = min(_MAX_HIST_BARS, max(24, int(days * 86400 // step_sec)))

        if self._source_mode == "simulated":
            self.last_history_source = "simulated"
            if days <= 2 and tf == "15m":
                return self.get_candles(sym, 240)
            return self._build_simulated_history(sym, step_sec, target_bars)

        cache_key = (sym, mtype, tf, days)
        now_mono = time.monotonic()
        cached = self._hist_cache.get(cache_key)
        if cached is not None and (now_mono - cached[0]) < 300.0:
            self.last_history_source = f"live_{self._exchange}_{mtype}"
            return list(cached[1])

        if now_mono < self._live_backoff_until:
            self.last_history_source = "simulated_backoff"
            return self._build_simulated_history(sym, step_sec, target_bars)

        client = self._make_public_client(mtype)
        ex_sym = f"{sym}:USDT" if mtype == "perp" else sym
        try:
            end_ms = int(datetime.now(UTC).timestamp() * 1000)
            cursor_ms = end_ms - target_bars * step_sec * 1000
            by_ts: dict[int, CandleBar] = {}
            for _ in range(10):
                batch = await client.fetch_ohlcv(
                    ex_sym, timeframe=tf, since=cursor_ms, limit=1000
                )
                if not batch:
                    break
                for bar in self._rows_to_bars(batch):
                    by_ts[bar.time] = bar
                last_ms = int(batch[-1][0])
                if len(batch) < 1000 or last_ms <= cursor_ms:
                    break
                cursor_ms = last_ms + step_sec * 1000
                if cursor_ms >= end_ms:
                    break

            now_ts = int(end_ms // 1000)
            bars = [by_ts[k] for k in sorted(by_ts.keys()) if k + step_sec <= now_ts]
            bars = bars[-target_bars:]
            if len(bars) >= 20:
                self._hist_cache[cache_key] = (now_mono, bars)
                self.last_history_source = f"live_{self._exchange}_{mtype}"
                self.last_history_bars = len(bars)
                self.last_history_expected = target_bars
                return list(bars)
        except Exception as exc:
            logger.info(
                "Historical OHLCV fetch failed for %s (%s %s %dd): %s",
                sym,
                mtype,
                tf,
                days,
                type(exc).__name__,
            )
            self._live_backoff_until = time.monotonic() + 60.0
        finally:
            await client.close()

        self.last_history_source = "simulated_fallback" if days > 2 else "cache_fallback"
        self.last_history_expected = target_bars
        if days > 2:
            sim_bars = self._build_simulated_history(sym, step_sec, target_bars)
            self.last_history_bars = len(sim_bars)
            return sim_bars
        cached_bars = resample_candles(self.get_candles(sym, 240), tf)
        self.last_history_bars = len(cached_bars)
        return cached_bars

    async def fetch_historical_funding_rates(
        self, symbol: str, *, lookback_days: int = 30
    ) -> dict[int, Decimal]:
        """8h funding rate history {utc_slot_sec: rate}. Falls back to deterministic series."""
        sym = symbol.upper()
        days = max(1, min(90, int(lookback_days)))
        if self._source_mode == "simulated":
            return self._simulated_funding(sym, days)
        key = (sym, days)
        now_mono = time.monotonic()
        cached = self._funding_hist_cache.get(key)
        if cached is not None and (now_mono - cached[0]) < 300.0:
            return dict(cached[1])
        if now_mono < self._live_backoff_until:
            return self._simulated_funding(sym, days)
        client = self._make_public_client("perp")
        try:
            since = int((datetime.now(UTC).timestamp() - days * 86400) * 1000)
            rows = await client.fetch_funding_rate_history(
                f"{sym}:USDT", since=since, limit=1000
            )
            out: dict[int, Decimal] = {}
            for r in rows or []:
                ts = int(r["timestamp"] // 1000)
                out[ts // 28800 * 28800] = Decimal(str(r["fundingRate"]))
            if out:
                self._funding_hist_cache[key] = (time.monotonic(), out)
                return dict(out)
        except Exception as exc:
            logger.info("Funding history fetch failed for %s: %s", sym, type(exc).__name__)
        finally:
            await client.close()
        return self._simulated_funding(sym, days)

    def _simulated_funding(self, sym: str, days: int) -> dict[int, Decimal]:
        slot = 28800
        end_slot = int(datetime.now(UTC).timestamp()) // slot * slot
        n = days * 3 + 3
        rng = random.Random(zlib.crc32(sym.encode()) & 0xFFFFFFFF)
        out: dict[int, Decimal] = {}
        for i in range(n):
            ts = end_slot - (n - 1 - i) * slot
            wave = 0.00005 * math.sin(i / 9.0)
            noise = rng.uniform(-0.00002, 0.00002)
            rate = 0.00012 + wave + noise
            if (i // 6) % 9 == 8:  # periodic negative-funding dips
                rate = -0.00004 + noise
            out[ts] = Decimal(str(round(rate, 8)))
        return out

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

    def set_price(self, symbol: str, price: Decimal) -> None:
        sym = symbol.upper()
        self.get_price(sym)
        q_price = price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        now = datetime.now(UTC)
        self._prices[sym] = q_price
        self._updated_at[sym] = now
        self._history[sym].append(q_price)
        self._update_latest_candle(sym, q_price, now)

    def _update_latest_candle(
        self, sym: str, price: Decimal, now: datetime, *, is_live: bool = False
    ) -> None:
        """Roll the forming 15m bar. Live feeds NEVER inject synthetic volume."""
        bar_step = 900
        slot = int(now.timestamp()) // bar_step * bar_step
        candles = self._candles[sym]
        if candles and candles[-1].time == slot:
            last = candles[-1]
            last.high = max(last.high, price)
            last.low = min(last.low, price)
            last.close = price
            if not is_live:
                last.volume = last.volume + Decimal(str(round(self._rng.uniform(0.5, 6.0), 2)))
        else:
            prev_close = candles[-1].close if candles else price
            next_ts = max(slot, (candles[-1].time + bar_step) if candles else slot)
            vol = (
                Decimal("0")
                if is_live
                else Decimal(str(round(self._rng.uniform(2.0, 25.0), 2)))
            )
            candles.append(
                CandleBar(
                    time=next_ts,
                    open=prev_close,
                    high=max(prev_close, price),
                    low=min(prev_close, price),
                    close=price,
                    volume=vol,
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

    async def _sync_ohlcv(self, client, symbols: list[str], cur_slot: int) -> None:
        for sym in symbols:
            seeded = sym in self._seeded_symbols
            if seeded and self._last_ohlcv_slot.get(sym, 0) >= cur_slot:
                continue
            try:
                ohlcv = await client.fetch_ohlcv(
                    sym, timeframe="15m", limit=100 if seeded else _BUF_BARS
                )
                if not ohlcv:
                    continue
                fresh = self._rows_to_bars(ohlcv)
                if not seeded:
                    # Replace synthetic bootstrap history wholesale with real exchange bars.
                    bars: deque[CandleBar] = deque(fresh, maxlen=_BUF_BARS)
                else:
                    merged = {b.time: b for b in self._candles[sym]}
                    for b in fresh:
                        merged[b.time] = b
                    bars = deque(
                        (merged[k] for k in sorted(merged.keys())), maxlen=_BUF_BARS
                    )
                self._candles[sym] = bars
                self._history[sym] = deque((b.close for b in bars), maxlen=_BUF_BARS)
                self._seeded_symbols.add(sym)
                self._last_ohlcv_slot[sym] = cur_slot
            except Exception:
                continue

    async def _poll_funding(self, symbols: list[str]) -> None:
        now_mono = time.monotonic()
        if now_mono - self._last_funding_poll < 900.0:
            return
        self._last_funding_poll = now_mono
        client = self._make_public_client("perp")
        try:
            for sym in symbols:
                if sym not in self._core_symbols:
                    continue
                try:
                    fr = await client.fetch_funding_rate(f"{sym}:USDT")
                    rate = fr.get("fundingRate")
                    if rate is not None:
                        self._funding_latest[sym] = Decimal(str(rate))
                except Exception:
                    continue
        except Exception:
            pass
        finally:
            await client.close()

    async def refresh_market_data(self) -> str:
        """Refresh prices from live CEX public API when enabled, with graceful offline fallback."""
        if self._source_mode == "simulated":
            self.active_source = "simulated"
            self.step_all()
            return self.active_source

        now_mono = time.monotonic()
        if now_mono < self._live_backoff_until:
            self.active_source = "simulated"
            self._mark_all_simulated()
            self.step_all()
            return self.active_source

        client = self._make_public_client("spot")
        try:
            symbols = list(self._prices.keys())
            tickers = await client.fetch_tickers(symbols)
            now = datetime.now(UTC)
            updated_any = False
            live_tag = f"live_{self._exchange}"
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
                self._update_latest_candle(sym, last_price, now, is_live=True)
                self._symbol_source[sym] = live_tag
                updated_any = True

            if updated_any:
                cur_slot = int(now.timestamp()) // 900 * 900
                await self._sync_ohlcv(client, symbols, cur_slot)
                self.active_source = live_tag
                try:
                    await self._poll_funding(symbols)
                except Exception:
                    pass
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
        self._mark_all_simulated()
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
