# Install T.I.M. as a Windows desktop app: venv, Qt window, Desktop and Start Menu shortcuts.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
$VenvPythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $VenvPython)) {
  $Launcher = Get-Command py -ErrorAction SilentlyContinue
  if ($Launcher) {
    & py -3 -m venv (Join-Path $Root ".venv")
  } else {
    & python -m venv (Join-Path $Root ".venv")
  }
}

& $VenvPython -m pip install --upgrade pip
& $VenvPython -m pip install -r (Join-Path $Root "requirements.txt") -r (Join-Path $Root "requirements-desktop.txt")
& $VenvPython (Join-Path $Root "scripts\make_icon.py")

$Icon = Join-Path $Root "app\static\icons\tim.ico"
$Shell = New-Object -ComObject WScript.Shell

function New-TimShortcut($Path) {
  $Shortcut = $Shell.CreateShortcut($Path)
  $Shortcut.TargetPath = $VenvPythonw
  $Shortcut.Arguments = "-m app.desktop"
  $Shortcut.WorkingDirectory = $Root
  $Shortcut.WindowStyle = 1
  $Shortcut.Description = "Telemetry and Interface Module (T.I.M.)"
  if (Test-Path $Icon) {
    $Shortcut.IconLocation = $Icon
  }
  $Shortcut.Save()
}

$Desktop = [Environment]::GetFolderPath("Desktop")
New-TimShortcut (Join-Path $Desktop "T.I.M.lnk")

$StartMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "T.I.M.lnk"
New-TimShortcut $StartMenu

Write-Output "Desktop shortcut: $(Join-Path $Desktop 'T.I.M.lnk')"
Write-Output "Start Menu:       $StartMenu"
Write-Output "Launch:           $VenvPythonw -m app.desktop"
