"""Local HTTP server for the graph viewer and the deterministic API.

The server is intentionally small and stdlib-only: it serves one HTML page,
its static assets, and the two JSON endpoints that page needs.  When the
opt-in API is enabled it also serves ``/api/v1`` — read-only retrieval routes,
plus token-guarded compare-and-swap writes that call the same functions as the
CLI.  When operations recording is enabled it also accepts token-guarded view
events on ``/api/ops/event``.  It never lists directories.  It binds to
loopback by default.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
import threading
import traceback
import webbrowser
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from graph_wiki import __version__
from graph_wiki.api import (
    API_POST_PATHS,
    API_PREFIX,
    API_WRITE_PATHS,
    MAX_BODY_BYTES,
    ApiError,
    ApiForbidden,
    ApiNotFound,
    ApiPayloadTooLarge,
    ApiService,
    LOOPBACK_HOSTS,
)
from graph_wiki.ops import (
    MAX_EVENT_BYTES,
    OPS_EVENT_PATH,
    OPS_TOKEN_HEADER,
    OpsError,
    OpsRecorder,
    VIEWER_OPS_HEADER,
    normalize_event,
)
from graph_wiki.viewer import (
    DEFAULT_PAGE_MAX_BYTES,
    GraphService,
    PageNotFound,
    ViewerError,
)

WEB_ROOT = Path(__file__).with_name("web")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}
# vis-network injects a small <style> element for its tooltip and controls.
# Inline styles are allowed; scripts stay locked to same-origin assets.
CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'none'"
)

# route -> (file under WEB_ROOT, content type, cache control)
STATIC_ROUTES: dict[str, tuple[str, str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8", "no-cache"),
    "/index.html": ("index.html", "text/html; charset=utf-8", "no-cache"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml", "public, max-age=86400"),
    "/static/app.js": (
        "app.js",
        "text/javascript; charset=utf-8",
        "public, max-age=3600",
    ),
    "/static/style.css": (
        "style.css",
        "text/css; charset=utf-8",
        "public, max-age=3600",
    ),
    "/static/vis-network.min.js": (
        "vendor/vis-network.min.js",
        "text/javascript; charset=utf-8",
        "public, max-age=86400",
    ),
}


@lru_cache(maxsize=16)
def _static_bytes(relative: str) -> bytes:
    return (WEB_ROOT / relative).read_bytes()


class ViewerHTTPServer(ThreadingHTTPServer):
    """Threaded server carrying the vault service and bind context."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        *,
        service: GraphService,
        verbose: bool = False,
        bound_host: str = "127.0.0.1",
        ops: OpsRecorder | None = None,
        api: ApiService | None = None,
    ) -> None:
        self.service = service
        self.verbose = verbose
        self.bound_host = bound_host
        self.ops = ops
        self.ops_token = ops.token if ops is not None else ""
        self.api = api
        super().__init__(server_address, handler_class)


class ViewerHandler(BaseHTTPRequestHandler):
    """Serve the viewer shell and its read-only JSON endpoints."""

    server_version = f"graph-wiki-viewer/{__version__}"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def version_string(self) -> str:
        return self.server_version

    # -- HTTP verbs -------------------------------------------------------

    def do_GET(self) -> None:
        self._handle(head=False)

    def do_HEAD(self) -> None:
        self._handle(head=True)

    def do_POST(self) -> None:
        if self._is_ops_route():
            self._handle_ops_event()
            return
        parsed = urlsplit(self.path)
        if parsed.path.startswith(API_PREFIX):
            self._handle_api("POST")
            return
        self._method_not_allowed()

    def do_PUT(self) -> None:
        self._method_not_allowed()

    def do_PATCH(self) -> None:
        self._method_not_allowed()

    def do_DELETE(self) -> None:
        self._method_not_allowed()

    def do_OPTIONS(self) -> None:
        if self._is_ops_route() and self.server.ops is not None:
            self._respond(HTTPStatus.NO_CONTENT, self._cors_headers(), b"", head=False)
            return
        self._method_not_allowed()

    # -- request plumbing -------------------------------------------------

    def log_message(self, format: str, *args: object) -> None:
        if getattr(self.server, "verbose", False):
            super().log_message(format, *args)

    def _handle(self, *, head: bool) -> None:
        try:
            status, headers, body = self._dispatch()
        except PageNotFound as exc:
            status = HTTPStatus.NOT_FOUND
            headers = {"Cache-Control": "no-cache"}
            body = _error_body("not_found", str(exc))
        except ViewerError as exc:
            status = HTTPStatus.BAD_REQUEST
            headers = {"Cache-Control": "no-cache"}
            body = _error_body("invalid_request", str(exc))
        except (ValueError, UnicodeError) as exc:
            status = HTTPStatus.BAD_REQUEST
            headers = {"Cache-Control": "no-cache"}
            body = _error_body("invalid_request", str(exc))
        except Exception as exc:  # pragma: no cover - defensive boundary
            if getattr(self.server, "verbose", False):
                traceback.print_exc()
            status = HTTPStatus.INTERNAL_SERVER_ERROR
            headers = {"Cache-Control": "no-store"}
            body = _error_body("internal_error", "the viewer could not read the vault")
            if not getattr(self.server, "verbose", False):
                print(f"graph-wiki viewer: {exc}", file=sys.stderr)

        self._maybe_record_view(status, head=head)
        self._respond(status, headers, body, head=head)

    def _is_ops_route(self) -> bool:
        return urlsplit(self.path).path == OPS_EVENT_PATH

    def _cors_headers(self) -> dict[str, str]:
        return {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": f"Content-Type, {OPS_TOKEN_HEADER}",
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Cache-Control": "no-store",
        }

    def _maybe_record_view(self, status: int, *, head: bool) -> None:
        if head or status != HTTPStatus.OK or self.server.ops is None:
            return
        parsed = urlsplit(self.path)
        if parsed.path != "/api/page":
            return
        client = (self.headers.get(VIEWER_OPS_HEADER) or "").strip()
        if not client:
            # API clients, curl, and copied API links do not carry a viewer
            # id, so they are not human views and must not inflate the count.
            return
        page_id = (parse_qs(parsed.query, keep_blank_values=True).get("id") or [""])[0].strip()
        if page_id.endswith(".md"):
            page_id = page_id[:-3]
        if not page_id:
            return
        try:
            self.server.ops.record_view(page_id, client)
        except Exception:
            pass

    def _handle_ops_event(self) -> None:
        if self.server.ops is None:
            self._respond(
                HTTPStatus.NOT_FOUND,
                {"Cache-Control": "no-store"},
                _error_body("not_found", "operations recording is disabled"),
                head=False,
            )
            return
        if not self._host_allowed():
            self._respond(
                HTTPStatus.FORBIDDEN,
                {"Cache-Control": "no-store"},
                _error_body("forbidden", "unexpected Host header"),
                head=False,
            )
            return
        token = (self.headers.get(OPS_TOKEN_HEADER) or "").strip()
        if not token or not hmac.compare_digest(token, self.server.ops_token):
            self._respond(
                HTTPStatus.FORBIDDEN,
                self._cors_headers(),
                _error_body("forbidden", "invalid operations token"),
                head=False,
            )
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0:
            self._respond(
                HTTPStatus.BAD_REQUEST,
                self._cors_headers(),
                _error_body("invalid_request", "Content-Length is required"),
                head=False,
            )
            return
        if length > MAX_EVENT_BYTES:
            self.close_connection = True
            self._respond(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                self._cors_headers(),
                _error_body("payload_too_large", "event payload is too large"),
                head=False,
            )
            return
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
            event = normalize_event(payload)
        except (UnicodeError, ValueError, OpsError) as exc:
            self._respond(
                HTTPStatus.BAD_REQUEST,
                self._cors_headers(),
                _error_body("invalid_request", str(exc)),
                head=False,
            )
            return
        graph = self.server.service.graph()
        known = {str(node.get("id")) for node in graph.get("nodes", [])}
        if event["page"] not in known:
            self._respond(
                HTTPStatus.BAD_REQUEST,
                self._cors_headers(),
                _error_body("invalid_request", f"unknown page: {event['page']}"),
                head=False,
            )
            return
        try:
            recorded = self.server.ops.record(
                event["event"], event["page"], event.get("client", ""), source=event["source"]
            )
        except Exception:
            recorded = False
        if not recorded:
            self._respond(
                HTTPStatus.SERVICE_UNAVAILABLE,
                self._cors_headers(),
                _error_body("recording_failed", "could not write the operations event"),
                head=False,
            )
            return
        self._respond(HTTPStatus.NO_CONTENT, self._cors_headers(), b"", head=False)

    # -- versioned API ----------------------------------------------------

    def _handle_api(self, method: str) -> None:
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        status, headers, body = self._api_response(method, parsed.path, query)
        self._respond(status, headers, body, head=False)

    def _api_response(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
    ) -> tuple[int, dict[str, str], bytes]:
        api = getattr(self.server, "api", None)
        if api is None:
            return (
                HTTPStatus.NOT_FOUND,
                {"Cache-Control": "no-store"},
                _error_body(
                    "not_found",
                    "the HTTP API is not enabled; start serve with --api",
                ),
            )
        try:
            if not self._host_allowed():
                raise ApiForbidden("unexpected Host header")
            self._require_api_token(api, path)
            if method == "GET":
                return self._api_get(api, path, query)
            return self._api_post(api, path)
        except ApiError as exc:
            return (
                exc.status,
                {"Cache-Control": "no-store"},
                _error_body(exc.code, str(exc)),
            )
        except PageNotFound as exc:
            return (
                HTTPStatus.NOT_FOUND,
                {"Cache-Control": "no-store"},
                _error_body("not_found", str(exc)),
            )
        except (ViewerError, ValueError, UnicodeError) as exc:
            return (
                HTTPStatus.BAD_REQUEST,
                {"Cache-Control": "no-store"},
                _error_body("invalid_request", str(exc)),
            )
        except Exception as exc:  # pragma: no cover - defensive boundary
            if getattr(self.server, "verbose", False):
                traceback.print_exc()
            else:
                print(f"graph-wiki api: {exc}", file=sys.stderr)
            return (
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"Cache-Control": "no-store"},
                _error_body("internal_error", "the API could not complete the request"),
            )

    def _api_get(
        self,
        api: ApiService,
        path: str,
        query: dict[str, list[str]],
    ) -> tuple[int, dict[str, str], bytes]:
        if path == "/api/v1/health":
            payload: Any = api.health()
        elif path == "/api/v1/graph":
            return self._graph_response()
        elif path == "/api/v1/page":
            return self._page_response(query)
        elif path == "/api/v1/hash":
            payload = api.read_hash(_query_value(query, "target"))
        elif path == "/api/v1/lint":
            payload = api.lint(strict_trust=_query_flag(query, "strict_trust"))
        else:
            raise ApiNotFound(f"unknown API route: {path}")
        return (
            HTTPStatus.OK,
            {
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-store",
            },
            _json_bytes(payload),
        )

    def _api_post(
        self,
        api: ApiService,
        path: str,
    ) -> tuple[int, dict[str, str], bytes]:
        if path not in API_POST_PATHS:
            raise ApiNotFound(f"unknown API route: {path}")
        payload = self._read_json_body()
        if path == "/api/v1/query":
            result = api.query(payload)
        elif path == "/api/v1/context-pack":
            result = api.context_pack(payload)
        elif path == "/api/v1/pages/write":
            result = api.page_write(payload)
        elif path == "/api/v1/pages/delete":
            result = api.page_delete(payload)
        else:
            result = api.special_write(payload)
        return (
            HTTPStatus.OK,
            {
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-store",
            },
            _json_bytes(result),
        )

    def _require_api_token(self, api: ApiService, path: str) -> None:
        if path in API_WRITE_PATHS and not api.write_enabled:
            # The service reports the clearer "writes are disabled" error;
            # there is no write path to guard yet.
            return
        required = path in API_WRITE_PATHS or self.server.bound_host not in LOOPBACK_HOSTS
        if not required:
            return
        if not api.token:
            raise ApiForbidden("the API token is not configured")
        header = (self.headers.get("Authorization") or "").strip()
        scheme, _, supplied = header.partition(" ")
        if scheme.lower() != "bearer" or not supplied.strip():
            raise ApiForbidden("a bearer token is required")
        if not hmac.compare_digest(supplied.strip(), api.token):
            raise ApiForbidden("invalid API token")

    def _read_json_body(self) -> dict[str, Any]:
        media_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            raise ApiError(
                "Content-Type must be application/json",
                code="unsupported_media_type",
                status=HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
            )
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise ApiError(
                "Content-Length is required",
                code="length_required",
                status=HTTPStatus.LENGTH_REQUIRED,
            )
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ApiError("invalid Content-Length") from exc
        if length <= 0:
            raise ApiError("request body is required")
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise ApiPayloadTooLarge(
                f"request body is larger than {MAX_BODY_BYTES} bytes"
            )
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError) as exc:
            raise ApiError("request body must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise ApiError("request body must be a JSON object")
        return payload

    def _dispatch(self) -> tuple[int, dict[str, str], bytes]:
        if not self._host_allowed():
            return (
                HTTPStatus.FORBIDDEN,
                {"Cache-Control": "no-store"},
                _error_body("forbidden", "unexpected Host header"),
            )

        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=True)

        if path == "/api/graph":
            return self._graph_response()
        if path == "/api/page":
            return self._page_response(query)
        if path.startswith(API_PREFIX):
            return self._api_response("GET", path, query)
        if path in STATIC_ROUTES:
            return self._static_response(path)
        if path == "/favicon.ico":
            return HTTPStatus.NO_CONTENT, {}, b""
        if path.startswith("/api/"):
            return (
                HTTPStatus.NOT_FOUND,
                {"Cache-Control": "no-cache"},
                _error_body("not_found", f"unknown API route: {path}"),
            )
        return (
            HTTPStatus.NOT_FOUND,
            {"Cache-Control": "no-store"},
            b"not found",
        )

    def _host_allowed(self) -> bool:
        bound = getattr(self.server, "bound_host", "")
        if bound not in LOOPBACK_HOSTS:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return True
        if host.startswith("["):
            hostname = host.split("]", 1)[0] + "]"
        elif host.count(":") == 1:
            hostname = host.split(":", 1)[0]
        else:
            hostname = host
        return hostname in LOOPBACK_HOSTS

    def _respond(
        self,
        status: int,
        headers: dict[str, str],
        body: bytes,
        *,
        head: bool,
    ) -> None:
        self.send_response(int(status))
        for key, value in {**SECURITY_HEADERS, **headers}.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head and body:
            self.wfile.write(body)

    def _method_not_allowed(self) -> None:
        body = _error_body(
            "method_not_allowed", "the viewer is read-only; use GET or HEAD"
        )
        # A rejected request may still carry a body.  Close the connection
        # instead of trying to parse it as the next keep-alive request.
        self.close_connection = True
        self._respond(
            HTTPStatus.METHOD_NOT_ALLOWED,
            {"Allow": "GET, HEAD", "Cache-Control": "no-store"},
            body,
            head=False,
        )

    # -- responses --------------------------------------------------------

    def _static_response(self, path: str) -> tuple[int, dict[str, str], bytes]:
        relative, content_type, cache_control = STATIC_ROUTES[path]
        try:
            body = _static_bytes(relative)
        except OSError as exc:
            raise RuntimeError(f"viewer asset is missing: {relative}") from exc
        headers = {
            "Content-Type": content_type,
            "Cache-Control": cache_control,
        }
        if content_type.startswith("text/html"):
            headers["Content-Security-Policy"] = CSP
        return HTTPStatus.OK, headers, body

    def _graph_response(self) -> tuple[int, dict[str, str], bytes]:
        payload = self.server.service.graph()
        body = _json_bytes(payload)
        etag = _quote_etag(payload["vault"]["fingerprint"])
        if self._matches_etag(etag):
            return HTTPStatus.NOT_MODIFIED, {"ETag": etag}, b""
        return (
            HTTPStatus.OK,
            {
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-cache",
                "ETag": etag,
            },
            body,
        )

    def _page_response(
        self, query: dict[str, list[str]]
    ) -> tuple[int, dict[str, str], bytes]:
        page_id = (query.get("id") or [""])[0].strip()
        if page_id.endswith(".md"):
            page_id = page_id[:-3]
        if not page_id:
            return (
                HTTPStatus.BAD_REQUEST,
                {"Cache-Control": "no-cache"},
                _error_body(
                    "invalid_request",
                    "pass ?id=<page id>, for example ?id=concepts/transformers",
                ),
            )

        max_bytes = DEFAULT_PAGE_MAX_BYTES
        raw_limit = (query.get("max_bytes") or [""])[0].strip()
        if raw_limit:
            max_bytes = int(raw_limit)

        payload = self.server.service.page(page_id, max_bytes=max_bytes)
        body = _json_bytes(payload)
        digest = hashlib.sha256(
            f"{payload['path']}\0{payload['frontmatter']}\0{payload['body']}".encode("utf-8")
        ).hexdigest()[:32]
        etag = _quote_etag(digest)
        if self._matches_etag(etag):
            return HTTPStatus.NOT_MODIFIED, {"ETag": etag}, b""
        return (
            HTTPStatus.OK,
            {
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-cache",
                "ETag": etag,
            },
            body,
        )

    def _matches_etag(self, etag: str) -> bool:
        header = self.headers.get("If-None-Match") or ""
        return etag in header


def _query_value(query: dict[str, list[str]], key: str, default: str = "") -> str:
    values = query.get(key) or []
    return (values[0] if values else default).strip()


def _query_flag(query: dict[str, list[str]], key: str) -> bool:
    return _query_value(query, key).lower() in {"1", "true", "yes", "on"}


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def _error_body(code: str, message: str) -> bytes:
    return _json_bytes({"error": {"code": code, "message": message}})


def _quote_etag(value: str) -> str:
    return f'"{value}"'


def make_server(
    vault: str | Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    verbose: bool = False,
    refresh_interval: float = 1.0,
    ops: OpsRecorder | None = None,
    api: ApiService | None = None,
) -> tuple[ViewerHTTPServer, GraphService]:
    """Create (but do not start) a viewer server bound to *host*:*port*."""
    service = GraphService(vault, refresh_interval=refresh_interval)
    server = ViewerHTTPServer(
        (host, port),
        ViewerHandler,
        service=service,
        verbose=verbose,
        bound_host=host,
        ops=ops,
        api=api,
    )
    return server, service


def _display_url(server: ViewerHTTPServer) -> str:
    address = server.server_address
    host = str(address[0])
    port = int(address[1])
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}/"


def run_server(
    vault: str | Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    open_browser: bool = False,
    verbose: bool = False,
    refresh_interval: float = 1.0,
    ops_enabled: bool = False,
    ops_dir: str | Path | None = None,
    api: ApiService | None = None,
) -> int:
    """Run the viewer (and the opt-in API) until interrupted."""
    recorder = None
    if ops_enabled:
        try:
            recorder = OpsRecorder(vault, ops_dir=ops_dir)
        except OSError as exc:
            raise RuntimeError(f"cannot initialize operations state: {exc}") from exc
    try:
        server, _service = make_server(
            vault,
            host=host,
            port=port,
            verbose=verbose,
            refresh_interval=refresh_interval,
            ops=recorder,
            api=api,
        )
    except OSError as exc:
        raise RuntimeError(f"cannot bind {host}:{port}: {exc}") from exc

    url = _display_url(server)
    print(f"graph-wiki viewer: {url}", flush=True)
    print(f"vault: {Path(vault).expanduser().resolve()}", flush=True)
    if api is not None:
        mode = "read-write" if api.write_enabled else "read-only"
        auth = "bearer token" if api.token else "loopback, no token"
        print(f"api: {url}api/v1 ({mode}; {auth})", flush=True)
    if recorder is not None:
        print(f"operations: recording to {recorder.paths.ops}", flush=True)
        print(f"operations event endpoint: {OPS_EVENT_PATH} (token in {recorder.paths.token})", flush=True)
    print("Ctrl-C to stop", flush=True)

    if open_browser:
        timer = threading.Timer(0.4, lambda: _open_browser(url))
        timer.daemon = True
        timer.start()

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    finally:
        server.server_close()
    return 0


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass
