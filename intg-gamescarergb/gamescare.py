"""
HTTP client for one Games Care RGB Switch.

GET /ports          current state as JSON
GET /ports?force=N  select port N, or 0 for Auto

Newer firmware reports "forced" (0/1) next to "active". Older firmware may
leave it out, or may not return JSON at all, so neither is required.
"""

import asyncio
import json
import logging
from dataclasses import dataclass

import aiohttp

_LOG = logging.getLogger(__name__)

AUTO_PORT = 0
REQUEST_TIMEOUT_S = 3.0
ATTEMPTS = 2
RETRY_PAUSE_S = 0.3


class SwitchError(Exception):
    """The switch could not be reached, or refused the request."""


@dataclass(frozen=True)
class PortsState:
    """What the switch says about itself."""

    active: int
    forced: bool | None  # None = this firmware doesn't say.
    titles: list[str]


def normalise_host(value: str) -> str:
    """Turn 'http://192.168.1.5/' into '192.168.1.5'."""
    value = value.strip()
    if "://" in value:
        value = value.split("://", 1)[1]
    return value.split("/", 1)[0].strip()


def parse_ports(body: bytes) -> PortsState | None:
    """Read a /ports reply. None if it isn't in a format we know."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    data = {str(k).lower(): v for k, v in data.items()}
    try:
        active = int(data["active"])
        forced = None if data.get("forced") is None else bool(int(data["forced"]))
    except (KeyError, TypeError, ValueError):
        return None
    ports = data.get("ports")
    titles = [
        str({str(k).lower(): v for k, v in p.items()}.get("title") or "").strip()
        if isinstance(p, dict)
        else ""
        for p in (ports if isinstance(ports, list) else [])
    ]
    return PortsState(active, forced, titles)


class GamesCareSwitch:
    """Tracks and changes the selected port. Requests never overlap."""

    def __init__(self, host: str):
        self.host = host
        self.port: int | None = None  # Forced port, 0 = Auto, None = not known yet.
        self.last_port: int | None = None  # Last real input, for "on".
        self._lock = asyncio.Lock()
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def read(self) -> PortsState | None:
        """Ask the switch for its state. Never changes the input."""
        async with self._lock:
            state = parse_ports(await self._get())
            self._track(state)
            return state

    async def select(self, port: int) -> None:
        """Select a port. Does nothing if the switch is already there."""
        async with self._lock:
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    await self._select_once(port)
                    break
                except SwitchError as e:
                    if attempt == ATTEMPTS:
                        raise
                    _LOG.warning("%s, trying again", e)
                    await asyncio.sleep(RETRY_PAUSE_S)
            self._set_port(port)

    # -- internals ----------------------------------------------------------

    async def _select_once(self, port: int) -> None:
        # Checking first avoids a needless switching noise, and shows whether a
        # request that seemed to fail got through after all.
        state = parse_ports(await self._get())
        if state and _is_at(state, port):
            _LOG.debug("%s: already on port %d", self.host, port)
            return
        reply = parse_ports(await self._get({"force": str(port)}))
        if reply and port != AUTO_PORT and reply.active != port:
            _LOG.warning("%s: asked for port %d, reply says %d", self.host, port, reply.active)

    def _track(self, state: PortsState | None) -> None:
        if state is None:
            return
        if state.forced is not None:
            self._set_port(state.active if state.forced else AUTO_PORT)
        elif state.active == AUTO_PORT:
            self._set_port(AUTO_PORT)
        elif self.port != AUTO_PORT:
            # Can't tell a forced input from an auto-detected one. If we left it
            # on Auto then it still is; otherwise go by the active input.
            self._set_port(state.active)

    def _set_port(self, port: int) -> None:
        self.port = port
        if port != AUTO_PORT:
            self.last_port = port

    async def _get(self, params: dict[str, str] | None = None) -> bytes:
        if self._session is None or self._session.closed:
            # A new connection each time: a small device may have dropped an idle
            # one, and the next command would then fail.
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(force_close=True),
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S),
            )
        try:
            async with self._session.get(f"http://{self.host}/ports", params=params) as resp:
                body = await resp.read()
                if resp.status != 200:
                    raise SwitchError(f"{self.host} answered HTTP {resp.status}")
                return body
        except (aiohttp.ClientError, TimeoutError, OSError, ValueError) as e:
            raise SwitchError(f"Cannot reach {self.host}: {e or type(e).__name__}") from e


def _is_at(state: PortsState, port: int) -> bool:
    """True only if the switch says so outright."""
    if state.forced is None:
        return False
    if port == AUTO_PORT:
        return not state.forced
    return state.forced and state.active == port
