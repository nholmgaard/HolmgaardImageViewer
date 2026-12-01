#!/usr/bin/env bash
# install.sh — Install or upgrade HolmgaardImageViewer.
#
# Run once to install; run again at any time to upgrade to the current
# source tree.  Settings (settings.json) are never overwritten.
#
# Usage:
#   bash install.sh
#
# Installed locations:
#   ~/.local/share/HolmgaardImageViewer/              application + venv
#   ~/.local/bin/HolmgaardImageViewer                 launcher script
#   ~/.local/share/applications/HolmgaardImageViewer.desktop
#   ~/.local/share/icons/hicolor/scalable/apps/HolmgaardImageViewer.svg

set -euo pipefail

APP_NAME="HolmgaardImageViewer"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${HOME}/.local/share/${APP_NAME}"
BIN_DIR="${HOME}/.local/bin"
DESKTOP_DIR="${HOME}/.local/share/applications"
ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
LAUNCHER="${BIN_DIR}/${APP_NAME}"
DESKTOP_FILE="${DESKTOP_DIR}/${APP_NAME}.desktop"
VENV="${INSTALL_DIR}/.venv"

# ── helpers ───────────────────────────────────────────────────────────────────

step() { echo "==> $*"; }
info() { echo "    $*"; }

# ── 1. sync source files ──────────────────────────────────────────────────────

step "Syncing source to ${INSTALL_DIR}"
mkdir -p "${INSTALL_DIR}"

rsync -a --delete \
    --exclude='.venv/'        \
    --exclude='/venv/'        \
    --exclude='.git/'         \
    --exclude='__pycache__/'  \
    --exclude='*.pyc'         \
    --exclude='*.pyo'         \
    --exclude='settings.json' \
    --exclude='nohup.out'     \
    --exclude='/Billeder/'    \
    "${SCRIPT_DIR}/" "${INSTALL_DIR}/"

# ── 2. virtual environment ────────────────────────────────────────────────────

CURRENT_PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
VENV_PY_VER="$(grep '^version' "${VENV}/pyvenv.cfg" 2>/dev/null | awk '{print $3}' | cut -d. -f1,2)"

if [[ ! -d "${VENV}" ]]; then
    step "Creating virtual environment (Python ${CURRENT_PY_VER})"
    python3 -m venv "${VENV}"
elif [[ "${VENV_PY_VER}" != "${CURRENT_PY_VER}" ]]; then
    step "Python version changed (${VENV_PY_VER} → ${CURRENT_PY_VER}) — recreating virtual environment"
    rm -rf "${VENV}"
    python3 -m venv "${VENV}"
else
    step "Virtual environment already exists (Python ${CURRENT_PY_VER}) — upgrading packages"
fi

step "Installing / upgrading Python dependencies"
"${VENV}/bin/pip" install --quiet --upgrade pip
"${VENV}/bin/pip" install --quiet --upgrade -r "${INSTALL_DIR}/requirements.txt"

# ── 3. launcher script ────────────────────────────────────────────────────────

step "Writing launcher: ${LAUNCHER}"
mkdir -p "${BIN_DIR}"
cat > "${LAUNCHER}" << LAUNCHER_EOF
#!/usr/bin/env bash
# Auto-generated launcher for HolmgaardImageViewer — do not edit by hand.
# Re-run install.sh to regenerate.
exec "${VENV}/bin/python" "${INSTALL_DIR}/main.py" "\$@"
LAUNCHER_EOF
chmod +x "${LAUNCHER}"

# ── 4. icon ───────────────────────────────────────────────────────────────────

step "Installing icon: ${ICON_DIR}/${APP_NAME}.svg"
mkdir -p "${ICON_DIR}"
cp "${INSTALL_DIR}/assets/icon.svg" "${ICON_DIR}/${APP_NAME}.svg"

# Refresh the icon cache so the icon appears immediately
if command -v gtk-update-icon-cache &>/dev/null; then
    gtk-update-icon-cache -f -t "${HOME}/.local/share/icons/hicolor" 2>/dev/null || true
fi

# ── 5. desktop entry ──────────────────────────────────────────────────────────

step "Writing desktop entry: ${DESKTOP_FILE}"
mkdir -p "${DESKTOP_DIR}"
cat > "${DESKTOP_FILE}" << DESKTOP_EOF
[Desktop Entry]
Version=1.0
Name=HolmgaardImageViewer
GenericName=Image Viewer
Comment=Full-screen photo viewer with category tagging and grid view
Exec=${LAUNCHER}
Icon=${APP_NAME}
Terminal=false
Type=Application
Categories=Graphics;Viewer;Photography;
Keywords=photo;image;viewer;gallery;
StartupNotify=false
DESKTOP_EOF

# Refresh desktop database if available
if command -v update-desktop-database &>/dev/null; then
    update-desktop-database "${DESKTOP_DIR}" 2>/dev/null || true
fi

# ── 6. pin to GNOME dock ──────────────────────────────────────────────────────

step "Pinning to GNOME dock"
python3 << PYEOF
import subprocess, sys, ast

try:
    result = subprocess.run(
        ['gsettings', 'get', 'org.gnome.shell', 'favorite-apps'],
        capture_output=True, text=True, timeout=5,
    )
    if result.returncode != 0:
        print("    GNOME shell not available — skipping dock pin.")
        sys.exit(0)
    raw = result.stdout.strip().lstrip('@as ')
    apps = ast.literal_eval(raw) if raw else []
    desktop_id = '${APP_NAME}.desktop'
    if desktop_id in apps:
        print("    Already pinned to the dock.")
    else:
        apps.append(desktop_id)
        subprocess.run(
            ['gsettings', 'set', 'org.gnome.shell', 'favorite-apps', repr(apps)],
            timeout=5,
        )
        print(f"    Pinned {desktop_id} to the dock.")
except Exception as exc:
    print(f"    Could not pin to dock ({exc}); drag the icon to the dock manually.")
PYEOF

# ── 7. PATH reminder ──────────────────────────────────────────────────────────

echo ""
if echo ":${PATH}:" | grep -q ":${BIN_DIR}:"; then
    info "~/.local/bin is already on your PATH."
else
    echo "NOTE: ~/.local/bin is not on your PATH.  Add this line to ~/.bashrc (or ~/.zshrc):"
    echo ""
    echo '    export PATH="$HOME/.local/bin:$PATH"'
    echo ""
    echo "Then run:  source ~/.bashrc"
fi

echo ""
echo "Installation complete."
echo ""
echo "  Run from terminal:  ${APP_NAME}"
echo "  Log file:           /tmp/${APP_NAME}.log"
echo "  Settings:           ${INSTALL_DIR}/settings.json"
echo ""
