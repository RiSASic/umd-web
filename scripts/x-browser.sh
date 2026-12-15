#!/bin/bash
set -eu
umask 077
Xvfb :98 -nolisten tcp -screen 0 900x760x24 -noreset &
sleep 1
openbox &
x11vnc -display :98 -forever -nevershared -dontdisconnect -nosel -nopw -rfbport 5901 -listen 127.0.0.1 -no6 -noipv6 -rfbportv6 0 -quiet &
websockify --web /usr/share/novnc 0.0.0.0:6081 127.0.0.1:5901 &
while true; do
  firefox-esr -no-remote -profile /profile -kiosk https://x.com/i/flow/login >/dev/null 2>&1 &
  browser=$!
  while kill -0 "$browser" 2>/dev/null; do
    if test -f /run/umd-x-control/logout; then
      kill "$browser" || true
      wait "$browser" || true
      # This volume is dedicated to this application, with no host browser mount.
      find /profile -mindepth 1 -delete
      unlink /run/umd-x-control/logout
      break
    fi
    sleep 1
  done
  sleep 2
done
