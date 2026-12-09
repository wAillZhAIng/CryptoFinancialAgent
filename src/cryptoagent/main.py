"""FastAPI application entrypoint and hardened lifecycle management."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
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
from cryptoagent.core.config import Settings, assert_production_security_config, get_settings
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

_ROOT_DIR = Path(__file__).resolve().parents[2]
_FRONTEND_DIST = _ROOT_DIR / "frontend" / "dist"
_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "object-src 'none'"
)


def create_app(
    settings: Settings | None = None,
    *,
    cex_adapter: CcxtCexAdapter | None = None,
) -> FastAPI:
    setup_logging()
    cfg = settings or get_settings()
    is_prod = cfg.app_env.strip().lower() == "production"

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
        assert_production_security_config(cfg)
        verify_payment_integrity(cfg, raise_on_error=True)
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
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
    )
    app.state.container = container

    allow_origins = cfg.cors_origins_list
    allowed_origin_hosts: set[str] = set()
    for orig in allow_origins:
        if orig != "*":
            parsed_orig = urlparse(orig)
            if parsed_orig.netloc:
                allowed_origin_hosts.add(parsed_orig.netloc.lower())

    @app.middleware("http")
    async def security_headers_and_csrf_middleware(
        request: Request,
        call_next,
    ) -> Response:
        # 1. Browser CSRF defense on state-changing API routes
        if (
            request.url.path.startswith("/api/")
            and request.method.upper() in _STATE_CHANGING_METHODS
        ):
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site and sec_fetch_site not in {"same-origin", "none"}:
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": {
                            "code": "csrf_blocked",
                            "message": (
                                f"Cross-site request blocked (Sec-Fetch-Site={sec_fetch_site})"
                            ),
                        }
                    },
                )
            origin_hdr = (request.headers.get("origin") or "").strip()
            if origin_hdr:
                parsed_o = urlparse(origin_hdr)
                o_host = parsed_o.netloc.lower()
                req_host = (request.headers.get("host") or "").strip().lower()
                if not o_host or (o_host != req_host and o_host not in allowed_origin_hosts):
                    return JSONResponse(
                        status_code=403,
                        content={
                            "detail": {
                                "code": "csrf_origin_mismatch",
                                "message": "Request Origin header does not match trusted host",
                            }
                        },
                    )

        response: Response = await call_next(request)
        # 2. Strict HTTP security headers on every response
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        response.headers.setdefault("Content-Security-Policy", _STRICT_CSP)
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_credentials=allow_origins != ["*"],
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Ops-Readonly-Token"],
    )

    @app.get("/api/v1/health", tags=["system"])
    async def health() -> dict[str, object]:
        integrity = verify_payment_integrity(cfg, raise_on_error=False)
        return {
            "status": "ok" if integrity.ok else "degraded",
            "env": cfg.app_env,
            "mode": "m3_backtest_ai",
            "sandbox_mode": cfg.is_sandbox_mode,
            "payment_integrity_ok": integrity.ok,
            "receiver_pinned": integrity.receiver_pinned,
            "qr_verified": integrity.qr_verified,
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
        dist_root = _FRONTEND_DIST.resolve()
        assets_dir = _FRONTEND_DIST / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/", include_in_schema=False)
        async def serve_spa_root() -> FileResponse:
            return FileResponse(dist_root / "index.html")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa_fallback(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not found")
            # Hardened path-traversal & dotfile defense
            clean_parts = Path(full_path).parts
            if any(p in {"", ".", ".."} or p.startswith(".") for p in clean_parts):
                return FileResponse(dist_root / "index.html")
            try:
                candidate = (dist_root / full_path).resolve(strict=False)
                if candidate.is_relative_to(dist_root) and candidate.is_file():
                    return FileResponse(candidate)
            except (OSError, ValueError):
                pass
            return FileResponse(dist_root / "index.html")

    return app


app = create_app()
