"""Deterministic HTTP API for one vault.

The viewer's page backend (``/api/graph`` and ``/api/page``) is shaped for the
browser and is deliberately not a retrieval contract.  This module adds an
explicit, versioned API under ``/api/v1`` for local agents and services.  It
introduces no new retrieval engine and no new write path: every method calls
the same function as the corresponding CLI command, so hashing, locks,
compare-and-swap, page-check, and index rebuilds keep exactly one owner.

Read methods are served without a token on loopback, matching the viewer.
Write methods always require a bearer token, and a non-loopback bind requires a
token for every route.  A token that is not supplied explicitly is generated
once and stored outside the vault (``<state>/<vault-id>/api/token``, mode 0600).
"""

from __future__ import annotations

import os
import secrets
import tempfile
from pathlib import Path
from typing import Any, Mapping

from graph_wiki import __version__
from graph_wiki.context_pack import ContextError, build_context_pack
from graph_wiki.graphrag import query as graph_query
from graph_wiki.lint import lint_vault
from graph_wiki.ops import record_retrieval, state_base, vault_id
from graph_wiki.page_delete import DeleteError, delete_page
from graph_wiki.page_write import (
    ABSENT,
    PageConflict,
    PageWriteError,
    file_hash,
    write_page,
)
from graph_wiki.special_write import write_special

API_PREFIX = "/api/v1"
TOKEN_ENV = "GRAPH_WIKI_API_TOKEN"
API_TOKEN_SCHEME = "bearer"
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_QUESTION_CHARS = 2_000
MAX_TARGET_CHARS = 1_024
MAX_REASON_CHARS = 500

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})

# Every route the API serves.  Kept here so the server and the docs agree on
# the surface, and so an unknown path under /api/v1/ is a 404 rather than a
# silent fallback.
API_POST_PATHS = frozenset(
    {
        "/api/v1/query",
        "/api/v1/context-pack",
        "/api/v1/pages/write",
        "/api/v1/pages/delete",
        "/api/v1/special/write",
    }
)
API_WRITE_PATHS = frozenset(
    {
        "/api/v1/pages/write",
        "/api/v1/pages/delete",
        "/api/v1/special/write",
    }
)


class ApiError(RuntimeError):
    """A request was rejected with a stable error code and HTTP status."""

    status = 400
    code = "invalid_request"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status


class ApiForbidden(ApiError):
    status = 403
    code = "forbidden"


class ApiNotFound(ApiError):
    status = 404
    code = "not_found"


class ApiConflict(ApiError):
    status = 409
    code = "conflict"


class ApiPayloadTooLarge(ApiError):
    status = 413
    code = "payload_too_large"


class ApiService:
    """Read and controlled-write operations for one resolved vault."""

    def __init__(
        self,
        vault: str | Path,
        config: Mapping[str, str] | None = None,
        *,
        write_enabled: bool = False,
        token: str = "",
        token_path: str | Path | None = None,
    ) -> None:
        self.vault = Path(vault).expanduser().resolve()
        self.config = dict(config or {})
        self.write_enabled = bool(write_enabled)
        self.token = token
        self.token_path = Path(token_path) if token_path is not None else None

    # -- metadata ---------------------------------------------------------

    def health(self) -> dict[str, Any]:
        return {
            "api": 1,
            "status": "ok",
            "version": __version__,
            "vault": {"path": str(self.vault), "id": vault_id(self.vault)},
            "read": True,
            "write": self.write_enabled,
            "auth": "bearer" if self.token else "none",
        }

    # -- retrieval --------------------------------------------------------

    def query(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        _reject_unknown(payload, {"question", "q", "top", "max_read"})
        question = _question(payload)
        top = _int_field(payload, "top", default=8, minimum=1, maximum=50)
        max_read = _int_field(payload, "max_read", default=3, minimum=1, maximum=20)
        result = dict(
            graph_query(self.vault, question, top_n=top, max_should_read=max_read)
        )
        pages = result.get("should_read") or [
            candidate.get("page", "")
            for candidate in result.get("candidates", [])[:max_read]
        ]
        record_retrieval(self.vault, pages, "http-api", config=self.config)
        return {"query": question, "mode": "live", **result}

    def context_pack(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        from graph_wiki.context_pack import DEFAULT_BUDGET, MAX_BUDGET, MIN_BUDGET

        _reject_unknown(
            payload, {"topic", "budget", "recent", "public_only", "metadata_only"}
        )
        topic = _str_field(payload, "topic", max_len=MAX_QUESTION_CHARS)
        budget = _int_field(
            payload,
            "budget",
            default=DEFAULT_BUDGET,
            minimum=MIN_BUDGET,
            maximum=MAX_BUDGET,
        )
        try:
            pack = build_context_pack(
                self.vault,
                topic,
                budget=budget,
                recent=_bool_field(payload, "recent"),
                public_only=_bool_field(payload, "public_only"),
                metadata_only=_bool_field(payload, "metadata_only"),
            )
        except ContextError as exc:
            raise ApiError(str(exc), code=exc.code) from exc
        record_retrieval(
            self.vault,
            [page.get("path", "") for page in pack.get("pages", [])],
            "http-api",
            config=self.config,
        )
        return pack

    def lint(self, *, strict_trust: bool = False) -> dict[str, Any]:
        strict = strict_trust or _config_flag(self.config, "OBSIDIAN_TRUST_STRICT")
        return lint_vault(self.vault, require_trust_ledger=True, strict_trust=strict)

    def read_hash(self, target: str) -> dict[str, Any]:
        target = _validate_target(target)
        value = file_hash(self.vault, target)
        return {"target": target, "hash": value, "exists": value != ABSENT}

    # -- controlled writes ------------------------------------------------

    def page_write(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        self._require_writes()
        _reject_unknown(
            payload, {"target", "content", "expect_hash", "mode", "maintenance"}
        )
        target = _validate_target(_str_field(payload, "target", max_len=MAX_TARGET_CHARS))
        content = _str_field(payload, "content", strip=False, max_len=MAX_BODY_BYTES)
        expect_hash = _str_field(payload, "expect_hash", max_len=80)
        mode = payload.get("mode") or None
        if mode not in (None, "create", "update"):
            raise ApiError("mode must be 'create' or 'update'")
        maintenance = _bool_field(payload, "maintenance")
        try:
            return write_page(
                self.vault,
                target,
                content,
                expect_hash=expect_hash,
                mode=mode,
                check_contract=not maintenance,
            )
        except PageConflict as exc:
            raise ApiConflict(str(exc)) from exc
        except PageWriteError as exc:
            raise ApiError(str(exc)) from exc

    def page_delete(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        self._require_writes()
        _reject_unknown(
            payload, {"page", "apply", "hard", "redirect_to", "reason"}
        )
        page = _validate_target(_str_field(payload, "page", max_len=MAX_TARGET_CHARS))
        redirect_to = ""
        redirect_raw = payload.get("redirect_to")
        if redirect_raw not in (None, ""):
            redirect_to = _validate_target(
                _str_field(payload, "redirect_to", max_len=MAX_TARGET_CHARS)
            )
        reason = _str_field(
            payload, "reason", required=False, default="manual delete", max_len=MAX_REASON_CHARS
        )
        hard = _bool_field(payload, "hard")
        if hard and redirect_to:
            raise ApiError("hard delete cannot be combined with redirect_to")
        try:
            return delete_page(
                self.vault,
                page,
                hard=hard,
                redirect_to=redirect_to or None,
                reason=reason,
                apply=_bool_field(payload, "apply"),
            )
        except DeleteError as exc:
            raise ApiError(str(exc)) from exc

    def special_write(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        self._require_writes()
        _reject_unknown(payload, {"target", "content", "expect_hash"})
        target = _validate_target(_str_field(payload, "target", max_len=MAX_TARGET_CHARS))
        content = _str_field(payload, "content", strip=False, max_len=MAX_BODY_BYTES)
        expect_hash = _str_field(payload, "expect_hash", max_len=80)
        try:
            return write_special(
                self.vault, target, content, expect_hash=expect_hash
            )
        except PageConflict as exc:
            raise ApiConflict(str(exc)) from exc
        except PageWriteError as exc:
            raise ApiError(str(exc)) from exc

    def _require_writes(self) -> None:
        if not self.write_enabled:
            raise ApiForbidden(
                "writes are disabled; start serve with --api-write to enable them"
            )


# -- token handling -------------------------------------------------------


def token_paths(vault: str | Path) -> tuple[Path, Path]:
    """Return (directory, token file) for a vault's generated API token."""
    root = state_base() / vault_id(vault) / "api"
    return root, root / "token"


def _load_or_create_token(vault: Path) -> tuple[str, Path]:
    directory, path = token_paths(vault)
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if token:
        return token, path

    token = secrets.token_urlsafe(32)
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    handle, temporary = tempfile.mkstemp(prefix=".token.", dir=directory)
    try:
        os.chmod(temporary, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(token + "\n")
        os.replace(temporary, path)
    except OSError as exc:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise RuntimeError(f"cannot store the API token: {exc}") from exc
    return token, path


def build_api_service(
    vault: str | Path,
    config: Mapping[str, str] | None = None,
    *,
    write_enabled: bool = False,
    token: str | None = None,
    host: str = "127.0.0.1",
) -> ApiService:
    """Resolve the API token and return a service for *vault*.

    The token comes from ``--api-token``, then ``GRAPH_WIKI_API_TOKEN`` in the
    process environment or the resolved config, then a generated token stored
    outside the vault.  A token is mandatory for writes and for any
    non-loopback bind.
    """
    resolved = Path(vault).expanduser().resolve()
    if not resolved.is_dir():
        raise RuntimeError(f"vault not found: {resolved}")

    supplied = (
        token
        or os.environ.get(TOKEN_ENV)
        or (config or {}).get(TOKEN_ENV)
        or ""
    ).strip()
    if supplied and any(char.isspace() for char in supplied):
        raise RuntimeError("API token must not contain whitespace")

    non_loopback = host not in LOOPBACK_HOSTS
    token_path: Path | None = None
    if not supplied and (write_enabled or non_loopback):
        supplied, token_path = _load_or_create_token(resolved)

    if write_enabled and not supplied:
        raise RuntimeError(
            "API writes need a bearer token; pass --api-token or set "
            f"{TOKEN_ENV}"
        )
    if non_loopback and not supplied:
        raise RuntimeError(
            "the API requires a bearer token when bound to a non-loopback host; "
            "pass --api-token or set " + TOKEN_ENV
        )

    return ApiService(
        resolved,
        config,
        write_enabled=write_enabled,
        token=supplied,
        token_path=token_path,
    )


# -- payload validation ---------------------------------------------------


def _reject_unknown(payload: Mapping[str, Any], allowed: set[str]) -> None:
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise ApiError("unknown field(s): " + ", ".join(unknown))


def _question(payload: Mapping[str, Any]) -> str:
    raw = payload.get("question", payload.get("q"))
    if not isinstance(raw, str) or not raw.strip():
        raise ApiError("question (or q) is required and must be a non-empty string")
    if len(raw) > MAX_QUESTION_CHARS:
        raise ApiError(f"question is too long (max {MAX_QUESTION_CHARS} characters)")
    return raw.strip()


def _str_field(
    payload: Mapping[str, Any],
    key: str,
    *,
    required: bool = True,
    default: str = "",
    max_len: int = 4_096,
    strip: bool = True,
) -> str:
    if key not in payload or payload[key] is None:
        if required:
            raise ApiError(f"missing required field: {key}")
        return default
    value = payload[key]
    if not isinstance(value, str):
        raise ApiError(f"{key} must be a string")
    text = value.strip() if strip else value
    if required and not text:
        raise ApiError(f"{key} must not be empty")
    if len(text) > max_len:
        raise ApiError(f"{key} is too long (max {max_len} characters)")
    if "\x00" in text:
        raise ApiError(f"{key} must not contain NUL bytes")
    return text


def _int_field(
    payload: Mapping[str, Any],
    key: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    if key not in payload or payload[key] is None:
        return default
    value = payload[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(f"{key} must be an integer")
    if not minimum <= value <= maximum:
        raise ApiError(f"{key} must be between {minimum} and {maximum}")
    return value


def _bool_field(payload: Mapping[str, Any], key: str, *, default: bool = False) -> bool:
    if key not in payload or payload[key] is None:
        return default
    value = payload[key]
    if not isinstance(value, bool):
        raise ApiError(f"{key} must be true or false")
    return value


def _validate_target(target: str) -> str:
    target = target.strip()
    if not target:
        raise ApiError("target must not be empty")
    if len(target) > MAX_TARGET_CHARS:
        raise ApiError(f"target is too long (max {MAX_TARGET_CHARS} characters)")
    if "\x00" in target:
        raise ApiError("target must not contain NUL bytes")
    return target


def _config_flag(config: Mapping[str, str], key: str) -> bool:
    return str(config.get(key, "")).strip().lower() in {"1", "true", "yes", "on"}
