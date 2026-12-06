# 2. Gateway — the always-on front door

Runs on a machine that is always on (NAS, Raspberry Pi, small VM). Python 3 standard library only — no dependencies.

It exists because the GPU box should sleep, and because a phone should not need to know anything about that.

Responsibilities:

1. **wake** the GPU box when `/tts` arrives and it is asleep (Wake-on-LAN, smart plug, IPMI, Proxmox API — any shell command)
2. **pick an engine**: GPU port first, CPU fallback if the GPU is not ready
3. **shut down** the box after `IDLE_TTL` seconds without requests
4. **block the box's own idle-suspend** while you read (`/hold`), restore it afterwards — otherwise a desktop's
   15-minute idle timer suspends the machine in the middle of a long article
5. **token auth** on everything except `/health`
6. **`/page`**: fetch a URL, strip navigation/ads, return plain text — this is what lets the app read a web page

## 2.1 Install

```bash
sudo mkdir -p /opt/paxytts
sudo cp gateway/tts_gateway.py /opt/paxytts/
chmod +x /opt/paxytts/tts_gateway.py
sudo ./tools/make_token.sh            # writes /etc/paxytts/token and prints it
```

Paste that token into the Android app later.

## 2.2 Power control

The gateway shells out; you provide the commands.

**Wake-on-LAN** (enable WoL in the BIOS and in the OS — `ethtool -s eth0 wol g`):

```bash
WAKE_CMD=/usr/bin/wakeonlan AA:BB:CC:DD:EE:FF
```

**Suspend over SSH** — the box needs a `sudoers` rule so it does not prompt:

```
# /etc/sudoers.d/tts-suspend on the GPU box
tts ALL=(root) NOPASSWD: /bin/systemctl suspend
```

```bash
SLEEP_CMD=/usr/bin/ssh -o BatchMode=yes tts@192.168.1.50 sudo -n systemctl suspend
```

Other hardware, same interface: a smart plug on `WAKE_CMD`/`SLEEP_CMD`, `rtcwake`, IPMI
(`ipmitool chassis power on/off`), a hypervisor API. Anything that returns 0 on success.

**Host idle-suspend inhibition** (optional, but the reason long playback survives on a desktop):

```bash
INHIBIT_CMD=/usr/bin/ssh tts@192.168.1.50 "XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus gsettings set org.cinnamon.settings-daemon.plugins.power sleep-inactive-ac-type nothing"
ALLOW_INHIBIT_CMD=/usr/bin/ssh tts@192.168.1.50 "XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus gsettings set org.cinnamon.settings-daemon.plugins.power sleep-inactive-ac-type suspend"
```

On a headless server `systemd-inhibit` or `loginctl` equivalents work just as well.

## 2.3 Environment

| Variable | Default | Meaning |
|---|---|---|
| `GW_PORT` | `8790` | listen port |
| `TTS_HOST` | `192.168.1.50` | GPU box address |
| `GPU_PORT` / `CPU_PORT` | `8781` / `8782` | engine ports; CPU is optional |
| `IDLE_TTL` | `300` | seconds of silence before the box is shut down |
| `WAKE_TIMEOUT` | `150` | max seconds to wait for the box to boot |
| `TOKEN_FILE` / `TTS_TOKEN` | `/etc/paxytts/token` | shared secret; empty file = auth disabled |
| `WAKE_CMD` / `SLEEP_CMD` | empty | shell commands (see above) |
| `INHIBIT_CMD` / `ALLOW_INHIBIT_CMD` | empty | optional idle-suspend control |

## 2.4 Run

```bash
sudo cp deploy/paxytts-gateway.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now paxytts-gateway
journalctl -u paxytts-gateway -f
```

## 2.5 API

```bash
TOKEN=$(cat /etc/paxytts/token)

# state (never wakes the box)
curl -s http://192.168.1.10:8790/health

# speech — wakes the box if needed, waits, then streams PCM
curl -s -H "X-Api-Token: $TOKEN" \
  "http://192.168.1.10:8790/tts?text=Zdravo&fmt=pcm16" -o out.pcm

# keep the box awake for the next 20 minutes (the reader calls this while open)
curl -s -H "X-Api-Token: $TOKEN" "http://192.168.1.10:8790/hold?minutes=20"
curl -s -H "X-Api-Token: $TOKEN" "http://192.168.1.10:8790/hold?minutes=0"   # release

# a web page as text
curl -s -H "X-Api-Token: $TOKEN" \
  "http://192.168.1.10:8790/page?url=https://example.com/article" | python3 -m json.tool
```

Expected timings (warm): 0.5–1.5 s per sentence. Cold boot from suspend: ~20–35 s for the first sentence,
then fast again — the client should show "buffering" on the first request.

## 2.6 Security

- Bind to the LAN, never expose plain HTTP to the internet. From outside use a VPN (WireGuard) or an HTTPS
  reverse proxy (Caddy/nginx) in front of the gateway.
- Token in the URL (`?token=`), a header (`X-Api-Token`) or `Authorization: Bearer`. `hmac.compare_digest` is used
  for the comparison.
- `/health` is intentionally open (useful for monitoring) but reveals nothing sensitive.
- Rotate with `tools/make_token.sh` and update the app; old token stops working immediately.
