#!/bin/zsh
set -e
export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin:$HOME/Library/Android/sdk/platform-tools"
for pilot_python in "${0:A:h}/.venv/bin/python" python3 /usr/local/bin/python3; do
    if "$pilot_python" -c 'import tkinter, websocket' 2>/dev/null; then
        exec "$pilot_python" "${0:A:h}/reliability/package-src/android_panel.py"
    fi
done
print -u2 'Нужен Python с Tkinter и websocket-client (см. README.txt).'
exit 1
