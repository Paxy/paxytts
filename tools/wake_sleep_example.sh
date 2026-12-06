#!/bin/sh
# Minimal example of the two shell commands the gateway needs.
# 1) power on   — Wake-on-LAN (needs the NIC's MAC; enable WoL in BIOS + OS)
# 2) suspend    — over SSH, with a sudoers rule so it does not ask for a password
#
# /etc/sudoers.d/tts-suspend on the GPU box:
#   tts ALL=(root) NOPASSWD: /bin/systemctl suspend
#
# gateway environment:
#   WAKE_CMD=/usr/bin/wakeonlan AA:BB:CC:DD:EE:FF
#   SLEEP_CMD=/usr/bin/ssh -o BatchMode=yes tts@192.168.1.50 sudo -n systemctl suspend
set -e
MAC=${MAC:-AA:BB:CC:DD:EE:FF}
HOST=${HOST:-192.168.1.50}
case "${1:-}" in
  on)    wakeonlan "$MAC" ;;
  off)    ssh -o BatchMode=yes "tts@$HOST" 'sudo -n systemctl suspend' ;;
  state)  ping -c1 -W1 "$HOST" >/dev/null 2>&1 && echo awake || echo asleep ;;
  *)      echo "usage: $0 {on|off|state}"; exit 2 ;;
esac
