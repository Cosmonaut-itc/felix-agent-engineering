#!/bin/bash
# Corre temporales-android.ps1 en el Windows del desk. Se apaga con android.off.
set -u
ESTADO="$HOME/.local/state/pao/limpieza-desk"
LOG="$HOME/.local/state/limpieza-remote-run.log"
PS="${PS:-/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe}"
[ -e "$ESTADO/android.off" ] && exit 0
guion=$(iconv -f UTF-8 -t UTF-16LE "$(dirname "$0")/temporales-android.ps1" | base64 -w0) || exit 1
cd /mnt/c 2>/dev/null || cd /
salida=$(timeout 120 "$PS" -NoProfile -NonInteractive -EncodedCommand "$guion" 2>/dev/null | tr -d '\r' | grep '^android ')
echo "$(date -u +%FT%TZ) ${salida:-android: Windows no respondió; no sé qué se borró}" >> "$LOG"
[ -n "$salida" ]
