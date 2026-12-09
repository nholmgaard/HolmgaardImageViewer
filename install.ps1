# install.ps1 - Install or upgrade HolmgaardImageViewer on Windows.
#
# Run once to install; run again at any time to upgrade to the current
# source tree.  Settings (settings.json) are never overwritten.
#
# Usage (from PowerShell in the repo root):
#   powershell -ExecutionPolicy Bypass -File install.ps1
#
# Installed locations:
#   %LOCALAPPDATA%\HolmgaardImageViewer\          application + venv
#   %APPDATA%\Microsoft\Windows\Start Menu\Programs\HolmgaardImageViewer.lnk
#   %LOCALAPPDATA%\HolmgaardImageViewer\assets\icon.ico   (generated from SVG)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$AppName      = "HolmgaardImageViewer"
$ScriptDir    = Split-Path -Parent $MyInvocation.MyCommand.Definition
$InstallDir   = "$env:LOCALAPPDATA\$AppName"
$VenvDir      = "$InstallDir\.venv"
$PythonExe    = "$VenvDir\Scripts\python.exe"
$PythonwExe   = "$VenvDir\Scripts\pythonw.exe"   # runs without a console window
$StartMenuDir = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs"
$ShortcutPath = "$StartMenuDir\$AppName.lnk"
$SvgPath      = "$InstallDir\assets\icon.svg"
$IcoPath      = "$InstallDir\assets\icon.ico"

function Step { param([string]$Msg) Write-Host "==> $Msg" -ForegroundColor Cyan }
function Info { param([string]$Msg) Write-Host "    $Msg" }

# -- 1. sync source files ------------------------------------------------------

Step "Syncing source to $InstallDir"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

robocopy $ScriptDir $InstallDir /E /PURGE `
    /XD ".venv" "venv" ".git" "__pycache__" "$ScriptDir\Billeder" `
    /XF "*.pyc" "*.pyo" "settings.json" "nohup.out" `
    /NP /NFL /NDL | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy failed (exit code $LASTEXITCODE)" }

# -- 2. Python 3.10+ -----------------------------------------------------------

Step "Checking for Python 3.10+"

function Find-Python {
    foreach ($cmd in @("python", "py", "python3")) {
        try {
            $ok = & $cmd -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return $cmd }
        } catch {}
    }
    return $null
}

$python = Find-Python

if (-not $python) {
    # Try winget first (available on Windows 10 1709+ and Windows 11)
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Step "Python not found - installing via winget"
        try {
            winget install Python.Python.3.13 `
                --silent `
                --accept-source-agreements `
                --accept-package-agreements
            # Refresh PATH for this session
            $env:PATH = [System.Environment]::GetEnvironmentVariable("PATH", "User") + ";" +
                        [System.Environment]::GetEnvironmentVariable("PATH", "Machine") + ";" +
                        $env:PATH
        } catch {
            Info "winget install failed: $_"
        }
    }

    $python = Find-Python

    if (-not $python) {
        # Fall back to direct download from python.org
        $installer = "$env:TEMP\python-installer.exe"
        $url = "https://www.python.org/ftp/python/3.13.3/python-3.13.3-amd64.exe"
        Step "Downloading Python 3.13.3 installer from python.org"
        Invoke-WebRequest -Uri $url -OutFile $installer -UseBasicParsing
        Step "Running Python installer (silent, current user)"
        Start-Process -FilePath $installer `
            -ArgumentList "/quiet", "InstallAllUsers=0", "PrependPath=1", "Include_test=0" `
            -Wait
        Remove-Item $installer -ErrorAction SilentlyContinue
        # Refresh PATH
        $env:PATH = [System.Environment]::GetEnvironmentVariable("PATH", "User") + ";" +
                    [System.Environment]::GetEnvironmentVariable("PATH", "Machine") + ";" +
                    $env:PATH
        $python = Find-Python
    }

    if (-not $python) {
        throw "Python 3.10+ installation failed. Please install manually from https://www.python.org/ and re-run this script."
    }
    Info "Python installed successfully."
}

Info "Using: $(& $python --version)"

# -- ffmpeg (video thumbnails) -------------------------------------------------

Step "Checking for ffmpeg"

if (Get-Command ffmpeg -ErrorAction SilentlyContinue) {
    Info "ffmpeg already installed."
} elseif (Get-Command winget -ErrorAction SilentlyContinue) {
    Step "Installing ffmpeg via winget"
    winget install Gyan.FFmpeg `
        --silent `
        --accept-source-agreements `
        --accept-package-agreements
    if ($LASTEXITCODE -ne 0) {
        Info "Warning: ffmpeg install failed. Videos will have no thumbnails."
    }
} else {
    Info "Warning: winget not found. Install ffmpeg manually to get video thumbnails."
}

# -- 3. virtual environment ----------------------------------------------------

if (-not (Test-Path $VenvDir)) {
    Step "Creating virtual environment"
    & $python -m venv $VenvDir
} else {
    Step "Virtual environment already exists - upgrading packages"
}

Step "Installing / upgrading Python dependencies"
# pip.exe cannot replace itself on Windows, so go through python -m pip.
& $PythonExe -m pip install --quiet --upgrade pip
& $PythonExe -m pip install --quiet --upgrade -r "$InstallDir\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw "Installing Python dependencies failed (see pip output above)." }

# -- 4. generate ICO icon from SVG --------------------------------------------

Step "Generating icon.ico from icon.svg"

$makeIco = "$env:TEMP\$AppName-make-ico.py"
@'
import sys, struct
from PySide6.QtWidgets import QApplication
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtGui import QImage, QPainter
from PySide6.QtCore import Qt, QByteArray, QBuffer, QIODevice

svg_path, ico_path = sys.argv[1], sys.argv[2]
app = QApplication.instance() or QApplication([])
renderer = QSvgRenderer(svg_path)
if not renderer.isValid():
    print(f"    Warning: could not load SVG from {svg_path}", file=sys.stderr)
    sys.exit(1)

sizes = [256, 64, 48, 32, 16]
png_blobs = []
for size in sizes:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    renderer.render(p)
    p.end()
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenMode.WriteOnly)
    img.save(buf, "PNG")
    png_blobs.append(bytes(ba))

# Write ICO with embedded PNGs (valid on Windows Vista+)
n = len(sizes)
offset = 6 + n * 16  # ICONDIR + ICONDIRENTRY array
offsets = []
for blob in png_blobs:
    offsets.append(offset)
    offset += len(blob)

with open(ico_path, "wb") as f:
    f.write(struct.pack("<HHH", 0, 1, n))
    for size, blob, off in zip(sizes, png_blobs, offsets):
        s = 0 if size == 256 else size   # 256 stored as 0 per ICO spec
        f.write(struct.pack("<BBBBHHII", s, s, 0, 0, 1, 32, len(blob), off))
    for blob in png_blobs:
        f.write(blob)

print(f"    Icon written: {ico_path}")
'@ | Set-Content -Path $makeIco -Encoding UTF8

try {
    & $PythonExe $makeIco $SvgPath $IcoPath
    if ($LASTEXITCODE -ne 0) { throw "non-zero exit" }
} catch {
    Info "Warning: ICO generation failed ($_). The app will still work; add the icon manually if needed."
} finally {
    Remove-Item $makeIco -ErrorAction SilentlyContinue
}

# -- 5. Start Menu shortcut ----------------------------------------------------

Step "Creating Start Menu shortcut"
New-Item -ItemType Directory -Force -Path $StartMenuDir | Out-Null

$shell     = New-Object -ComObject WScript.Shell
$shortcut  = $shell.CreateShortcut($ShortcutPath)
$shortcut.TargetPath       = $PythonwExe
$shortcut.Arguments        = "`"$InstallDir\main.py`""
$shortcut.WorkingDirectory = $InstallDir
if (Test-Path $IcoPath) { $shortcut.IconLocation = $IcoPath }
$shortcut.Description = "Full-screen photo viewer with category tagging and grid view"
$shortcut.Save()

Info "Shortcut created: $ShortcutPath"
Info "To pin to the taskbar: right-click the Start Menu entry -> 'Pin to taskbar'."

# -- 6. completion -------------------------------------------------------------

Write-Host ""
Write-Host "Installation complete." -ForegroundColor Green
Write-Host ""
Write-Host "  Launch:    Start Menu -> $AppName"
Write-Host "  Log file:  $env:TEMP\$AppName.log"
Write-Host "  Settings:  $InstallDir\settings.json"
Write-Host ""
