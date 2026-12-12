#!/bin/sh
set -e

app_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd) || exit 1

python=python3
if [ -n "$HOME" ] && [ -x "$HOME/wifi-lab-python/python/bin/python3" ]; then
    python="$HOME/wifi-lab-python/python/bin/python3"
fi

# Re-exec under sudo once, preserving the bits Tk needs to reach the display.
if [ "$(id -u)" -ne 0 ]; then
    exec sudo --preserve-env=DISPLAY,XAUTHORITY,XDG_RUNTIME_DIR,WAYLAND_DISPLAY \
        "$0" "$@"
fi

exec "$python" "$app_dir/main.py" "$@"