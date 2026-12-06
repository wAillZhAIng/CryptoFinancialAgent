"""FastAPI application entrypoint and lifecycle management."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from cryptoagent.api.deps import AppContainer
from cryptoagent.api.v1 import (
    routes_admin_ops,
    routes_auth,
    routes_billing,
    routes_bots,
    routes_keys,
    routes_m3,
    routes_p0_p1,
    routes_referral,
)
from cryptoagent.core.config import Settings, get_settings
from cryptoagent.core.crypto_vault import EnvelopeVault, LocalEnvelopeKeyProvider
from cryptoagent.core.database import (
    build_engine,
    build_sessionmaker,
    create_all_tables,
    seed_default_fee_policies,
)
from cryptoagent.core.logging import setup_logging
from cryptoagent.core.rate_limit import RateLimiter
from cryptoagent.modules.exchange.cex_ccxt import CcxtCexAdapter
from cryptoagent.modules.exchange.paper import PaperExchangeAdapter
from cryptoagent.modules.execution.engine import ExecutionEngine
from cryptoagent.modules.market_data.hub import MarketDataHub

_ROOT_DIR = Path(__file__).resolve().parents[2]
_FRONTEND_DIST = _ROOT_DIR / "frontend" / "dist"


def create_app(
    settings: Settings | None = None,
    *,
    cex_adapter: CcxtCexAdapter | None = None,
) -> FastAPI:
    setup_logging()
    cfg = settings or get_settings()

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
    resolved_cex_adapter = cex_adapter or CcxtCexAdapter(
        timeout_ms=cfg.ccxt_timeout_ms,
        proxy_url=cfg.ccxt_proxy_url,
    )
    rate_limiter = RateLimiter(cfg.redis_url)
    execution_engine = ExecutionEngine(
        session_factory=session_factory,
        settings=cfg,
        vault=vault,
        market_hub=market_hub,
        paper_adapter=paper_adapter,
        cex_adapter=resolved_cex_adapter,
        rate_limiter=rate_limiter,
    )
    container = AppContainer(
        settings=cfg,
        engine=engine,
        session_factory=session_factory,
        vault=vault,
        market_hub=market_hub,
        paper_adapter=paper_adapter,
        cex_adapter=resolved_cex_adapter,
        execution_engine=execution_engine,
        rate_limiter=rate_limiter,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if cfg.database_url.startswith("sqlite"):
            await create_all_tables(container.engine)
        async with container.session_factory() as session:
            await seed_default_fee_policies(session)
        await container.execution_engine.start_background_loop()
        try:
            yield
        finally:
            await container.execution_engine.stop_background_loop()
            await container.rate_limiter.close()
            await container.engine.dispose()

    app = FastAPI(
        title=cfg.app_name,
        version="0.2.0",
        lifespan=lifespan,
    )
    app.state.container = container

    allow_origins = cfg.cors_origins_list
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_credentials=allow_origins != ["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/v1/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "env": cfg.app_env,
            "mode": "m3_backtest_ai",
            "market_data_source": container.market_hub.active_source,
        }

    app.include_router(routes_auth.router, prefix="/api/v1")
    app.include_router(routes_keys.router, prefix="/api/v1")
    app.include_router(routes_billing.router, prefix="/api/v1")
    app.include_router(routes_bots.router, prefix="/api/v1")
    app.include_router(routes_referral.router, prefix="/api/v1")
    app.include_router(routes_m3.router, prefix="/api/v1")
    app.include_router(routes_p0_p1.router, prefix="/api/v1")
    app.include_router(routes_admin_ops.router, prefix="/api/v1")

    if (_FRONTEND_DIST / "index.html").exists():
        assets_dir = _FRONTEND_DIST / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/", include_in_schema=False)
        async def serve_spa_root() -> FileResponse:
            return FileResponse(_FRONTEND_DIST / "index.html")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa_fallback(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                from fastapi import HTTPException

                raise HTTPException(status_code=404, detail="Not found")
            candidate = _FRONTEND_DIST / full_path
            if candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(_FRONTEND_DIST / "index.html")

    return app


app = create_app()
