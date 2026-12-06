#!/bin/sh

app_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd) || exit 1
python=/usr/bin/python3
if [ -n "$HOME" ] && [ -x "$HOME/wifi-lab-python/python/bin/python3" ]; then
    python="$HOME/wifi-lab-python/python/bin/python3"
fi

exec "$python" "$app_dir/main.py" "$@"
