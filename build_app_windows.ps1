# Build DX Spotter as a Windows executable.
# Run from the project root in PowerShell:  .\build_app_windows.ps1
# (If scripts are blocked:  powershell -ExecutionPolicy Bypass -File .\build_app_windows.ps1)
$ErrorActionPreference = "Stop"

$ProjectRoot = $PSScriptRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$Pyi = Join-Path $ProjectRoot ".venv\Scripts\pyinstaller.exe"
$BuildDir = Join-Path $ProjectRoot "build_windows"
$DistDir = Join-Path $ProjectRoot "dist_windows"

# Stop on a failed native command (PowerShell only does this for cmdlets)
function Invoke-Checked {
    param([string]$Step, [scriptblock]$Command)
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "Build stopped: $Step failed (exit code $LASTEXITCODE)."
    }
}

Set-Location $ProjectRoot

Write-Host "=== Step 1: Ensure project dependencies (incl. pyinstaller) are installed ==="
# --inexact keeps packages installed outside the lock file.  The sleep / wake
# notifications (src/power_events.py) need nothing extra on Windows (ctypes).
Invoke-Checked "uv sync" { uv sync --inexact }
if (-not (Test-Path $Pyi)) {
    Write-Host "    Adding pyinstaller to dev dependencies..."
    Invoke-Checked "uv add" { uv add --dev pyinstaller }
}
Write-Host "    Python:      $(& $Python --version)"
Write-Host "    pyinstaller: $(& $Pyi --version)"

Write-Host "=== Step 2: Download fresh CTY country file ==="
$CtyPath = Join-Path $ProjectRoot "src\data\cty.plist"
New-Item -ItemType Directory -Force -Path (Split-Path $CtyPath) | Out-Null
Invoke-Checked "CTY download" {
    & $Python -c @"
import sys
import urllib.request

url = 'https://www.country-files.com/cty/cty.plist'
print(f'    Downloading {url}')
urllib.request.urlretrieve(url, sys.argv[1])
print(f'    Saved: {sys.argv[1]}')
"@ $CtyPath
}

Write-Host "=== Step 2b: Ensure Natural Earth map files are present ==="
# Not kept in the repository (too large); downloaded on the first build after
# asking the user.  The build stops here if they are missing and declined.
Invoke-Checked "Natural Earth check (the map files are required)" {
    & $Python (Join-Path $ProjectRoot "src\tools\fetch_naturalearth.py")
}

Write-Host "=== Step 3: Clean previous Windows build artifacts ==="
foreach ($dir in @($BuildDir, $DistDir)) {
    if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
}

Write-Host "=== Step 4: Build Windows executable ==="
Invoke-Checked "pyinstaller" {
    & $Pyi --noconfirm --clean `
        --workpath $BuildDir `
        --distpath $DistDir `
        (Join-Path $ProjectRoot "dx-spotter.spec")
}

Write-Host ""
Write-Host "=== Build complete ==="
Write-Host "    Executable: $DistDir\DXSpotter\DXSpotter.exe"
