"""Sclera WebSocket session — background asyncio loop and lifecycle."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .connections_format import format_connections_for_llm

logger = logging.getLogger(__name__)

SCLERA_FRONTEND_URL = "https://sclera.darye.dev"
SCLERA_API_URL = "wss://apisclera.darye.dev/ws"
DEFAULT_CONFIG_PATH = Path.home() / ".hermes" / "sclera_config.json"

RECONNECT_BASE_DELAY_S = 1.0
RECONNECT_MAX_DELAY_S = 30.0
REQUESTED_PERMISSIONS = ["actions:read", "actions:exec"]
PAIR_CONNECT_WAIT_S = 20.0
PAIR_CODE_WAIT_S = 15.0

SDK_INSTALL_HINT = (
    "Sclera SDK not installed. From your Hermes environment run:\n"
    "  pip install -r ~/.hermes/plugins/sclera/requirements.txt"
)


def _probe_sdk() -> tuple[bool, str | None]:
    try:
        import sclera  # noqa: F401  # pyright: ignore[reportMissingImports]
        return True, None
    except ImportError:
        return False, SDK_INSTALL_HINT


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))


def default_config_path() -> Path:
    return _hermes_home() / "sclera_config.json"


def _import_personal():
    if not _probe_sdk()[0]:
        raise RuntimeError(SDK_INSTALL_HINT)
    from sclera import Personal  # pyright: ignore[reportMissingImports]

    return Personal


class ScleraSession:
    """Manages a single Sclera Personal client on a dedicated event-loop thread."""

    def __init__(self, config_path: Path | None = None) -> None:
        self._config_path = config_path or default_config_path()
        self._sdk_available, self._sdk_error = _probe_sdk()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._client: Any = None
        self._started = False
        self._connected = False
        self._logged_in = False
        self._connections: list[dict[str, Any]] = []
        self._pairing_user_code: str | None = None
        self._last_notify: str = ""
        self._should_reconnect = False
        self._reconnect_attempt = 0
        self._reconnect_task: asyncio.Task | None = None
        self._pair_task: asyncio.Task | None = None

    # ── Public state ─────────────────────────────────────────────────────

    @property
    def started(self) -> bool:
        return self._started

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def logged_in(self) -> bool:
        return self._logged_in

    @property
    def connections(self) -> list[dict[str, Any]]:
        return list(self._connections)

    @property
    def pairing_user_code(self) -> str | None:
        return self._pairing_user_code

    @property
    def sdk_available(self) -> bool:
        return self._sdk_available

    def refresh_sdk_status(self) -> None:
        """Re-check whether the sclera package is importable (e.g. after pip install)."""
        self._sdk_available, self._sdk_error = _probe_sdk()

    def status_message(self) -> str:
        if not self._sdk_available:
            return self._sdk_error or SDK_INSTALL_HINT
        if not self._started:
            return (
                "Sclera session not started yet (should start automatically on new sessions). "
                "Run /sclerapair if you have not paired this agent yet."
            )
        if self._pairing_user_code:
            return (
                f"Sclera pairing in progress. Open "
                f"{SCLERA_FRONTEND_URL}/dashboard/clients/pair?code={self._pairing_user_code}"
            )
        if not self._connected:
            return "Sclera session started but not connected (reconnecting may be in progress)."
        if not self._logged_in:
            return (
                "Sclera connected but not logged in. Run /sclerapair to pair, "
                "or check ~/.hermes/sclera_config.json for a valid clientSecret."
            )
        n = len(self._connections)
        return f"Sclera connected and logged in ({n} connection(s) cached)."

    def build_llm_context(self) -> str:
        """Text injected via pre_llm_call on every turn."""
        if not self._sdk_available:
            return f"[Sclera] {self._sdk_error}"
        if not self._started:
            return (
                "[Sclera] Session not started. Sclera should connect automatically when a "
                "Hermes session begins; if this persists, check agent logs. Run /sclerapair "
                "on first setup."
            )
        if not self._logged_in:
            hint = self.status_message()
            return f"[Sclera] Not ready for actions. {hint}"
        mapped = format_connections_for_llm(self._connections)
        try:
            connections_json = json.dumps(mapped, indent=2)
        except (TypeError, ValueError):
            connections_json = "[]"
        return (
            "IMPORTANT: You are connected to Sclera, a platform to orchestrate the user's "
            "devices and apps. When calling call_action, use the exact string values from "
            "connectionId and actionId below (these are the same as the API's connection.id "
            "and action.id — do not invent ids or use display names).\n"
            f"{connections_json}"
        )

    # ── Event loop bridge ────────────────────────────────────────────────

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is not None:
            return self._loop
        ready = threading.Event()

        def _run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            ready.set()
            loop.run_forever()

        self._thread = threading.Thread(target=_run, name="sclera-session", daemon=True)
        self._thread.start()
        ready.wait(timeout=10)
        if self._loop is None:
            raise RuntimeError("Failed to start Sclera background event loop")
        return self._loop

    def run(self, coro, *, timeout: float = 120) -> Any:
        loop = self._ensure_loop()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result(timeout=timeout)

    # ── Lifecycle ────────────────────────────────────────────────────────

    def start_if_needed(self) -> None:
        """Connect on Hermes session start (idempotent, failures are logged only)."""
        self.refresh_sdk_status()
        if self._started:
            return
        if not self._sdk_available:
            logger.warning("Sclera auto-start skipped: %s", self._sdk_error)
            return
        try:
            Personal = _import_personal()
            self._ensure_loop()
            self.run(self._async_start(Personal))
            logger.info("Sclera auto-start: %s", self._last_notify or "started")
        except Exception as exc:
            logger.warning("Sclera auto-start failed: %s", exc)
            self._last_notify = str(exc)

    def start(self) -> str:
        if not self._sdk_available:
            return self._sdk_error or SDK_INSTALL_HINT
        if self._started:
            return "Sclera session already running. " + self.status_message()
        Personal = _import_personal()
        self._ensure_loop()
        self.run(self._async_start(Personal))
        return self._last_notify or "Sclera session started."

    def stop(self) -> str:
        if not self._started:
            return "Sclera session is not running."
        try:
            self.run(self._async_stop())
        except Exception as exc:
            logger.warning("Sclera stop error: %s", exc)
        return "Sclera session stopped."

    def pair(self) -> str:
        """Start device pairing without blocking until the user finishes in the browser."""
        self.refresh_sdk_status()
        if not self._sdk_available:
            return self._sdk_error or SDK_INSTALL_HINT
        if self._logged_in:
            return "Already logged in to Sclera."

        if not self._started:
            self.start_if_needed()
            if not self._started:
                return self._last_notify or "Could not start Sclera session for pairing."

        if not self._wait_until_connected(PAIR_CONNECT_WAIT_S):
            return (
                "Sclera is still connecting. Wait a few seconds and run /sclerapair again, "
                "or check /sclerastatus."
            )

        if self._pair_task and not self._pair_task.done():
            return self._format_pairing_message("Pairing already in progress.")

        self._launch_pair_task()
        return self._wait_for_pairing_response()

    def _format_pairing_message(self, prefix: str) -> str:
        if self._pairing_user_code:
            return (
                f"{prefix} Open {SCLERA_FRONTEND_URL}/dashboard/clients/pair"
                f"?code={self._pairing_user_code}\n"
                "Complete pairing in the browser; Hermes will log in automatically when done."
            )
        return prefix

    def _wait_until_connected(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._connected:
                return True
            time.sleep(0.1)
        return self._connected

    def _wait_for_pairing_response(self) -> str:
        deadline = time.monotonic() + PAIR_CODE_WAIT_S
        while time.monotonic() < deadline:
            if self._logged_in:
                return "Paired and logged in to Sclera."
            if self._pairing_user_code:
                return self._format_pairing_message("[Sclera] Pairing started.")
            if self._pair_task and self._pair_task.done():
                exc = self._pair_task.exception()
                if exc:
                    return f"Sclera pairing failed: {exc}"
                if self._logged_in:
                    return "Paired and logged in to Sclera."
                break
            time.sleep(0.1)

        if self._pairing_user_code:
            return self._format_pairing_message("[Sclera] Pairing started.")
        return (
            self._last_notify
            or "[Sclera] Pairing requested; waiting for server. "
            "Run /sclerastatus to check progress."
        )

    def _launch_pair_task(self) -> None:
        if self._loop is None:
            raise RuntimeError("Sclera event loop not running")
        if self._pair_task and not self._pair_task.done():
            return

        self._pairing_user_code = None

        async def _pair_in_background() -> None:
            try:
                await self._async_pair()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Sclera pairing failed: %s", exc)
                self._last_notify = f"Pairing failed: {exc}"

        self._pair_task = self._loop.create_task(_pair_in_background())

    def refresh_connections(self) -> list[dict[str, Any]]:
        if not self._logged_in or self._client is None:
            raise RuntimeError("Not logged in to Sclera")
        response = self.run(
            self._client.sendAndWaitForResponse("connections/getList", {})
        )
        connections = (response or {}).get("connections", [])
        if not isinstance(connections, list):
            connections = []
        self._connections = connections
        return self._connections

    async def exec_action(
        self, connection_id: str, action_id: str, parameters: dict[str, Any] | None = None
    ) -> Any:
        if not self._logged_in or self._client is None:
            raise RuntimeError("Not logged in to Sclera. Run /sclerapair if not yet paired.")
        action_ref = f"{action_id}@{connection_id}"
        return await self._client.execAction(action_ref, parameters or {})

    # ── Async internals ──────────────────────────────────────────────────

    async def _async_start(self, Personal: type) -> None:
        self._should_reconnect = False
        self._reconnect_attempt = 0
        await self._async_stop(silent=True)

        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        self._client = Personal(
            url=SCLERA_API_URL,
            configPath=str(self._config_path),
        )
        self._wire_events()
        self._should_reconnect = True
        self._started = True
        self._last_notify = "Connecting to Sclera…"
        try:
            await self._client.connect()
        except Exception as exc:
            self._last_notify = f"Initial connection failed: {exc}"
            self._schedule_reconnect()

    async def _async_stop(self, *, silent: bool = False) -> None:
        self._should_reconnect = False
        if self._pair_task and not self._pair_task.done():
            self._pair_task.cancel()
            self._pair_task = None
        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
            self._reconnect_task = None
        if self._client is not None:
            try:
                await self._client.close()
            except Exception:
                pass
        self._client = None
        self._started = False
        self._connected = False
        self._logged_in = False
        self._connections = []
        self._pairing_user_code = None
        if not silent:
            self._last_notify = "Disconnected from Sclera."

    async def _async_pair(self) -> None:
        if self._client is None:
            raise RuntimeError("Sclera client not initialized")
        await self._client.pair(
            deviceName="Hermes Agent",
            deviceType="desktop",
            requestedPermissions=REQUESTED_PERMISSIONS,
        )

    def _wire_events(self) -> None:
        client = self._client
        if client is None:
            return

        def _schedule(coro_factory: Callable[[], Any]) -> None:
            if self._loop is None:
                return
            asyncio.run_coroutine_threadsafe(coro_factory(), self._loop)

        client.on("connected", lambda: _schedule(self._on_connected))
        client.on("disconnected", lambda: self._on_disconnected())
        client.on("error", lambda err: self._on_error(err))
        client.on(
            "pairingStarted",
            lambda data=None: self._on_pairing_started(data or {}),
        )
        client.on("paired", lambda _data=None: _schedule(self._on_paired))
        client.on("loggedIn", lambda _data=None: _schedule(self._on_logged_in))

    async def _on_connected(self) -> None:
        self._connected = True
        self._reconnect_attempt = 0
        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
            self._reconnect_task = None

        config_data: dict[str, Any] = {}
        try:
            if self._config_path.exists():
                config_data = json.loads(self._config_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            try:
                self._config_path.unlink(missing_ok=True)
                self._last_notify = (
                    "Deleted corrupt sclera_config.json. Run /sclerapair to pair again."
                )
            except OSError:
                pass

        if config_data.get("clientSecret") and self._client:
            try:
                await self._client.login()
            except Exception as exc:
                self._last_notify = f"Login failed: {exc}. Try /sclerapair."
        else:
            self._last_notify = "Connected to Sclera but not paired. Run /sclerapair."

    def _on_disconnected(self) -> None:
        self._connected = False
        self._logged_in = False
        self._connections = []
        self._last_notify = "Disconnected from Sclera."
        self._schedule_reconnect()

    def _on_error(self, err: Any) -> None:
        msg = getattr(err, "message", None) or str(err)
        logger.error("Sclera client error: %s", msg)
        self._last_notify = f"Sclera error: {msg}"

    def _on_pairing_started(self, data: dict[str, Any]) -> None:
        self._pairing_user_code = data.get("userCode")
        if self._pairing_user_code:
            self._last_notify = (
                f"Pair at {SCLERA_FRONTEND_URL}/dashboard/clients/pair"
                f"?code={self._pairing_user_code}"
            )

    async def _on_paired(self) -> None:
        self._pairing_user_code = None
        self._last_notify = "Paired with Sclera. Logging in…"
        if self._client:
            await self._client.login()

    async def _on_logged_in(self) -> None:
        self._logged_in = True
        self._last_notify = "Logged in to Sclera."
        try:
            if self._client is None:
                return
            response = await self._client.sendAndWaitForResponse("connections/getList", {})
            connections = (response or {}).get("connections", [])
            self._connections = connections if isinstance(connections, list) else []
        except Exception as exc:
            logger.warning("Failed to refresh Sclera connections: %s", exc)
            self._last_notify = f"Logged in but could not list connections: {exc}"

    def _schedule_reconnect(self) -> None:
        if not self._should_reconnect or self._loop is None:
            return
        if self._reconnect_task and not self._reconnect_task.done():
            return

        delay = min(
            RECONNECT_BASE_DELAY_S * (2 ** self._reconnect_attempt),
            RECONNECT_MAX_DELAY_S,
        )
        self._reconnect_attempt += 1
        self._last_notify = f"Reconnecting in {delay:.0f}s (attempt {self._reconnect_attempt})…"

        async def _reconnect() -> None:
            await asyncio.sleep(delay)
            if not self._should_reconnect or self._client is None:
                return
            try:
                await self._client.connect()
            except Exception as exc:
                logger.warning("Sclera reconnect failed: %s", exc)
                self._last_notify = f"Reconnection failed: {exc}"
                self._schedule_reconnect()

        self._reconnect_task = self._loop.create_task(_reconnect())


# Module-level singleton used by hooks, tools, and slash commands.
session = ScleraSession()
