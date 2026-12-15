# Windows bundle (no Python, no git)

The bundle is a folder with the Python runtime, PySide6 and the T.I.M. app inside.
It builds on Windows only, because PyInstaller does not cross-compile.

## Build

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

The build installs `pyinstaller` from `requirements-packaging.txt`, cleans `build\`
and `dist\`, and writes:

| Path | What |
|---|---|
| `dist\TIM\T.I.M..exe` | the app, runnable on a machine with no Python |
| `dist\T.I.M.-bundle.zip` | the same folder, zipped to copy to another PC |
| `dist\T.I.M.-Setup.exe` | the installer, only when Inno Setup 6 is installed |
| `dist\T.I.M.-Setup.exe.sha256` | the installer checksum the update script verifies |

## Installer

`packaging\TIM.iss` installs the bundle to `%LOCALAPPDATA%\Programs\T.I.M.` and makes a
Desktop and Start Menu shortcut. Compile it with Inno Setup 6:

```powershell
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\TIM.iss
```

`build_windows.ps1` compiles it automatically when ISCC is on the machine.

## Updates from GitHub Releases

`scripts\update_windows.ps1` reads the newest GitHub Release, downloads
`T.I.M.-Setup.exe`, checks its SHA256 checksum, then runs the installer
silently (`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART`). The checksum comes from
a checksum asset (for example `T.I.M.-Setup.exe.sha256`), a `sha256: <hash>`
line in the release notes, or the GitHub asset digest. A release with no
checksum, or a checksum that does not match, is refused before anything runs.
Attach the installer and the `.sha256` file from `dist\` to the GitHub Release.
Use `-CheckOnly` to preview, `-Version <tag>` for a named release, and
`-NoRestart` to leave T.I.M. closed.

## Headless Docker server

The `Dockerfile` and `docker-compose.yml` at the repository root run T.I.M.
as a Linux web server on port 8844 with data in the `/data` volume. They do
not install the desktop window. `docker compose --profile ollama up -d` adds
a local Ollama service.

## Where data lives

The bundle keeps shop data in `%LOCALAPPDATA%\T.I.M.\data`, outside the program folder,
so an upgrade or uninstall of the program does not touch the database, uploads or manuals.
