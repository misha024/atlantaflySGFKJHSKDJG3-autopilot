#!/bin/zsh
set -e
export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin:$HOME/Library/Android/sdk/platform-tools"
exec python3 "${0:A:h}/reliability/package-src/android_console.py" "$@"
