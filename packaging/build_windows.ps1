# Build the T.I.M. Windows bundle: a folder the app needs no Python and no git for.
#
#   powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
#
# Output: dist\TIM\T.I.M..exe, dist\T.I.M.-bundle.zip, and (with Inno Setup 6)
# dist\T.I.M.-Setup.exe plus dist\T.I.M.-Setup.exe.sha256.
$ErrorActionPreference = "Stop"

function Stop-WithError([string]$Message) {
    [Console]::Error.WriteLine($Message)
    exit 1
}

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    Stop-WithError "No virtualenv found. Run scripts\install_windows.ps1 first, then build again."
}

Write-Output "Installing the build requirements..."
& $Python -m pip install --quiet -r (Join-Path $Root "requirements.txt") -r (Join-Path $Root "requirements-desktop.txt") -r (Join-Path $Root "requirements-packaging.txt")
if ($LASTEXITCODE -ne 0) {
    Stop-WithError "pip could not install the build requirements. The build did not start."
}

$Build = Join-Path $Root "build"
$Dist = Join-Path $Root "dist"
foreach ($Folder in @($Build, $Dist)) {
    if (Test-Path $Folder) {
        Remove-Item $Folder -Recurse -Force
    }
}

Write-Output "Running PyInstaller. This takes a few minutes..."
& $Python -m PyInstaller --noconfirm --clean --distpath $Dist --workpath $Build (Join-Path $Root "packaging\TIM.spec")
if ($LASTEXITCODE -ne 0) {
    Stop-WithError "PyInstaller failed. The bundle was not built. Read the errors above."
}

$Exe = Join-Path $Dist "TIM\T.I.M..exe"
if (-not (Test-Path $Exe)) {
    Stop-WithError "PyInstaller finished, but $Exe is missing."
}

$Size = [math]::Round(((Get-ChildItem (Join-Path $Dist "TIM") -Recurse -File | Measure-Object -Property Length -Sum).Sum / 1MB), 1)
Write-Output "Bundle: $Exe"
Write-Output "Size:   $Size MB"

$Zip = Join-Path $Dist "T.I.M.-bundle.zip"
if (Test-Path $Zip) {
    Remove-Item $Zip -Force
}
Compress-Archive -Path (Join-Path $Dist "TIM\*") -DestinationPath $Zip -CompressionLevel Optimal
Write-Output "Zip:    $Zip"

$Iscc = @(
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($Iscc) {
    $VersionLine = Select-String -Path (Join-Path $Root "app\__init__.py") -Pattern '__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
    $AppVersion = if ($VersionLine) { $VersionLine.Matches[0].Groups[1].Value } else { "1.0.0" }
    Write-Output "Building the installer for version $AppVersion with $Iscc ..."
    & $Iscc "/DAppVersion=$AppVersion" (Join-Path $Root "packaging\TIM.iss")
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError "Inno Setup failed. The bundle is built; the installer is not."
    }
    $Setup = Join-Path $Dist "T.I.M.-Setup.exe"
    Write-Output "Installer: $Setup"
    if (Test-Path $Setup) {
        # The update script checks this SHA256 before it runs an installer.
        $Hash = (Get-FileHash -Algorithm SHA256 -Path $Setup).Hash.ToLowerInvariant()
        Set-Content -Path "$Setup.sha256" -Value "$Hash  T.I.M.-Setup.exe" -Encoding ASCII
        Write-Output "Checksum:  $Setup.sha256"
    }
}
else {
    Write-Output "Inno Setup 6 is not installed, so T.I.M.-Setup.exe was not built."
    Write-Output "Install it from https://jrsoftware.org/isdl.php and run this script again."
}

Write-Output "Done. Run the bundle with: $Exe"
