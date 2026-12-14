# Telemetry and Interface Module (T.I.M.)

T.I.M. is a local shop-floor copilot. It keeps a device library, reads service manuals, checks torque and clearance specs, watches OBD-II, and drives an exploded 3D lab from the same screen. The icon is the amber check-engine lamp.

<p>
  <img src="docs/images/icon.png" alt="Amber check-engine lamp on a charcoal lens, the T.I.M. icon" width="160">
</p>

Nothing in the app calls a cloud API or a CDN. Manuals, telemetry, voice audio, and the SQLite database stay in the `data/` directory on this machine. If a local language model is running (LM Studio or Ollama), a snapshot can ask it to rank causes. If it is not, the offline rules still produce a diagnosis.

## On this computer

T.I.M. is installed for this user.

| | |
| --- | --- |
| Desktop shortcut | `~/Desktop/TIM.desktop` — name **T.I.M.**, check-engine icon |
| Application menu | **T.I.M.** under Utilities |
| Command | `tim` (`~/.local/bin/tim`) |

Click the shortcut or run `tim`. That opens the **T.I.M. window**. It does not open a browser. A second click brings the same window forward.

The window is GTK on Linux, using the WebKitGTK libraries already on the machine. On Windows the same command opens a Qt window (`requirements-desktop.txt`). File, View, zoom, and Save are native menus and dialogs. The shop-floor screens run inside the window. The process listens only on `127.0.0.1:8844` and writes `data/tim.log`.

Install on Windows from the checkout:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1
```

That creates **T.I.M.** on the Desktop and in the Start Menu. The icon is the check-engine lamp. The install draws it into the data folder (`%LOCALAPPDATA%\TIM\data\tim.ico`), so the checkout stays clean, and it installs the exact package versions in `requirements-lock.txt`.

T.I.M. keeps its database, manuals, uploads and log in `%LOCALAPPDATA%\TIM\data`. A moved or deleted checkout does not lose them. The first Windows install copies an older `data/` folder out of the checkout once.

To update later, run `powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1`. It closes T.I.M., pulls the latest GitHub changes, and reinstalls the app in one step. `-CheckOnly` shows the plan and changes nothing. It copies the data folder to `%LOCALAPPDATA%\TIM\backups` first, writes `update.log`, closes T.I.M. with a window close, and starts T.I.M. again afterwards. If the install or the start check fails, it puts the old commit and the data copy back.

A copy with Python inside, for a machine with no Python and no git, builds with `powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1`. It writes `dist\TIM\T.I.M..exe` and a zip of the bundle. `packaging\TIM.iss` makes an Inno Setup installer when Inno Setup 6 is present.

**Help > Check for updates** in the window shows the version, asks GitHub for new commits, and says how to install them.

Reinstall the shortcut, menu entry, and icon after moving the checkout:

```bash
scripts/install_local.sh
```

## The app

### Device library

The library is the front door. Load the driveway demo, open a device, or create a vehicle, a brake corner, or a home mechanical system.

![Device library with the 1998 Honda CR-V B20B card and the new-device form](docs/images/library.jpg)

### Shop-floor HUD

`T.I.M. HUD` fills the screen with the 3D lab, live gauges, and the voice rail. The driveway demo starts in `vacuum_leak_p0171`: the engine is exploded to 55%, P0171 is lit, and the short-term and long-term fuel trims are called out on the parts that can cause a lean code.

![Exploded inline-4 with P0171 callouts, live gauges, and the voice rail](docs/images/hud.jpg)

The bottom row is the scan tool: RPM, coolant, short-term trim, long-term trim, the upstream O2 waveform, ignition timing, battery voltage, speed, calculated load, and the stored codes. **Snapshot & Diagnose** freezes the five-minute ring buffer and writes a ranked cause list. **Clear fault** returns the simulator to a healthy idle. The demo menu can inject any of the five driveway faults.

### A question, the manual, and the torque sequence

Typed commands and push-to-talk share one router. Asking for the cylinder-head bolt torque focuses the head, lights the numbered tightening order, opens the demo manual on page 42, and answers **63 Nm**.

![Torque-sequence markers, manual page 42, and the spoken 63 Nm answer](docs/images/manual.jpg)

The same snapshot still explains the active P0171: trims that are high at idle and fall under load point at unmetered air ahead of the MAF, with a vacuum test, a smoke test, and a multimeter check.

![P0171 diagnosis beside the exploded engine and live trim gauges](docs/images/diagnosis.jpg)

## What you can do

- Keep vehicles, brake corners, and home mechanical systems in one library, each with a profile, manuals, verified specs, and a maintenance log.
- Read a PDF manual in the dock. Pages are extracted on the machine and searched with a local lexical and hashed-embedding index. No document is uploaded anywhere.
- Bind a 3D mesh to a manual page, a spec, a part number, and the DTCs that should light it. Click a part for the card. Double-click to isolate it.
- Watch a live OBD-II stream, or the driveway simulator when no adapter is plugged in. Samples land in a five-minute ring (about 8 Hz, 2400 samples).
- Freeze that ring into a snapshot: codes, the built-in DTC dictionary, the vehicle profile, and the matching manual chunks. The result is stored and drawn on the lab.
- Explode, reassemble, x-ray, blueprint, isolate, and show a torque sequence on three procedural assemblies: an inline-4, a brake corner, and a utility mechanical bay. A GLB or glTF dropped on the lab is stored for that device.
- Talk or type. Shop-floor commands are routed on the machine in well under 100 ms. Technical questions then use the spec table, the manual, and the latest sample.

## Driveway faults

| Scenario | What you should see |
| --- | --- |
| `healthy_idle` | Stable idle, trims near zero, no code |
| `vacuum_leak_p0171` | STFT and LTFT about +16 to +22 at idle, falling as load rises, code P0171 |
| `misfire_cyl3_p0303` | Cylinder 3 misfire and P0303 |
| `overheating_thermostat_p0128` | Coolant climbs past 108 °C with load, code P0128. The demo treats that as a stuck-closed thermostat |
| `lazy_o2_sensor_p0133` | A slow upstream oxygen sensor and P0133 |

Select one in the HUD and press **Run demo**, or say “inject a vacuum leak”.

The seeded CR-V manual is 48 pages. Verified specs include cylinder head bolts at 63 Nm (first step 29 Nm, page 42), intake-manifold nuts at 22 Nm, spark plugs at 18 Nm with a 1.0 mm gap, oil capacity 4.0 L, and lug nuts at 108 Nm.

## Commands

These resolve locally, before any language model:

| Say or type | Result |
| --- | --- |
| explode the engine to 60% | Explode factor 0.60 |
| reassemble / button up | Collapse the assembly |
| x-ray / wireframe / solid view | Cutaway, blueprint, or solid |
| isolate the alternator | Solo that mesh |
| focus the iacv | Frame the idle-air valve |
| torque sequence | Numbered head-bolt order |
| pull codes | Read the current DTCs |
| snapshot / diagnose | Freeze the ring and diagnose |
| inject a vacuum leak | `vacuum_leak_p0171` |
| clear fault | Healthy idle, codes cleared |
| open page 42 / next page / close the manual | Drive the PDF dock |
| what's the torque spec on the cylinder head bolts? | 63 Nm, page 42, head isolated |

Push-to-talk is the lavender button or the Space key. A host microphone and openWakeWord are used when those libraries are installed. Without them, typed commands and the button still work. Speech playback is a 48 kHz stereo WAV with a half-second of silence in front, so the start of the sentence is not clipped. Piper, Kokoro, and espeak-ng are preferred, in that order; a small built-in synth covers the case where none of them are installed.

## A real adapter

The poller speaks ELM327 over a serial port, RFCOMM, or TCP, and uses `python-obd` when that package is present. The raw fallback sends `ATZ`, `ATE0`, `ATL0`, `ATS0`, `ATH0`, and `ATSP0`, then round-robins mode `01` PIDs and mode `03` codes. It reconnects on its own.

Optional packages are listed in `requirements-copilot.txt` (`pyserial`, `python-obd`, `faster-whisper`). They are not required to boot, to run the simulator, or to pass the tests. Settings at `/settings` stores the whisper model, the TTS engine, LM Studio and Ollama URLs, and the default serial or Wi-Fi ELM address. The same page lists what this host actually has.

Whisper, when installed, is opened with `local_files_only`, so it will not download a model.

## Run it from a checkout

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.desktop
```

On Windows, install PySide6 with the desktop requirements and then launch the window with `pythonw` so no console is left open:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -r requirements-desktop.txt
.venv\Scripts\pythonw -m app.desktop
```

`scripts/run_tim.py` still serves the same app on a chosen host and port for tests. The desktop command is the one the shortcut uses, and it binds to localhost only.

Redraw the check-engine icon (512 and 192, used by the page, the PWA, and the launcher):

```bash
.venv/bin/python scripts/make_icon.py
```

## Tests

```bash
.venv/bin/pytest -q
.venv/bin/python scripts/smoke_test.py
```

The suite covers the ring buffer and PID decode, all five driveway scenarios, the P0171 snapshot, hotspot and manual binding, the voice router and the WAV lead-in, the head-bolt spec answer, and the garage WebSocket (telemetry tick, code alert, explode, and manual sync). Tests point the language-model URLs at a closed port, so they never call a live model and never download one.

## Project layout

```
app/desktop.py       GTK window on Linux, Qt window on Windows
app/services/        manuals, specs, diagnosis, OBD, voice, the garage bus
app/static/icons/    check-engine lamp, including tim.ico
packaging/           Linux desktop entry, PyInstaller spec, Inno Setup script
scripts/tim-launch   Linux shortcut target
scripts/install_local.sh
scripts/install_windows.ps1
scripts/update_windows.ps1   pull, back up, reinstall, restart
scripts/prepare_data.py     data folder and the one-time copy
scripts/tim-launch.ps1
scripts/run_tim.py   optional localhost server, no window
scripts/make_icon.py
requirements-lock.txt        exact package versions for the Windows install
.github/workflows/windows.yml
tests/
```

Vendored viewers live in `app/static/vendor/three/` and `app/static/vendor/pdfjs/`. The page does not load them from the network.
