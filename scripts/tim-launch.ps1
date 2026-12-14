# Open the T.I.M. desktop window on Windows. Does not start a browser.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $Root "app\main.py"))) {
  $Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
}
Set-Location $Root
$Pythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (Test-Path $Pythonw) {
  Start-Process -FilePath $Pythonw -ArgumentList @("-m", "app.desktop") -WorkingDirectory $Root
} elseif (Test-Path $Python) {
  Start-Process -FilePath $Python -ArgumentList @("-m", "app.desktop") -WorkingDirectory $Root
} else {
  Write-Error "T.I.M. has no virtualenv. Run scripts\install_windows.ps1"
  exit 1
}
