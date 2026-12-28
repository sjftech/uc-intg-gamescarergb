"""
Games Care RGB Switch integration driver for Unfolded Circle Remotes.

Exposes a media_player entity for switching between named inputs on a
Games Care RGB Switch. Supports up to 4 boards (32 ports) via extension boards.
"""

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

import ucapi
from gamescare import AUTO_PORT, GamesCareSwitch, SwitchError, normalise_host
from ucapi.media_player import Attributes as MediaAttr
from ucapi.media_player import Commands as MediaCommands
from ucapi.media_player import Features as MediaFeatures
from ucapi.media_player import Options as MediaOptions
from ucapi.media_player import States as MediaStates

_LOG = logging.getLogger("driver")

CONFIG_FILE = "gamescarergb_config.json"
PORTS_PER_BOARD = 8
MAX_EXTENSIONS = 3

loop = asyncio.new_event_loop()
api = ucapi.IntegrationAPI(loop)

# Entity ID -> saved settings, and entity ID -> live connection.
_devices: dict[str, dict[str, Any]] = {}
_switches: dict[str, GamesCareSwitch] = {}
# What was entered on the first setup page, until the second is submitted.
_pending_setup: dict[str, Any] = {}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def _config_path() -> Path:
    return Path(os.environ.get("UC_CONFIG_HOME") or Path.home()) / CONFIG_FILE


def _load_config() -> list[dict[str, Any]]:
    try:
        devices = json.loads(_config_path().read_text(encoding="utf-8"))
        return [d for d in devices if d["host"] and d["name"] and d["port_names"]]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError) as e:
        _LOG.error("Failed to load config: %s", e)
        return []


def _save_config(devices: list[dict[str, Any]]) -> None:
    path = _config_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(devices, indent=2), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------------------
# Entities
# ---------------------------------------------------------------------------

def _device_id(host: str) -> str:
    # Activities refer to this ID, so it must not change between versions.
    return f"gamescarergb_{host.replace('.', '_').replace('-', '_')}"


def _attributes(entity_id: str) -> dict[str, Any]:
    port_names: list[str] = _devices[entity_id]["port_names"]
    port = _switches[entity_id].port
    if port is None:
        state = MediaStates.UNKNOWN
    else:
        state = MediaStates.OFF if port == AUTO_PORT else MediaStates.ON
    return {
        MediaAttr.STATE: state,
        MediaAttr.SOURCE: port_names[port] if port and port < len(port_names) else "",
        MediaAttr.SOURCE_LIST: port_names[1:],
    }


def _publish(entity_id: str) -> None:
    if entity_id not in _devices:
        return
    attributes = _attributes(entity_id)
    # Only the configured list notifies the Remote.
    for entities in (api.available_entities, api.configured_entities):
        if entities.contains(entity_id):
            entities.update_attributes(entity_id, attributes)


def _add_device(device: dict[str, Any]) -> None:
    """Add a switch, or replace the one with the same address."""
    entity_id = _device_id(device["host"])
    _devices[entity_id] = device
    if entity_id not in _switches:
        _switches[entity_id] = GamesCareSwitch(device["host"])

    port_count = len(device["port_names"]) - 1
    entity = ucapi.MediaPlayer(
        entity_id,
        {"en": device["name"]},
        [MediaFeatures.ON_OFF, MediaFeatures.TOGGLE, MediaFeatures.SELECT_SOURCE],
        _attributes(entity_id),
        options={
            MediaOptions.SIMPLE_COMMANDS: [
                "AUTO", *(f"INPUT_{i}" for i in range(1, port_count + 1))
            ]
        },
        cmd_handler=_cmd_handler,
    )
    api.available_entities.remove(entity_id)
    api.available_entities.add(entity)
    if api.configured_entities.contains(entity_id):
        api.configured_entities.update(entity, notify=False)
    _publish(entity_id)


async def _refresh(entity_id: str) -> None:
    """Read the real input from the switch, e.g. after its own buttons were used."""
    switch = _switches.get(entity_id)
    if switch is None:
        return
    try:
        if await switch.read() is None:
            _LOG.debug("%s doesn't report its input", switch.host)
    except SwitchError as e:
        # Keep the last known state. The next command finds out for itself.
        _LOG.warning("Refresh: %s", e)
    _publish(entity_id)


def _target_port(
    switch: GamesCareSwitch, port_names: list[str], cmd_id: str, params: dict[str, Any]
) -> int | None:
    """Port a command asks for, or None if it doesn't make sense."""
    # The input used last, so that "on" doesn't always jump to port 1.
    on_port = switch.port or switch.last_port or 1
    if on_port >= len(port_names):
        on_port = 1

    match cmd_id:
        case MediaCommands.ON:
            return on_port
        case MediaCommands.OFF | "AUTO":
            return AUTO_PORT
        case MediaCommands.TOGGLE:
            return AUTO_PORT if switch.port else on_port
        case MediaCommands.SELECT_SOURCE:
            source = params.get("source")
            return port_names.index(source, 1) if source in port_names[1:] else None
    number = cmd_id.removeprefix("INPUT_")
    if number != cmd_id and number.isdecimal() and 1 <= int(number) < len(port_names):
        return int(number)
    return None


async def _cmd_handler(
    entity: ucapi.MediaPlayer,
    cmd_id: str,
    params: dict[str, Any] | None,
    **_: Any,
) -> ucapi.StatusCodes:
    """Handle all commands from the Remote."""
    device = _devices.get(entity.id)
    switch = _switches.get(entity.id)
    if device is None or switch is None:
        return ucapi.StatusCodes.NOT_FOUND

    port = _target_port(switch, device["port_names"], cmd_id, params or {})
    if port is None:
        _LOG.warning("%s: unknown command %s %s", entity.id, cmd_id, params)
        return ucapi.StatusCodes.BAD_REQUEST
    try:
        await switch.select(port)
    except SwitchError as e:
        _LOG.error("%s: %s", cmd_id, e)
        return ucapi.StatusCodes.SERVICE_UNAVAILABLE
    _publish(entity.id)
    return ucapi.StatusCodes.OK


# ---------------------------------------------------------------------------
# Remote events
# ---------------------------------------------------------------------------

async def _refresh_all() -> None:
    await asyncio.gather(*(_refresh(entity_id) for entity_id in list(_switches)))


@api.listens_to(ucapi.Events.CONNECT)
async def on_connect() -> None:
    await api.set_device_state(ucapi.DeviceStates.CONNECTED)
    await _refresh_all()


@api.listens_to(ucapi.Events.EXIT_STANDBY)
async def on_exit_standby() -> None:
    await _refresh_all()


@api.listens_to(ucapi.Events.SUBSCRIBE_ENTITIES)
async def on_subscribe_entities(entity_ids: list[str]) -> None:
    for entity_id in entity_ids:
        await _refresh(entity_id)


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

async def driver_setup_handler(msg: ucapi.SetupDriver) -> ucapi.SetupAction:
    if isinstance(msg, ucapi.DriverSetupRequest):
        return await _handle_setup_request(msg.setup_data)
    if isinstance(msg, ucapi.UserDataResponse):
        return await _handle_port_names(msg.input_values)
    return ucapi.SetupError()


def _suggested_names(
    port_count: int, saved: list[str], on_switch: list[str], prefer_switch: bool
) -> list[str]:
    """Names to offer in setup. Inputs not named in one place use the other."""
    first, second = (on_switch, saved) if prefer_switch else (saved, on_switch)
    names = []
    for i in range(port_count):
        found = [source[i] for source in (first, second) if i < len(source) and source[i]]
        names.append(found[0] if found else f"Port {i + 1}")
    return names


async def _handle_setup_request(data: dict[str, str]) -> ucapi.SetupAction:
    host = normalise_host(data.get("host") or "")
    if not host:
        return ucapi.SetupError(ucapi.IntegrationSetupError.NOT_FOUND)
    try:
        extensions = max(0, min(MAX_EXTENSIONS, int(data.get("extensions") or 0)))
    except ValueError:
        extensions = 0

    # Only reads, so running setup doesn't change the input.
    switch = GamesCareSwitch(host)
    try:
        state = await switch.read()
    except SwitchError as e:
        _LOG.error("Setup: %s", e)
        return ucapi.SetupError(ucapi.IntegrationSetupError.CONNECTION_REFUSED)
    finally:
        await switch.close()

    port_count = PORTS_PER_BOARD * (extensions + 1)
    existing = _devices.get(_device_id(host))
    names = _suggested_names(
        port_count,
        saved=existing["port_names"][1:] if existing else [],
        on_switch=state.titles if state else [],
        prefer_switch=str(data.get("switch_names")).lower() == "true",
    )

    _pending_setup.clear()
    _pending_setup.update(
        host=host,
        name=(data.get("name") or "").strip() or "GC RGB Switch",
        extensions=extensions,
    )
    return ucapi.RequestUserInput(
        {"en": f"Name your inputs ({port_count} ports)"},
        [
            {
                "id": f"port_{i}",
                "label": {"en": f"Port {i} name"},
                "field": {"text": {"value": name}},
            }
            for i, name in enumerate(names, 1)
        ],
    )


async def _handle_port_names(values: dict[str, str]) -> ucapi.SetupAction:
    if not _pending_setup:
        return ucapi.SetupError()
    port_count = PORTS_PER_BOARD * (_pending_setup["extensions"] + 1)
    port_names = ["Auto"]
    for i in range(1, port_count + 1):
        name = (values.get(f"port_{i}") or "").strip() or f"Port {i}"
        # The Remote selects by name, so a repeated name would be unreachable.
        port_names.append(f"{name} ({i})" if name in port_names[1:] else name)

    device = {"id": _device_id(_pending_setup["host"]), **_pending_setup, "port_names": port_names}
    try:
        _save_config([*(d for i, d in _devices.items() if i != device["id"]), device])
    except OSError as e:
        _LOG.error("Setup: failed to save config: %s", e)
        return ucapi.SetupError()
    _pending_setup.clear()
    _add_device(device)
    await _refresh(device["id"])
    _LOG.info("Setup complete for %s with %d ports", device["host"], port_count)
    return ucapi.SetupComplete()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main() -> None:
    for device in _load_config():
        _add_device(device)
    _LOG.info("Loaded %d configured device(s)", len(_devices))
    await api.init("driver.json", driver_setup_handler)


if __name__ == "__main__":
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("ucapi").setLevel(logging.INFO)
    loop.run_until_complete(main())
    loop.run_forever()
