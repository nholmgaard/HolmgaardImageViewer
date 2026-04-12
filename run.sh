#!/bin/bash
cd "$(dirname "$0")"

# If already running, focus the existing window and exit
if pgrep -f "python main.py" > /dev/null 2>&1; then
    wmctrl -a "HolmgaardImageViewer" 2>/dev/null || true
    echo "Already running — focused existing window."
    exit 0
fi

source venv/bin/activate
python main.py &>/tmp/HolmgaardImageViewer-stdout.log &
disown $!
echo "Started PID $!"
