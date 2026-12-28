import asyncio
import json

import driver
import gamescare
import pytest
import ucapi
from aiohttp import web


class FakeSwitch:
    """style: 'new' (reports forced), 'old' (active only) or 'text' (no JSON)."""

    def __init__(self, style="new"):
        self.style, self.active, self.forced = style, 0, 0
        self.detected = 0  # Input that Auto picks.
        self.forces, self.fail, self.drop_reply = [], 0, 0

    async def ports(self, request):
        if self.fail:
            self.fail -= 1
            request.transport.abort()
            return web.Response()
        if "force" in request.query:
            port = int(request.query["force"])
            self.forces.append(port)
            self.forced, self.active = int(port > 0), port or self.detected
            if self.drop_reply:
                self.drop_reply -= 1
                await asyncio.sleep(1)
        if self.style == "text":
            return web.Response(text="OK")
        data = {"ports": [{"title": "SNES" if i == 1 else ""} for i in range(8)],
                "active": self.active}
        if self.style == "new":
            data["forced"] = self.forced
        return web.json_response(data)

    async def start(self):
        app = web.Application()
        app.router.add_get("/ports", self.ports)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.host = f"127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        return self


@pytest.fixture
async def make(tmp_path, monkeypatch):
    monkeypatch.setenv("UC_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(gamescare, "REQUEST_TIMEOUT_S", 0.5)
    fakes = []

    async def _make(style="new", add=True):
        fake = await FakeSwitch(style).start()
        fakes.append(fake)
        fake.id = driver._device_id(fake.host)
        if add:
            names = ["Auto"] + [f"P{i}" for i in range(1, 9)]
            driver._add_device({"id": fake.id, "host": fake.host, "name": "S",
                                "extensions": 0, "port_names": names})
        return fake

    yield _make
    for s in driver._switches.values():
        await s.close()
    driver._switches.clear()
    driver._devices.clear()
    driver.api.available_entities.clear()
    driver.api.configured_entities.clear()
    for f in fakes:
        await f.runner.cleanup()


async def cmd(fake, name, **params):
    entity = driver.api.available_entities.get(fake.id)
    return await entity.command(name, params or None, websocket=None)


def attrs(fake):
    return driver.api.available_entities.get(fake.id).attributes


OK = ucapi.StatusCodes.OK


@pytest.mark.parametrize("style", ["new", "old", "text"])
async def test_basic_switching_on_every_firmware(make, style):
    f = await make(style)
    assert await cmd(f, "select_source", source="P5") == OK
    assert (attrs(f)["state"], attrs(f)["source"]) == ("ON", "P5")
    assert await cmd(f, "off") == OK
    assert (attrs(f)["state"], attrs(f)["source"]) == ("OFF", "")
    assert await cmd(f, "on") == OK
    assert await cmd(f, "INPUT_3") == OK
    assert await cmd(f, "AUTO") == OK
    assert f.forces == [5, 0, 5, 3, 0]


async def test_no_repeat_switching(make):
    f = await make()
    await cmd(f, "off")
    await cmd(f, "INPUT_4")
    await cmd(f, "INPUT_4")
    await cmd(f, "off")
    await cmd(f, "off")
    assert f.forces == [4, 0]


async def test_bad_commands(make):
    f = await make()
    for name, p in [("select_source", {"source": "Auto"}), ("select_source", {}),
                    ("INPUT_9", {}), ("INPUT_0", {}), ("INPUT_x", {}), ("volume", {})]:
        assert await cmd(f, name, **p) == ucapi.StatusCodes.BAD_REQUEST
    assert f.forces == []


async def test_state_is_read_after_restart(make):
    f = await make()
    f.active, f.forced = 6, 1
    assert attrs(f)["state"] == "UNKNOWN"
    await driver.on_subscribe_entities([f.id])
    assert (attrs(f)["state"], attrs(f)["source"]) == ("ON", "P6")
    f.forced = 0  # Auto, with a console running.
    await driver.on_exit_standby()
    assert attrs(f)["state"] == "OFF"


async def test_old_firmware_auto_stays_off_with_console_running(make):
    f = await make("old")
    f.detected = 2
    await cmd(f, "INPUT_2")
    await cmd(f, "off")
    await driver.on_exit_standby()
    assert attrs(f)["state"] == "OFF"


async def test_retry(make):
    f = await make()
    f.fail = 1
    assert await cmd(f, "INPUT_2") == OK
    f.drop_reply = 1  # It switched, but the answer was lost.
    assert await cmd(f, "INPUT_7") == OK
    assert f.forces == [2, 7]


async def test_unreachable_keeps_state(make):
    f = await make()
    await cmd(f, "INPUT_2")
    f.fail = 99
    assert await cmd(f, "off") == ucapi.StatusCodes.SERVICE_UNAVAILABLE
    await driver.on_connect()
    assert attrs(f)["source"] == "P2"


async def test_commands_run_in_order(make):
    f = await make()
    await asyncio.gather(*(cmd(f, f"INPUT_{i}") for i in (1, 2, 3)))
    assert f.forces == [1, 2, 3]


async def test_setup_and_reconfigure(make):
    f = await make(add=False)
    page = await driver._handle_setup_request({"host": f"http://{f.host}/", "name": "Sw"})
    assert [s["field"]["text"]["value"] for s in page.settings][:3] == ["Port 1", "SNES", "Port 3"]
    done = await driver._handle_port_names({"port_1": "PS2", "port_2": "PS2"})
    assert isinstance(done, ucapi.SetupComplete)
    assert f.forces == []
    assert attrs(f)["source_list"][:3] == ["PS2", "PS2 (2)", "Port 3"]
    assert json.loads(driver._config_path().read_text())[0]["id"] == f.id

    driver.api.configured_entities.add(driver.api.available_entities.get(f.id))
    await driver._handle_setup_request({"host": f.host, "extensions": "1"})
    await driver._handle_port_names({"port_1": "Saturn"})
    live = driver.api.configured_entities.get(f.id)
    assert live.attributes["source_list"][0] == "Saturn"
    assert len(live.attributes["source_list"]) == 16


async def test_reconfigure_with_names_from_switch(make):
    f = await make()  # Saved as P1..P8; the switch only has a name for port 2.

    async def offered(**extra):
        page = await driver._handle_setup_request({"host": f.host, **extra})
        return [s["field"]["text"]["value"] for s in page.settings]

    assert (await offered())[:3] == ["P1", "P2", "P3"]
    assert (await offered(switch_names="false"))[:3] == ["P1", "P2", "P3"]
    assert (await offered(switch_names="true"))[:3] == ["P1", "SNES", "P3"]
    assert f.forces == []


async def test_config_from_1_0_still_loads(make, tmp_path):
    old = [{"id": "x", "host": "10.0.0.9", "name": "S", "extensions": 0,
            "port_names": ["Aus", "PS2"]}]
    (tmp_path / driver.CONFIG_FILE).write_text(json.dumps(old))
    driver._add_device(driver._load_config()[0])
    assert driver.api.available_entities.contains("gamescarergb_10_0_0_9")
