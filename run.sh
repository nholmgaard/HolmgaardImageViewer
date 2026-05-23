#!/bin/bash
cd "$(dirname "$0")"

# If already running, try to focus the existing window and exit
if pgrep -f "python main.py" > /dev/null 2>&1; then
    # wmctrl (X11 only) or xdotool if available; silently skip on Wayland
    wmctrl -a "HolmgaardImageViewer" 2>/dev/null || \
        xdotool search --name "HolmgaardImageViewer" windowactivate 2>/dev/null || true
    echo "Already running — check your taskbar."
    exit 0
fi

source venv/bin/activate
python main.py &>/tmp/HolmgaardImageViewer-stdout.log &
disown $!
echo "Started PID $!"
