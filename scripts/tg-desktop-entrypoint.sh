#!/usr/bin/env bash
set -euo pipefail

mkdir -p /config/Downloads /config/.local/share/TelegramDesktop/tdata
rm -f /tmp/.X99-lock

Xvfb :99 -nolisten tcp -screen 0 1280x800x24 -ac +extension GLX +render -noreset &
sleep 1

openbox &
sleep 0.5

# 自动守护官方 Telegram Desktop（若被关闭则自动拉起，保持持久 tdata 与 /config/Downloads）
(
  while true; do
    /opt/telegram/Telegram -workdir /config/.local/share/TelegramDesktop || true
    sleep 2
  done
) &

x11vnc -display :99 -forever -shared -nopw -rfbport 5900 -listen 127.0.0.1 -no6 -noipv6 -rfbportv6 0 -listenv6 ::1 -quiet &
sleep 0.5

exec websockify --web /usr/share/novnc "${UMD_DESKTOP_BIND:-0.0.0.0}:6080" 127.0.0.1:5900
