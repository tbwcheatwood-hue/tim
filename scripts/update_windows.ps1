# Update T.I.M. on Windows: close the open app, pull the latest GitHub changes,
# then rerun the Windows install in the same step.
#
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1 -CheckOnly
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1 -DiscardLocalChanges
#
# -CheckOnly shows what would happen and changes nothing.
# -DiscardLocalChanges throws away edits to tracked files before the pull.
param(
    [switch]$CheckOnly,
    [switch]$DiscardLocalChanges
)

$ErrorActionPreference = "Stop"

function Stop-WithError([string]$Message) {
    [Console]::Error.WriteLine($Message)
    exit 1
}

$Root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $Root "app\main.py"))) {
    Stop-WithError "Run this script from the T.I.M. checkout: scripts\update_windows.ps1"
}
Set-Location $Root

$Install = Join-Path $PSScriptRoot "install_windows.ps1"
if (-not (Test-Path $Install)) {
    Stop-WithError "scripts\install_windows.ps1 was not found. The checkout is incomplete."
}
if (-not (Test-Path (Join-Path $Root ".git"))) {
    Stop-WithError "This copy is not a git checkout, so it cannot be updated. Clone https://github.com/tbwcheatwood-hue/tim.git instead."
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Stop-WithError "git was not found. Install Git for Windows, then run this script again."
}

$BeforeText = & git rev-parse --short HEAD
if ($LASTEXITCODE -ne 0 -or -not $BeforeText) {
    Stop-WithError "git could not read the current commit. The update did not start."
}
$Before = "$BeforeText".Trim()
Write-Output "T.I.M. is at commit $Before."
Write-Output "Checkout: $Root"

$Dirty = @(& git status --porcelain)
$Untracked = @($Dirty | Where-Object { $_ -match '^\?\?' })
$Changed = @($Dirty | Where-Object { $_ -notmatch '^\?\?' })
$IconChanges = @($Changed | Where-Object { $_ -match 'app/static/icons/' })
$OtherChanges = @($Changed | Where-Object { $_ -notmatch 'app/static/icons/' })

function Get-RunningTim {
    Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -and
            $_.CommandLine -like "*app.desktop*" -and
            $_.CommandLine -like "*$Root*"
        }
}

$Running = @(Get-RunningTim)

if ($CheckOnly) {
    Write-Output "Check only. Nothing will change."
    if ($Running.Count -gt 0) {
        Write-Output ("T.I.M. is open in {0} process(es). The update closes it first." -f $Running.Count)
    }
    else {
        Write-Output "T.I.M. is not running."
    }
    if ($OtherChanges.Count -gt 0) {
        Write-Output ("{0} tracked file(s) differ from the last commit. The update stops unless you pass -DiscardLocalChanges:" -f $OtherChanges.Count)
        $OtherChanges | ForEach-Object { Write-Output "  $_" }
    }
    elseif ($IconChanges.Count -gt 0) {
        Write-Output "Only the redrawn icons differ. The update restores them before the pull."
    }
    else {
        Write-Output "No tracked file has local changes."
    }
    if ($Untracked.Count -gt 0) {
        Write-Output ("{0} untracked file(s) stay as they are:" -f $Untracked.Count)
        $Untracked | ForEach-Object { Write-Output "  $_" }
    }
    Write-Output "Then it runs: git pull --ff-only, then scripts\install_windows.ps1"
    exit 0
}

if ($OtherChanges.Count -gt 0 -and -not $DiscardLocalChanges) {
    Write-Output "These tracked files differ from the last commit:"
    $OtherChanges | ForEach-Object { Write-Output "  $_" }
    Stop-WithError "Update stopped. Commit or undo those changes, or run again with -DiscardLocalChanges."
}

if ($IconChanges.Count -gt 0) {
    & git checkout -- app/static/icons
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError "git could not restore the redrawn icons. The update stopped."
    }
    Write-Output "The installer redraws the icons, so the committed copies were restored."
}

if ($DiscardLocalChanges -and $OtherChanges.Count -gt 0) {
    & git checkout -- .
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError "git could not discard the local changes. The update stopped."
    }
    Write-Output "Local changes were discarded."
}

if ($Untracked.Count -gt 0) {
    Write-Output ("{0} untracked file(s) are left alone." -f $Untracked.Count)
}

if ($Running.Count -gt 0) {
    foreach ($Item in $Running) {
        Stop-Process -Id $Item.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Milliseconds 1000
    Write-Output ("Closed {0} running T.I.M. process(es) so the files are not locked." -f $Running.Count)
}

Write-Output "Pulling the latest changes from GitHub..."
$Pull = & git pull --ff-only 2>&1
$PullExit = $LASTEXITCODE
$Pull | ForEach-Object { Write-Output "$_" }
if ($PullExit -ne 0) {
    Stop-WithError "The update did not finish: git pull failed. Nothing was reinstalled. Fix the problem above and run the script again."
}

$AfterText = & git rev-parse --short HEAD
$After = "$AfterText".Trim()
if ($After -eq $Before) {
    Write-Output "Already up to date at $After."
}
else {
    Write-Output "Updated from $Before to $After."
}

Write-Output "Installing the Windows app..."
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Install
if ($LASTEXITCODE -ne 0) {
    Stop-WithError "The install failed. The checkout is updated, but the app may not start. Read the output above, then run scripts\install_windows.ps1 by hand."
}

Write-Output "Update finished at commit $After."
Write-Output "Open T.I.M. from the Desktop or Start Menu shortcut."
