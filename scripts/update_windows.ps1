# Update T.I.M. on Windows: back up the data, close the app, pull the latest
# GitHub changes, rerun the Windows install, then start T.I.M. again.
#
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1 -CheckOnly
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1 -DiscardLocalChanges
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1 -Version v1.2.0
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1 -NoRestart -NoBackup
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1 -KeepBackups 2
#
# -CheckOnly shows what would happen and changes nothing.
# -DiscardLocalChanges throws away edits to tracked files before the pull.
# -Version <tag> installs a named tag instead of the tip of the branch.
# -NoRestart leaves T.I.M. closed after the update.
# -NoBackup skips the copy of the data folder.
# -KeepBackups <n> keeps only the newest n data backups (default 3).
param(
    [switch]$CheckOnly,
    [switch]$DiscardLocalChanges,
    [switch]$NoRestart,
    [switch]$NoBackup,
    [int]$KeepBackups = 3,
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"

$HealthUrl = "http://127.0.0.1:8844/api/health"
$DataItems = @("tim.db", "tim.db-wal", "tim.db-shm", "uploads", "audio", "models3d", "seed")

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

function Get-DataDir {
    # The venv may not exist yet on the first run, so fall back to the same rule as app\config.py.
    $venvPython = Join-Path $Root ".venv\Scripts\python.exe"
    $helper = Join-Path $PSScriptRoot "data_dir.py"
    if ((Test-Path $venvPython) -and (Test-Path $helper)) {
        $printed = & $venvPython $helper 2>$null
        if ($LASTEXITCODE -eq 0 -and $printed) {
            $line = @($printed)[-1]
            if ($line) { return "$line".Trim() }
        }
    }
    if ($env:TIM_DATA_DIR) { return $env:TIM_DATA_DIR }
    $windowsData = Join-Path $env:LOCALAPPDATA "TIM\data"
    if ($env:LOCALAPPDATA -and (Test-Path $windowsData)) { return $windowsData }
    return (Join-Path $Root "data")
}

function Get-BackupRoot {
    if ($env:LOCALAPPDATA) {
        return (Join-Path $env:LOCALAPPDATA "TIM\backups")
    }
    return (Join-Path $Root "backups")
}

function Get-BackupPlan {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    return (Join-Path (Get-BackupRoot) ("update-" + $stamp))
}

function Test-TimHealth {
    try {
        $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 $HealthUrl
        return ($response.StatusCode -eq 200)
    }
    catch {
        return $false
    }
}

function Wait-TimHealth([int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-TimHealth) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Test-PortListening([int]$Port) {
    $pattern = "127\.0\.0\.1:$Port\s+0\.0\.0\.0:0\s+LISTENING"
    return [bool](netstat -ano | Select-String $pattern)
}

function Wait-PortFree([int]$Port, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (-not (Test-PortListening $Port)) { return $true }
        Start-Sleep -Milliseconds 300
    }
    return (-not (Test-PortListening $Port))
}

function Get-RunningTim {
    Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -and
            $_.CommandLine -like "*app.desktop*" -and
            $_.CommandLine -like "*$Root*"
        }
}

function Close-TimWindows([object[]]$Processes) {
    if (-not ("TimUpdate.Win" -as [type])) {
        Add-Type -Namespace TimUpdate -Name Win -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);
'@
    }
    # .venv\Scripts\pythonw.exe is a small launcher. It starts the real
    # pythonw.exe as its child, and only the child owns the window. The launcher
    # has no window, so the close message cannot reach it. It does exit by
    # itself as soon as its child exits, so we close the window first and then
    # wait for both processes.
    $windows = 0
    foreach ($item in $Processes) {
        $proc = Get-Process -Id $item.ProcessId -ErrorAction SilentlyContinue
        if (-not $proc) { continue }
        if ($proc.MainWindowHandle -eq [IntPtr]::Zero) { continue }
        $null = [TimUpdate.Win]::PostMessage($proc.MainWindowHandle, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero)
        $windows = $windows + 1
    }
    $left = $Processes.Count
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        $left = @($Processes | Where-Object { Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }).Count
        if ($left -eq 0) { break }
        Start-Sleep -Milliseconds 250
    }
    $forced = @()
    if ($left -gt 0) {
        foreach ($item in $Processes) {
            $proc = Get-Process -Id $item.ProcessId -ErrorAction SilentlyContinue
            if (-not $proc) { continue }
            $forced += ("{0} ({1})" -f $item.ProcessId, $proc.ProcessName)
            Stop-Process -Id $item.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
    return [pscustomobject]@{ Windows = $windows; Followed = $Processes.Count - $windows; Forced = @($forced) }
}

function Remove-OldBackups([string]$Root, [string]$KeepPath, [int]$Keep) {
    # Each backup holds a full copy of the data, so keep only the newest few.
    if ($Keep -lt 1) { $Keep = 1 }
    $kept = @()
    $removed = @()
    $failed = @()
    if (-not (Test-Path $Root)) {
        return [pscustomobject]@{ Kept = @(); Removed = @(); Failed = @() }
    }
    $folders = @(Get-ChildItem -Path $Root -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like "update-*" } |
        Sort-Object -Property Name -Descending)
    foreach ($folder in $folders) {
        if ($kept.Count -lt $Keep -or ($KeepPath -and $folder.FullName -eq $KeepPath)) {
            $kept += $folder.Name
            continue
        }
        try {
            Remove-Item -Path $folder.FullName -Recurse -Force -ErrorAction Stop
            $removed += $folder.Name
        }
        catch {
            $failed += $folder.Name
        }
    }
    return [pscustomobject]@{ Kept = @($kept); Removed = @($removed); Failed = @($failed) }
}

function New-DataBackup([string]$DataPath) {
    if (-not (Test-Path $DataPath)) {
        return [pscustomobject]@{
            Path    = $null
            Failed  = $false
            Message = "There is no data folder yet, so there is nothing to back up."
        }
    }
    $present = @($DataItems | Where-Object { Test-Path (Join-Path $DataPath $_) })
    if ($present.Count -eq 0) {
        return [pscustomobject]@{
            Path    = $null
            Failed  = $false
            Message = "The data folder is empty, so there is nothing to back up."
        }
    }
    $dest = Get-BackupPlan
    try {
        New-Item -ItemType Directory -Path $dest -Force | Out-Null
        foreach ($name in $present) {
            $source = Join-Path $DataPath $name
            $target = Join-Path $dest $name
            if (Test-Path $source -PathType Container) {
                Copy-Item -Path $source -Destination $target -Recurse -Force
            }
            else {
                Copy-Item -Path $source -Destination $target -Force
            }
        }
    }
    catch {
        return [pscustomobject]@{
            Path    = $null
            Failed  = $true
            Message = "The data backup failed: $($_.Exception.Message)"
        }
    }
    return [pscustomobject]@{ Path = $dest; Failed = $false; Message = "Data backed up to $dest" }
}

function Restore-DataBackup([string]$BackupPath, [string]$DataPath) {
    if (-not $BackupPath -or -not (Test-Path $BackupPath)) {
        return [pscustomobject]@{ Ok = $false; Message = "There was no backup to put back." }
    }
    try {
        if (-not (Test-Path $DataPath)) { New-Item -ItemType Directory -Path $DataPath -Force | Out-Null }
        foreach ($item in Get-ChildItem -Path $BackupPath -Force) {
            $target = Join-Path $DataPath $item.Name
            if ($item.PSIsContainer) {
                Copy-Item -Path $item.FullName -Destination $target -Recurse -Force
            }
            else {
                Copy-Item -Path $item.FullName -Destination $target -Force
            }
        }
        return [pscustomobject]@{ Ok = $true; Message = "Data restored from $BackupPath" }
    }
    catch {
        return [pscustomobject]@{ Ok = $false; Message = "The data backup could not be put back: $($_.Exception.Message)" }
    }
}

function Write-UpdateLog([string]$DataPath, [string]$ResultText, [string]$FromCommit, [string]$ToCommit, [string]$Extra) {
    $logPath = Join-Path $DataPath "update.log"
    try {
        if (-not (Test-Path $DataPath)) { New-Item -ItemType Directory -Path $DataPath -Force | Out-Null }
        $line = "{0} | result={1} | from={2} to={3} | {4}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $ResultText, $FromCommit, $ToCommit, $Extra
        Add-Content -Path $logPath -Value $line -Encoding UTF8
        Write-Output "Update log: $logPath"
    }
    catch {
        Write-Output "The update log could not be written: $($_.Exception.Message)"
    }
}

function Start-TimApp([string]$RootPath, [int]$Seconds) {
    $message = ""
    $launcher = Join-Path $PSScriptRoot "tim-launch.ps1"
    if (Test-Path $launcher) {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $launcher
        if ($LASTEXITCODE -ne 0) {
            $message = "The launcher could not start T.I.M."
        }
    }
    else {
        $pythonw = Join-Path $RootPath ".venv\Scripts\pythonw.exe"
        if (-not (Test-Path $pythonw)) {
            return [pscustomobject]@{
                Started = $false
                Message = "No .venv\Scripts\pythonw.exe was found, so T.I.M. cannot start."
            }
        }
        Start-Process -FilePath $pythonw -ArgumentList @("-m", "app.desktop") -WorkingDirectory $RootPath
    }
    $started = Wait-TimHealth $Seconds
    return [pscustomobject]@{ Started = $started; Message = $message }
}

function Invoke-Rollback([string]$Result, [string]$Reason, [string]$BackupPath, [string]$OldCommit, [string]$RootPath, [string]$DataPath, [switch]$SkipRestart) {
    Write-Output ""
    Write-Output ("Update failed: {0}" -f $Reason)
    Write-Output ("Putting the old version back (commit {0})..." -f $OldCommit)
    & git reset --hard $OldCommit
    if ($LASTEXITCODE -ne 0) {
        Write-Output "git reset --hard $OldCommit failed. Fix the checkout by hand."
    }
    else {
        Write-Output "The old commit is back in place."
    }
    $restored = Restore-DataBackup -BackupPath $BackupPath -DataPath $DataPath
    Write-Output $restored.Message
    Write-UpdateLog -DataPath $DataPath -ResultText ("{0}, rolled back" -f $Result) -FromCommit $OldCommit -ToCommit $OldCommit -Extra ("reason={0}; backup={1}" -f $Reason, $BackupPath)
    if (-not $SkipRestart) {
        Write-Output "Starting the old version again..."
        $started = Start-TimApp -RootPath $RootPath -Seconds 45
        if ($started.Message) { Write-Output $started.Message }
        if ($started.Started) {
            Write-Output "The old version is running again."
        }
        else {
            Write-Output "T.I.M. did not start. Read the log in the data folder, then run scripts\install_windows.ps1 by hand."
        }
    }
    exit 1
}

$BeforeText = & git rev-parse --short HEAD
if ($LASTEXITCODE -ne 0 -or -not $BeforeText) {
    Stop-WithError "git could not read the current commit. The update did not start."
}
$Before = "$BeforeText".Trim()
$DataDir = Get-DataDir
$Branch = & git symbolic-ref --quiet --short HEAD 2>$null
$OnBranch = ($LASTEXITCODE -eq 0 -and $Branch)
if (-not $OnBranch -and -not $Version) {
    Stop-WithError "This copy is on a tag, not on a branch, so it cannot pull. Run: git checkout main    Then run this script again."
}

Write-Output "T.I.M. is at commit $Before."
Write-Output "Checkout: $Root"
Write-Output "Data folder: $DataDir"

$Dirty = @(& git status --porcelain)
$Untracked = @($Dirty | Where-Object { $_ -match '^\?\?' })
$Changed = @($Dirty | Where-Object { $_ -notmatch '^\?\?' })
$IconChanges = @($Changed | Where-Object { $_ -match 'app/static/icons/' })
$OtherChanges = @($Changed | Where-Object { $_ -notmatch 'app/static/icons/' })

$Running = @(Get-RunningTim)

if ($CheckOnly) {
    Write-Output "Check only. Nothing will change."
    if ($Version) {
        Write-Output "Install tag: $Version (the copy will be on a tag, not on a branch)."
    }
    else {
        Write-Output "Update to: the latest commit on branch $Branch."
    }
    if ($NoBackup) {
        Write-Output "Back up: skipped (-NoBackup)."
    }
    elseif (Test-Path $DataDir) {
        Write-Output "Back up: copy the data folder to $(Get-BackupPlan)"
    }
    else {
        Write-Output "Back up: no data folder yet, so there is nothing to copy."
    }
    if (-not $NoBackup) {
        Write-Output ("Old backups: keep the newest {0} in {1}." -f $KeepBackups, (Get-BackupRoot))
    }
    if ($Running.Count -gt 0) {
        Write-Output ("Close: {0} open T.I.M. process(es), with a window close message, then wait for port 8844 to be free." -f $Running.Count)
        Write-Output "Close: launcher processes have no window, so they are left to close on their own."
    }
    else {
        Write-Output "Close: T.I.M. is not running."
    }
    if ($NoRestart) {
        Write-Output "After the install: skipped (-NoRestart), T.I.M. stays closed."
    }
    else {
        Write-Output "After the install: start T.I.M. again with scripts\tim-launch.ps1 and wait for /api/health."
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
    if ($Version) {
        Write-Output "Then it runs: git fetch --tags, git checkout tags\$Version, then scripts\install_windows.ps1"
    }
    else {
        Write-Output "Then it runs: git pull --ff-only, then scripts\install_windows.ps1"
    }
    Write-Output "Log: $(Join-Path $DataDir 'update.log')"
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
    Write-Output ("Closing {0} open T.I.M. process(es)..." -f $Running.Count)
    $closed = Close-TimWindows -Processes $Running
    Write-Output ("Sent the window close message to {0} window(s)." -f $closed.Windows)
    if ($closed.Followed -gt 0) {
        Write-Output ("{0} launcher process(es) have no window. They close by themselves after the window closes." -f $closed.Followed)
    }
    if ($closed.Forced.Count -gt 0) {
        Write-Output ("{0} process(es) stayed open, so they were stopped: {1}" -f $closed.Forced.Count, ($closed.Forced -join ", "))
    }
    if (-not (Wait-PortFree 8844 20)) {
        Stop-WithError "Port 8844 is still in use, so the update stopped before it changed any file. Close T.I.M. by hand, then run the script again."
    }
    Write-Output "Port 8844 is free."
}

$Backup = $null
if ($NoBackup) {
    Write-Output "Backup skipped (-NoBackup)."
}
else {
    $backupResult = New-DataBackup -DataPath $DataDir
    Write-Output $backupResult.Message
    if ($backupResult.Failed) {
        Stop-WithError "Update stopped: the data backup failed. Nothing was pulled or installed."
    }
    $Backup = $backupResult.Path
    $pruned = Remove-OldBackups -Root (Get-BackupRoot) -KeepPath $Backup -Keep $KeepBackups
    if ($pruned.Removed.Count -gt 0) {
        Write-Output ("Removed {0} old backup(s) to keep the newest {1}." -f $pruned.Removed.Count, $KeepBackups)
    }
    if ($pruned.Failed.Count -gt 0) {
        Write-Output ("{0} old backup(s) could not be removed: {1}" -f $pruned.Failed.Count, ($pruned.Failed -join ", "))
    }
}

if ($Version) {
    Write-Output "Fetching tags from GitHub..."
    & git fetch --tags --quiet origin 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Output "The data backup is at $Backup"
        Stop-WithError "GitHub could not be reached, so tag $Version was not fetched. Check the connection, then run the script again."
    }
    $tagFound = & git rev-parse --verify --quiet "refs/tags/$Version"
    if (-not $tagFound) {
        Stop-WithError "There is no tag $Version in this copy. Run: git tag --list    Then run the script again."
    }
    Write-Output "Switching to tag $Version..."
    & git -c advice.detachedHead=false checkout "tags/$Version"
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError "git could not switch to tag $Version. Nothing was installed. The data backup is at $Backup"
    }
}
else {
    Write-Output "Pulling the latest changes from GitHub..."
    $Pull = & git pull --ff-only 2>&1
    $PullExit = $LASTEXITCODE
    $Pull | ForEach-Object { Write-Output "$_" }
    if ($PullExit -ne 0) {
        $PullText = ($Pull | Out-String)
        if ($PullText -match 'untracked working tree files would be overwritten') {
            Stop-WithError "Update stopped: GitHub added a file with the same name as an untracked file in this copy. Move that file away or delete it, then run the script again."
        }
        $Ahead = & git rev-list --count "@{upstream}..HEAD" 2>$null
        $Behind = & git rev-list --count "HEAD..@{upstream}" 2>$null
        if ($Ahead -and $Behind -and [int]$Ahead -gt 0 -and [int]$Behind -gt 0) {
            Stop-WithError ("Update stopped: this copy has {0} commit(s) that are not on GitHub, and GitHub has {1} new one(s). Push your commits, or run: git reset --hard origin/main    Then run this script again." -f $Ahead, $Behind)
        }
        Stop-WithError "Update stopped: git pull failed, so nothing was reinstalled. Read the git message above, then run the script again."
    }
}

$AfterText = & git rev-parse --short HEAD
$After = "$AfterText".Trim()
if ($After -eq $Before) {
    Write-Output "Already up to date at $After."
}
elseif ($Version) {
    Write-Output "Now on tag $Version (commit $After)."
    Write-Output "Run the script without -Version to return to branch main."
}
else {
    Write-Output "Updated from $Before to $After."
}

Write-Output "Installing the Windows app..."
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Install
if ($LASTEXITCODE -ne 0) {
    Invoke-Rollback -Result "install failed" -Reason "scripts\install_windows.ps1 did not finish. Read the output above." -BackupPath $Backup -OldCommit $Before -RootPath $Root -DataPath $DataDir -SkipRestart:$NoRestart
}

if (-not $NoRestart) {
    Write-Output "Starting T.I.M. again..."
    $started = Start-TimApp -RootPath $Root -Seconds 45
    if ($started.Message) { Write-Output $started.Message }
    if (-not $started.Started) {
        Invoke-Rollback -Result "start check failed" -Reason "T.I.M. did not answer on $HealthUrl after 45 seconds." -BackupPath $Backup -OldCommit $Before -RootPath $Root -DataPath $DataDir
    }
    Write-Output "T.I.M. is running on $HealthUrl"
}

Write-UpdateLog -DataPath $DataDir -ResultText "finished" -FromCommit $Before -ToCommit $After -Extra ("backup=$Backup")
Write-Output "Update finished at commit $After."
if ($NoRestart) {
    Write-Output "Open T.I.M. from the Desktop or Start Menu shortcut."
}
else {
    Write-Output "T.I.M. is open in its window."
}
