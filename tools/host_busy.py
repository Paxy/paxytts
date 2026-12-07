#!/usr/bin/env python3
"""host_busy.py — is the TTS host busy with something OTHER than TTS?

Run this ON the GPU box; the gateway runs it over ssh right before suspending the machine.
If a render, training run, download, video playback, a guest SSH session or a human at the
keyboard is detected, the suspension is postponed (and the box keeps its own idle timer
blocked meanwhile).

Output: one JSON line  {"busy": true|false, "reasons": [...], "metrics": {...}}
        (with --text: a human-readable one-liner)

Izlaz: jedan JSON red  {"busy": true|false, "reasons": [...], "metrics": {...}}
        (sa --text: čitljiv izveštaj za čoveka)

Pragovi (env, sve opciono):
  BUSY_GPU_UTIL=30       GPU zauzet ako je utilizacija >= 30 %
  BUSY_GPU_MEM_MB=300    strani GPU proces (nije tts_server.py) sa >= 300 MB VRAM
  BUSY_CPU_PCT=60        bilo koji proces (sem TTS-a) troši >= 60 % jednog jezgra
  BUSY_LOAD=3.0          load average (1 min) >= 3.0
  BUSY_NET_KBS=5000      mreža >= 5 MB/s u bilo kom smeru
  BUSY_IDLE_S=600        a human counts as "at the keyboard" if idle < 10 min
  BUSY_SSH_ALLOW=          IP(s) whose SSH sessions are our own probes, not guests
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

TTS_MARK = os.environ.get("BUSY_TTS_MARK", "tts_server.py")   # our own engine, always "legit" GPU user
RUNTIME_DIR = os.environ.get("BUSY_RUNTIME_DIR", "/run/user/1000")
SESSION_BUS = f"unix:path={RUNTIME_DIR}/bus"

GPU_UTIL = float(os.environ.get("BUSY_GPU_UTIL", "30"))
GPU_MEM_MB = float(os.environ.get("BUSY_GPU_MEM_MB", "300"))
CPU_PCT = float(os.environ.get("BUSY_CPU_PCT", "60"))
LOAD_MAX = float(os.environ.get("BUSY_LOAD", "3.0"))
NET_KBS = float(os.environ.get("BUSY_NET_KBS", "5000"))
IDLE_S = float(os.environ.get("BUSY_IDLE_S", "600"))
SSH_ALLOW = {ip.strip() for ip in os.environ.get("BUSY_SSH_ALLOW", "").split(",") if ip.strip()}


def sh(cmd: str, timeout: float = 6.0) -> str:
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:  # noqa: BLE001
        return ""


def session_env() -> dict:
    env = dict(os.environ)
    env["XDG_RUNTIME_DIR"] = RUNTIME_DIR
    env["DBUS_SESSION_BUS_ADDRESS"] = SESSION_BUS
    return env


def tts_pids() -> set[int]:
    """PIDs of our own TTS engines — they may use the GPU without counting as busy."""
    out: set[int] = set()
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                cmd = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        if TTS_MARK in cmd:
            out.add(int(pid))
    return out


def gpu_state() -> tuple[float, list[tuple[int, str, int]]]:
    """(max util %, [(pid, ime, MB) strani GPU procesi])."""
    util = 0.0
    for _ in range(3):
        for line in sh("nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits").split():
            try:
                util = max(util, float(line))
            except ValueError:
                pass
        time.sleep(0.35)
    apps: list[tuple[int, str, int]] = []
    raw = sh("nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader,nounits")
    for line in raw.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        try:
            apps.append((int(parts[0]), os.path.basename(parts[1]), int(float(parts[2]))))
        except ValueError:
            continue
    return util, apps


def _cpu_snap() -> dict[int, tuple[str, int]]:
    snap: dict[int, tuple[str, int]] = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/stat") as fh:
                st = fh.read()
        except OSError:
            continue
        try:
            name = st[st.find("(") + 1: st.rfind(")")]
            rest = st[st.rfind(")") + 2:].split()
            snap[int(pid)] = (name, int(rest[11]) + int(rest[12]))   # utime + stime
        except (ValueError, IndexError):
            continue
    return snap


def _net_snap() -> int:
    total = 0
    try:
        with open("/proc/net/dev") as fh:
            for line in fh:
                if ":" not in line:
                    continue
                iface, rest = line.split(":", 1)
                if iface.strip() == "lo":
                    continue
                fields = rest.split()
                total += int(fields[0]) + int(fields[8])            # rx + tx bajtovi
    except OSError:
        pass
    return total


def cpu_and_net(dt: float = 1.5) -> tuple[list[tuple[float, str, int]], float]:
    """[(%CPU, ime, pid)] sortirano + kB/s kroz sve interfejse sem lo."""
    c1, n1 = _cpu_snap(), _net_snap()
    time.sleep(dt)
    c2, n2 = _cpu_snap(), _net_snap()
    hz = os.sysconf("SC_CLK_TCK")
    me = os.getpid()
    rows: list[tuple[float, str, int]] = []
    for pid, (name, ticks2) in c2.items():
        if pid == me:
            continue
        ticks1 = c1.get(pid, (name, ticks2))[1]
        pct = (ticks2 - ticks1) / (hz * dt) * 100.0
        if pct >= 5.0:
            rows.append((round(pct, 1), name, pid))
    rows.sort(reverse=True)
    return rows, (n2 - n1) / dt / 1024.0


def ssh_peers() -> list[str]:
    out = sh("ss -Htn state established '( sport = :22 )'")
    peers: list[str] = []
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 4:
            peer = f[3].rsplit(":", 1)[0]
            if peer and peer not in SSH_ALLOW:
                peers.append(peer)
    return peers


def audio_playing() -> bool:
    try:
        r = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True,
                           timeout=5, env=session_env())
    except Exception:  # noqa: BLE001
        return False
    return "State: RUNNING" in r.stdout


def idle_s() -> float | None:
    """Koliko sekundi korisnik nije dirao tastaturu/miš (Muffin idle monitor)."""
    try:
        r = subprocess.run(["busctl", "--user", "call", "org.cinnamon.Muffin.IdleMonitor",
                            "/org/cinnamon/Muffin/IdleMonitor/Core",
                            "org.cinnamon.Muffin.IdleMonitor", "GetIdletime"],
                           capture_output=True, text=True, timeout=5, env=session_env())
        return int(r.stdout.split()[-1]) / 1000.0
    except Exception:  # noqa: BLE001
        return None


def screen_locked() -> bool:
    try:
        r = subprocess.run(["busctl", "--user", "call", "org.cinnamon.ScreenSaver",
                            "/org/cinnamon/ScreenSaver", "org.cinnamon.ScreenSaver", "GetActiveTime"],
                           capture_output=True, text=True, timeout=5, env=session_env())
        return int(r.stdout.split()[-1]) > 0
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    own_tts = tts_pids()
    util, apps = gpu_state()
    rows, net = cpu_and_net()
    peers = ssh_peers()
    audio = audio_playing()
    idle = idle_s()
    locked = screen_locked()
    load1 = float(open("/proc/loadavg").read().split()[0])

    reasons: list[str] = []
    if util >= GPU_UTIL:
        reasons.append(f"GPU {util:.0f}%")
    for pid, name, mb in apps:
        if pid not in own_tts and mb >= GPU_MEM_MB:
            reasons.append(f"GPU proces {name} ({mb} MB)")
    for pct, name, pid in rows[:3]:
        if pid in own_tts:
            continue
        if pct >= CPU_PCT:
            reasons.append(f"CPU {pct:.0f}% ({name} pid {pid})")
    if load1 >= LOAD_MAX:
        reasons.append(f"load {load1:.1f}")
    if net >= NET_KBS:
        reasons.append(f"mreža {net / 1024:.1f} MB/s")
    if peers:
        reasons.append("SSH gost: " + ", ".join(sorted(set(peers))))
    if audio:
        reasons.append("zvuk se pušta")
    if idle is not None and not locked and idle < IDLE_S:
        reasons.append(f"korisnik za računarom (mirovanje {idle / 60:.0f} min)")

    out = {
        "busy": bool(reasons),
        "reasons": reasons,
        "metrics": {
            "gpu_util": util,
            "gpu_apps": [{"pid": p, "name": n, "mb": m, "tts": p in own_tts} for p, n, m in apps],
            "cpu_top": [{"pct": p, "name": n, "pid": pid} for p, n, pid in rows[:5]],
            "load1": load1,
            "net_kbs": round(net, 1),
            "ssh_peers": sorted(set(peers)),
            "audio_playing": audio,
            "idle_s": None if idle is None else round(idle, 1),
            "screen_locked": locked,
        },
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }

    if "--text" in sys.argv:
        print(("ZAUZET: " + "; ".join(reasons)) if reasons else "slobodan — nema aktivnosti")
    else:
        print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
