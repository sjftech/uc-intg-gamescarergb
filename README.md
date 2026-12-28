# Games Care RGB Switch — Unfolded Circle Remote 2/3 Integration

An integration driver for the [Unfolded Circle Remote 2/3](https://www.unfoldedcircle.com/) that exposes a media_player entity for switching inputs on a [Games Care RGB Switch](https://gamescarestore.com/).

Supports up to 4 boards (32 ports) via extension boards. Each input port can be given a custom name during setup.

## Features

- media_player entity with named inputs for clean, readable switching
- Supports 1–4 boards (8, 16, 24, or 32 ports)
- Custom port names set during setup (e.g. "PS2", "GameCube", "SNES"), starting from the names stored on the switch
- `INPUT_1`, `INPUT_2`… and `AUTO` commands, for one-press buttons
- Shows the input the switch is really on, if its firmware reports it
- Reconfigure at any time to rename ports
- Runs directly on the UCR2/3 remote — no external server needed

---

## Installation

### Step 1 — Download the latest release

Go to the [Releases](../../releases/latest) page and download `uc-intg-gamescarergb-*-aarch64.tar.gz`.

### Step 2 — Upload to the Remote

1. Open your remote's web interface at `http://your-remote-ip`
2. Go to **Integrations** → **Add new** → **Install custom**
3. Select the downloaded `uc-intg-gamescarergb-*-aarch64.tar.gz` file
4. Wait for the upload to complete

### Step 3 — Setup

1. The integration will appear in your integrations list — click it and select **Start setup**
2. Enter the **IP address or hostname** of your switch (e.g. `192.168.1.100`)
3. Give it a friendly **name** (e.g. `Living Room Switch`)
4. Enter the number of **extension boards** (0 for a single 8-port board)
5. On the next screen, name each of your inputs (e.g. "PS2", "GameCube", "SNES")
6. Click **Finish** — the media player entity will appear ready to use

### Reconfiguring

To rename inputs, go to the integration in your remote's settings and select **Reconfigure**. Your existing names will be pre-filled.

To use the names stored on the switch instead, tick **Replace my input names with the ones stored on the switch**. You can check them on the next page before saving. Activities and macros select inputs by name, so re-select the input in any that use a name you change.

---

## Notes

- The switch communicates over plain **HTTP** on port 80 — no SSL
- Port 0 is the **Auto** mode (no forced input) which is also configured as "Power Off" as it turns off the bright blue LED indicators
- The active input is read from the switch when the Remote connects or wakes up. Changes made on the switch itself show up the next time that happens
- Selecting an input that is already selected does nothing, so the switch makes no needless noise (needs firmware that reports `forced`)
- **Switch on** returns to the last used input. In an activity, select the input directly instead: that also turns the switch on, and it only switches once
- A failed command is tried once more
- Set `LOG_LEVEL=DEBUG` for more logging

## Development

```bash
pip install -r requirements.txt pytest pytest-asyncio
pytest
```
