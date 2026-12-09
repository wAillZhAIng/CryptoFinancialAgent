"""Standalone production execution worker process (decoupled from FastAPI HTTP workers).

Run with:
    uv run python -m cryptoagent.worker
"""

from __future__ import annotations

import asyncio
import logging
import signal

from cryptoagent.core.config import assert_production_security_config, get_settings
from cryptoagent.core.crypto_vault import EnvelopeVault, LocalEnvelopeKeyProvider
from cryptoagent.core.database import (
    build_engine,
    build_sessionmaker,
    create_all_tables,
    seed_default_fee_policies,
)
from cryptoagent.core.logging import setup_logging
from cryptoagent.core.rate_limit import RateLimiter
from cryptoagent.modules.deposits.immutable_payment import verify_payment_integrity
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter
from cryptoagent.modules.exchange.paper import PaperExchangeAdapter
from cryptoagent.modules.execution.engine import ExecutionEngine
from cryptoagent.modules.market_data.hub import MarketDataHub

logger = logging.getLogger(__name__)


async def run_worker() -> None:
    setup_logging()
    cfg = get_settings().model_copy(update={"enable_background_loop": True})
    assert_production_security_config(cfg)
    verify_payment_integrity(cfg, raise_on_error=True)

    engine = build_engine(cfg.database_url)
    session_factory = build_sessionmaker(engine)
    vault = EnvelopeVault(LocalEnvelopeKeyProvider(cfg.local_kek_b64))
    market_hub = MarketDataHub(
        source_mode=cfg.market_data_source,
        exchange=cfg.market_data_exchange,
        proxy_url=cfg.ccxt_proxy_url,
        timeout_ms=cfg.ccxt_timeout_ms,
    )
    paper_adapter = PaperExchangeAdapter()
    cex_adapter = CcxtCexAdapter(
        timeout_ms=cfg.ccxt_timeout_ms,
        proxy_url=cfg.ccxt_proxy_url,
    )
    rate_limiter = RateLimiter(cfg.redis_url)
    exec_engine = ExecutionEngine(
        session_factory=session_factory,
        settings=cfg,
        vault=vault,
        market_hub=market_hub,
        paper_adapter=paper_adapter,
        cex_adapter=cex_adapter,
        rate_limiter=rate_limiter,
    )

    if cfg.database_url.startswith("sqlite"):
        await create_all_tables(engine)
    async with session_factory() as session:
        await seed_default_fee_policies(session)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    logger.info(
        "CryptoAgent standalone worker starting (env=%s, concurrency=%s)",
        cfg.app_env,
        cfg.worker_concurrency,
    )
    await exec_engine.start_background_loop()
    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        logger.info("CryptoAgent standalone worker shutting down...")
        await exec_engine.stop_background_loop()
        await rate_limiter.close()
        await engine.dispose()


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
