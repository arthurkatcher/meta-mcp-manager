"""Application factory: wire pool, catalog, admin, inbound OAuth, brand, edge HTTP."""

from __future__ import annotations

import logging
import mimetypes
from importlib import resources
from pathlib import Path

from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)

from meta_manager.admin.service import AdminService
from meta_manager.audit.logger import AuditLogger
from meta_manager.brand import pages as brand_pages
from meta_manager.catalog.indexer import ToolIndexer
from meta_manager.catalog.store import CatalogStore
from meta_manager.config.models import AppSettings
from meta_manager.config.persist import ConfigManager
from meta_manager.edge.auth import EdgeAuthMiddleware, parse_basic_auth, parse_form_body
from meta_manager.edge.auth_context import configure_auth_resolvers
from meta_manager.edge.mcp_server import create_meta_mcp
from meta_manager.edge.rate_limit import (
    AUTHORIZE_LIMITER,
    AUTHORIZE_PENDING_LIMITER,
    AUTHORIZE_POST_LIMITER,
    REGISTER_LIMITER,
    TOKEN_LIMITER,
    client_key,
)
from meta_manager.edge.security_headers import SecurityHeadersMiddleware
from meta_manager.oauth.flow import OAuthError, OAuthManager
from meta_manager.oauth.inbound_as import InboundAuthServer
from meta_manager.oauth.inbound_store import InboundOAuthStore
from meta_manager.oauth.vault import TokenVault
from meta_manager.runtime.pool import SessionPool

logger = logging.getLogger(__name__)


def _static_file(name: str) -> tuple[bytes, str] | None:
    """Load package static asset."""
    try:
        root = resources.files("meta_manager").joinpath("static")
        data = root.joinpath(name).read_bytes()
    except Exception:
        # Dev fallback: src layout
        p = Path(__file__).resolve().parent / "static" / name
        if not p.exists():
            return None
        data = p.read_bytes()
    ctype, _ = mimetypes.guess_type(name)
    if name.endswith(".svg"):
        ctype = "image/svg+xml"
    return data, ctype or "application/octet-stream"


class MetaApp:
    def __init__(self, settings: AppSettings):
        self.settings = settings
        data = Path(settings.data_dir)
        data.mkdir(parents=True, exist_ok=True)

        self.config_mgr = ConfigManager(settings.config_path)
        # One product SQLite file: catalog + activity + OAuth (many tables)
        from meta_manager.storage.database import open_meta_database

        self.db = open_meta_database(data)
        self.store = CatalogStore(self.db.path, conn=self.db.conn)
        self.indexer = ToolIndexer()
        self.vault = TokenVault(
            self.db.path, conn=self.db.conn, key_dir=data
        )
        self.inbound_store = InboundOAuthStore(self.db.path, conn=self.db.conn)
        self.inbound_as = InboundAuthServer(self.inbound_store, settings)

        def _client_name(cid: str) -> str | None:
            c = self.inbound_store.get_client(cid)
            return c.client_name if c else None

        self.audit = AuditLogger(
            self.db.path,
            conn=self.db.conn,
            jsonl_path=data / "logs" / "audit.jsonl",
            client_name_lookup=_client_name,
        )

        public = settings.resolved_public_base_url()
        self.oauth = OAuthManager(
            self.vault,
            public_base_url=public,
            allow_private_urls=settings.allow_private_urls,
        )

        async def auth_header_provider(server_id: str):
            return await self.oauth.ensure_fresh_token(server_id)

        self.pool = SessionPool(
            self.store,
            self.indexer,
            self.audit,
            connect_concurrency=settings.connect_concurrency,
            auth_header_provider=auth_header_provider,
            allow_private_urls=settings.allow_private_urls,
        )
        self.admin = AdminService(
            self.config_mgr,
            self.pool,
            self.oauth,
            strict_stdio=settings.strict_stdio,
            stdio_allow_prefixes=settings.stdio_allow_prefixes,
            allow_private_urls=settings.allow_private_urls,
        )
        self.mcp = create_meta_mcp(
            self.pool,
            self.store,
            self.indexer,
            settings,
            admin=self.admin,
            audit=self.audit,
        )
        configure_auth_resolvers(
            api_key=settings.api_key,
            inbound_as=self.inbound_as if settings.oauth_enabled else None,
            expected_resource=self.inbound_as.resource,
        )
        self._register_http_routes()

    def _register_http_routes(self) -> None:
        meta = self

        def base() -> str:
            return meta.settings.resolved_public_base_url()

        @self.mcp.custom_route("/health", methods=["GET"])
        async def health(_: Request) -> JSONResponse:
            return JSONResponse(
                {
                    "status": "ok",
                    **meta.store.stats(),
                    "activity": meta.audit.stats(),
                    "database": str(meta.db.path),
                    "schema_version": meta.db.version,
                    "public_base_url": base(),
                    "oauth_redirect_uri": meta.oauth.redirect_uri,
                    "inbound_oauth_enabled": meta.settings.oauth_enabled,
                    "mcp_resource": meta.inbound_as.resource,
                    "authorization_server": meta.inbound_as.issuer,
                    "logo_uri": f"{base()}/static/logo.svg",
                }
            )

        @self.mcp.custom_route("/", methods=["GET"])
        async def root(_: Request) -> HTMLResponse:
            return HTMLResponse(
                brand_pages.home_page(base(), stats=meta.store.stats())
            )

        @self.mcp.custom_route("/docs", methods=["GET"])
        async def docs(_: Request) -> HTMLResponse:
            return HTMLResponse(brand_pages.docs_page(base()))

        @self.mcp.custom_route("/legal/terms", methods=["GET"])
        async def terms(_: Request) -> HTMLResponse:
            return HTMLResponse(brand_pages.terms_page(base()))

        @self.mcp.custom_route("/legal/privacy", methods=["GET"])
        async def privacy(_: Request) -> HTMLResponse:
            return HTMLResponse(brand_pages.privacy_page(base()))

        @self.mcp.custom_route("/brand", methods=["GET"])
        async def brand(_: Request) -> HTMLResponse:
            return HTMLResponse(brand_pages.brand_page(base()))

        @self.mcp.custom_route("/static/{name:path}", methods=["GET"])
        async def static_asset(request: Request) -> Response:
            name = request.path_params.get("name", "")
            # prevent path traversal
            name = Path(name).name
            if name not in ("logo.svg", "favicon.svg"):
                return PlainTextResponse("Not found", status_code=404)
            loaded = _static_file(name)
            if not loaded:
                return PlainTextResponse("Not found", status_code=404)
            data, ctype = loaded
            return Response(
                data,
                media_type=ctype,
                headers={
                    "Cache-Control": "public, max-age=86400",
                },
            )

        # --- Inbound OAuth metadata ---
        @self.mcp.custom_route("/.well-known/oauth-protected-resource", methods=["GET"])
        async def prm(_: Request) -> JSONResponse:
            return JSONResponse(meta.inbound_as.protected_resource_metadata())

        @self.mcp.custom_route(
            "/.well-known/oauth-protected-resource/mcp", methods=["GET"]
        )
        async def prm_mcp(_: Request) -> JSONResponse:
            return JSONResponse(meta.inbound_as.protected_resource_metadata())

        @self.mcp.custom_route(
            "/.well-known/oauth-authorization-server", methods=["GET"]
        )
        async def as_meta(_: Request) -> JSONResponse:
            return JSONResponse(meta.inbound_as.authorization_server_metadata())

        @self.mcp.custom_route("/.well-known/openid-configuration", methods=["GET"])
        async def oidc_meta(_: Request) -> JSONResponse:
            return JSONResponse(meta.inbound_as.authorization_server_metadata())

        @self.mcp.custom_route("/oauth/register", methods=["POST"])
        async def oauth_register(request: Request) -> JSONResponse:
            ip = request.client.host if request.client else "unknown"
            if not REGISTER_LIMITER.allow(client_key(ip)):
                return JSONResponse(
                    {"error": "slow_down", "error_description": "rate limit exceeded"},
                    status_code=429,
                )
            try:
                body = await request.json()
            except Exception:
                return JSONResponse(
                    {"error": "invalid_client_metadata"}, status_code=400
                )
            # Registration token: Authorization Bearer or body.registration_access_token
            reg_tok = None
            auth_h = request.headers.get("authorization") or ""
            if auth_h.lower().startswith("bearer "):
                reg_tok = auth_h[7:].strip()
            if isinstance(body, dict) and body.get("registration_access_token"):
                reg_tok = str(body.get("registration_access_token"))
            try:
                out = meta.inbound_as.register_client(
                    body if isinstance(body, dict) else {},
                    registration_token=reg_tok,
                )
                return JSONResponse(out, status_code=201)
            except PermissionError as e:
                return JSONResponse(
                    {
                        "error": "invalid_token",
                        "error_description": str(e),
                    },
                    status_code=401,
                )
            except ValueError as e:
                return JSONResponse(
                    {
                        "error": "invalid_client_metadata",
                        "error_description": str(e),
                    },
                    status_code=400,
                )

        @self.mcp.custom_route("/oauth/authorize", methods=["GET"])
        async def oauth_authorize_get(
            request: Request,
        ) -> HTMLResponse | JSONResponse:
            ip = request.client.host if request.client else "unknown"
            if not AUTHORIZE_LIMITER.allow(client_key(ip)):
                return JSONResponse(
                    {"error": "slow_down", "error_description": "rate limit exceeded"},
                    status_code=429,
                )
            params = {k: v for k, v in request.query_params.items()}
            ctx = meta.inbound_as.begin_authorize(params)
            if "error" in ctx:
                return JSONResponse(ctx, status_code=400)
            return HTMLResponse(
                brand_pages.consent_html(
                    pending_id=ctx["pending_id"],
                    client_name=ctx["client_name"],
                    scopes=ctx["scopes"],
                    base_url=base(),
                )
            )

        @self.mcp.custom_route("/oauth/authorize", methods=["POST"])
        async def oauth_authorize_post(
            request: Request,
        ) -> HTMLResponse | RedirectResponse | JSONResponse:
            ip = request.client.host if request.client else "unknown"
            if not AUTHORIZE_POST_LIMITER.allow(client_key(ip, "post")):
                return JSONResponse(
                    {"error": "slow_down", "error_description": "rate limit exceeded"},
                    status_code=429,
                )
            body = await request.body()
            form = parse_form_body(body)
            pending_id = form.get("pending_id") or ""
            if pending_id and not AUTHORIZE_PENDING_LIMITER.allow(
                client_key(f"pending:{pending_id}")
            ):
                return JSONResponse(
                    {
                        "error": "access_denied",
                        "error_description": "Too many attempts for this session",
                    },
                    status_code=429,
                )
            decision = form.get("decision") or "deny"
            password = form.get("password") or ""
            result = meta.inbound_as.complete_authorize(
                pending_id,
                password=password,
                approved=decision == "approve",
            )
            if result.get("redirect"):
                return RedirectResponse(result["redirect"], status_code=302)
            if result.get("retry"):
                return HTMLResponse(
                    brand_pages.consent_html(
                        pending_id=result["pending_id"],
                        client_name=result.get("client_name") or "client",
                        scopes=result.get("scopes") or [],
                        base_url=base(),
                        error=result.get("error_description") or "Invalid password",
                    ),
                    status_code=401,
                )
            if result.get("session_gone"):
                return HTMLResponse(
                    brand_pages.session_gone_html(base_url=base()),
                    status_code=400,
                )
            return JSONResponse(result, status_code=400)

        @self.mcp.custom_route("/oauth/token", methods=["POST"])
        async def oauth_token(request: Request) -> JSONResponse:
            ip = request.client.host if request.client else "unknown"
            if not TOKEN_LIMITER.allow(client_key(ip)):
                return JSONResponse(
                    {"error": "slow_down", "error_description": "rate limit exceeded"},
                    status_code=429,
                )
            body = await request.body()
            form = parse_form_body(body)
            basic = parse_basic_auth(request.headers.get("authorization", ""))
            result = meta.inbound_as.token(form, basic_auth=basic)
            status = 200 if "access_token" in result else 400
            return JSONResponse(result, status_code=status)

        # --- Outbound OAuth callback (Meta → upstream) ---
        @self.mcp.custom_route("/oauth/callback", methods=["GET"])
        async def oauth_callback(request: Request) -> HTMLResponse:
            from html import escape as html_escape

            params = request.query_params
            err = params.get("error")
            if err:
                desc = params.get("error_description", "")
                return HTMLResponse(
                    brand_pages._layout(
                        title="OAuth error",
                        body=(
                            f"<h1>OAuth error</h1>"
                            f"<p>{html_escape(err)}: {html_escape(desc)}</p>"
                        ),
                        base_url=base(),
                    ),
                    status_code=400,
                )
            code = params.get("code")
            state = params.get("state")
            if not code or not state:
                return HTMLResponse(
                    brand_pages._layout(
                        title="OAuth error",
                        body="<h1>Missing code/state</h1>",
                        base_url=base(),
                    ),
                    status_code=400,
                )
            try:
                result = await meta.oauth.handle_callback(code, state)
                await meta.admin.on_oauth_callback_success(result["server_id"])
                sid = html_escape(result["server_id"])
                return HTMLResponse(
                    brand_pages._layout(
                        title="Connected",
                        body=(
                            f"<h1>Connected</h1>"
                            f"<p>Upstream server <b>{sid}</b> authorized.</p>"
                            f"<p>You can close this tab and return to your agent.</p>"
                        ),
                        base_url=base(),
                    )
                )
            except OAuthError as e:
                return HTMLResponse(
                    brand_pages._layout(
                        title="OAuth failed",
                        body=f"<h1>OAuth failed</h1><p>{html_escape(str(e))}</p>",
                        base_url=base(),
                    ),
                    status_code=400,
                )
            except Exception as e:
                logger.exception("oauth callback")
                return HTMLResponse(
                    brand_pages._layout(
                        title="OAuth failed",
                        body=f"<h1>OAuth failed</h1><p>{html_escape(str(e))}</p>",
                        base_url=base(),
                    ),
                    status_code=500,
                )

    async def startup(self) -> None:
        path = self.settings.config_path
        logger.info("Loading config from %s", path)
        cfg = self.config_mgr.reload()
        await self.pool.load_config(cfg)
        # Maintenance: expire OAuth rows + activity retention
        try:
            self.inbound_store.purge_expired()
        except Exception:
            logger.debug("inbound purge failed", exc_info=True)
        days = self.settings.activity_retention_days
        if days > 0:
            try:
                n = self.audit.purge_older_than(days)
                if n:
                    logger.info("Purged %s activity rows older than %s days", n, days)
            except Exception:
                logger.debug("activity purge failed", exc_info=True)
        stats = self.store.stats()
        logger.info(
            "Ready. servers=%s tools=%s healthy=%s db=%s MCP=%s/mcp",
            stats["servers"],
            stats["tools"],
            stats["healthy"],
            self.db.path,
            self.settings.resolved_public_base_url(),
        )

    async def reload(self) -> dict:
        cfg = self.config_mgr.reload()
        await self.pool.reload(cfg)
        return self.store.stats()

    async def shutdown(self) -> None:
        await self.pool.close()
        # Shared MetaDatabase connection — close once via db
        self.store.close()
        self.inbound_store.close()
        self.audit.close()
        self.vault.close()
        self.db.close()

    def build_starlette(self):
        self.mcp.settings.streamable_http_path = "/mcp"
        self.mcp.settings.stateless_http = True
        self.mcp.settings.json_response = True
        try:
            self.mcp.settings.transport_security.enable_dns_rebinding_protection = False
        except Exception:
            pass

        app = self.mcp.streamable_http_app()
        original_lifespan = app.router.lifespan_context

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def lifespan(app_):
            if original_lifespan is not None:
                async with original_lifespan(app_):
                    await self.startup()
                    try:
                        yield
                    finally:
                        await self.shutdown()
            else:
                await self.startup()
                try:
                    yield
                finally:
                    await self.shutdown()

        app.router.lifespan_context = lifespan

        secured = EdgeAuthMiddleware(
            app,
            api_key=self.settings.api_key,
            require=self.settings.require_api_key,
            inbound_as=self.inbound_as if self.settings.oauth_enabled else None,
            public_base_url=self.settings.resolved_public_base_url(),
            allow_api_key=self.settings.allow_api_key_auth,
        )
        return SecurityHeadersMiddleware(secured)
