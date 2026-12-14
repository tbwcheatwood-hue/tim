# Install T.I.M. as a Windows desktop app: virtualenv, pinned packages, data folder,
# shortcut icon in the data folder, and Desktop and Start Menu shortcuts.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Stop-Install([string]$Message) {
  [Console]::Error.WriteLine($Message)
  exit 1
}

$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
$VenvPythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $VenvPython)) {
  $Launcher = Get-Command py -ErrorAction SilentlyContinue
  if ($Launcher) {
    & py -3 -m venv (Join-Path $Root ".venv")
  } else {
    & python -m venv (Join-Path $Root ".venv")
  }
  if (-not (Test-Path $VenvPython)) {
    Stop-Install "T.I.M. could not create its virtualenv. Install Python 3.10 or newer from python.org, then run this script again."
  }
}

$PythonVersion = & $VenvPython -c "import sys; print('%d.%d' % sys.version_info[:2]); raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
if ($LASTEXITCODE -ne 0) {
  Stop-Install "T.I.M. needs Python 3.10 or newer in its virtualenv. It found $PythonVersion. Remove .venv, install a newer Python, then run this script again."
}
Write-Output "Python: $PythonVersion"

& $VenvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) {
  Stop-Install "pip could not be upgraded. Check the network connection, then run this script again."
}

$Lock = Join-Path $Root "requirements-lock.txt"
if (Test-Path $Lock) {
  Write-Output "Installing the exact package versions from requirements-lock.txt."
  & $VenvPython -m pip install -r $Lock
} else {
  Write-Output "requirements-lock.txt was not found. Installing from requirements.txt and requirements-desktop.txt."
  & $VenvPython -m pip install -r (Join-Path $Root "requirements.txt") -r (Join-Path $Root "requirements-desktop.txt")
}
if ($LASTEXITCODE -ne 0) {
  Stop-Install "T.I.M. could not install its packages. Read the pip output above, then run this script again."
}

$DataOutput = & $VenvPython (Join-Path $Root "scripts\prepare_data.py") 2>&1
$DataOutput | ForEach-Object { Write-Output "$_" }
$Data = $null
foreach ($Line in @($DataOutput)) {
  if ("$Line" -match '^Data folder:\s*(.+)$') {
    $Data = $Matches[1].Trim()
  }
}
if (-not $Data) {
  $Data = Join-Path $Root "data"
  Write-Output "Data folder: $Data"
}
if (-not (Test-Path $Data)) {
  New-Item -ItemType Directory -Path $Data -Force | Out-Null
}

$Icon = Join-Path $Data "tim.ico"
& $VenvPython (Join-Path $Root "scripts\make_icon.py") --ico $Icon
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Icon)) {
  Stop-Install "T.I.M. could not draw its shortcut icon in $Icon. The page icons in the checkout were not changed."
}
Write-Output "Icon: $Icon"

$Shell = New-Object -ComObject WScript.Shell

function New-TimShortcut($Path) {
  $Shortcut = $Shell.CreateShortcut($Path)
  $Shortcut.TargetPath = $VenvPythonw
  $Shortcut.Arguments = "-m app.desktop"
  $Shortcut.WorkingDirectory = $Root
  $Shortcut.WindowStyle = 1
  $Shortcut.Description = "Telemetry and Interface Module (T.I.M.)"
  if (Test-Path $Icon) {
    $Shortcut.IconLocation = "$Icon,0"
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
