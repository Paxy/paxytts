# Natural Serbian TTS through Android's native engine

A natural Serbian voice that works as the **system TTS engine** on Android — in every app, with no cloud.

*Srpski: prirodan srpski glas koji radi kao sistemski TTS na Androidu — u svakoj aplikaciji, bez clouda.*

A GPU box runs [Chatterbox](https://github.com/resemble-ai/chatterbox) with a Serbian voice model and a **cloned
voice** (English works too, with the stock multilingual head). A small always-on gateway wakes that box on demand.
An Android app registers itself as a **native system TTS engine**, so *any* app can read text with it —
Chrome, a reader, "Select to Speak", accessibility tools, whatever you use.

> Pick it once in *Settings → System → Languages & input → Text-to-speech → preferred engine*, and from then on
> Chrome, any reader app, or "Select to Speak" reads Serbian with this voice.

Everything runs on your own hardware. No cloud TTS, no per-character billing, no audio leaving your network.

**Demo (short video):** <https://www.youtube.com/shorts/EuFf_f096jg>

**Jump to:** [Features](#features) · [Demo](#demo) · [Documentation](#documentation) · [Download](#download) ·
[Quick start](#quick-start) · [Security](#security-notes) · [License](#license)

```
┌──────────────┐   HTTP + token    ┌─────────────────┐   HTTP    ┌──────────────────────────┐
│ Android app  │ ────────────────► │     gateway     │ ────────► │   GPU box (may sleep)    │
│ system engine│                   │ always-on host  │           │  Chatterbox  (GPU, 8781) │
│ + reader UI  │ ◄──────────────── │ wake / idle /   │ ◄──────── │  StyleTTS2   (CPU, 8782) │
└──────────────┘    PCM 24 kHz     │ token / page     │   PCM     └──────────────────────────┘
                                   └─────────────────┘
                                     │ wake-on-LAN
                                     │ suspend over SSH
                                     ▼
```

## Demo

[![PaxyTTS demo — Serbian TTS engine in Android](https://i.ytimg.com/vi/EuFf_f096jg/hq2.jpg)](https://www.youtube.com/shorts/EuFf_f096jg)

*PaxyTTS demo integracije srpskog TTS engina u Android* — the engine plugged into Android's
Text-to-speech settings, so any app can use it.

## Why this design

| Problem | What people usually do | What this repo does |
|---|---|---|
| Good voices need a GPU | keep the GPU machine on 24/7 | gateway **wakes it on the first request** (~20–35 s) and **suspends it after N idle minutes** |
| The box's own idle-suspend kills a 20-minute article | fight the desktop power settings | gateway **blocks the host's auto-suspend while you read** (`/hold`), restores it when done |
| Serbian needs a community model | — | swaps the Chatterbox T3 head for a Serbian fine-tune, keeps the rest of the pipeline |
| The model was trained on clean Latin text | numbers come out garbled | Cyrillic→Latin transliteration, digits → words, `13:45`, `45%`, `3:2`, `1.250,00`, `°C`, quotes, dashes… normalised **before** synthesis |
| Android "read aloud" is region-locked | give up | the app is a **TTS engine** + its own page reader with sentence list, skip and slider |
| Anyone on the LAN can burn your GPU | — | shared **API token** on every endpoint |

## Features

**Server** (`server/tts_server.py`, FastAPI)
- automatic language detection (`sr` / `en`) per request, `&lang=` can force it
- Serbian: Chatterbox + `nikolaknezevic/chatterbox-serbian-t3` head, cloned reference voice
- English: stock Chatterbox multilingual head — no second service, no second model file
- text normalisation for Serbian (transliteration, numbers, times, percentages, scores, currency, symbols)
- silence trimming (removes the 300 ms tail that made sentence gaps feel long)
- streaming PCM16 (`fmt=pcm16`, 24 kHz mono) or WAV, `X-Lang` / `X-Duration` headers

**Gateway** (`gateway/tts_gateway.py`, stdlib only)
- wake-on-demand, idle shutdown, GPU→CPU engine fallback, `/hold`, `/page` (URL → clean text), token auth

**Android** (`android/`)
- `TextToSpeechService` engine → appears in *Settings → Text-to-speech* for every app
- reader screen: sentence list with the current sentence highlighted, ⏮ / ⏸ / ⏭ / ■, seek bar, tap-to-jump
- prefetch of the next sentence, audio cached **by sentence index** (skip never plays the wrong sentence)
- keeps the phone screen on and holds a partial wake lock while reading
- single APK, no Play Store, no analytics

## Documentation

| Guide | Read it when you want to… |
|---|---|
| [docs/01-server.md](docs/01-server.md) | set up the GPU box: python/torch, Chatterbox, model checkpoints, **your own reference voice**, systemd, API, tuning knobs |
| [docs/02-gateway.md](docs/02-gateway.md) | run the always-on gateway: token, Wake-on-LAN, suspend over SSH, idle/inhibit rules, `/hold`, `/page` |
| [docs/03-android.md](docs/03-android.md) | build the APK, make the engine show up in Android's TTS list, use the reader screen, battery notes |
| [docs/04-troubleshooting.md](docs/04-troubleshooting.md) | fix a symptom: garbled numbers, 502, engine missing, double audio after skip, 15-minute cut-off… |
| [docs/05-serbian.md](docs/05-serbian.md) | **make Serbian sound right**: which models were rejected and why, the Serbian T3 head, transliteration and number rules, tuning sweep, ASR-verified QA |
| [tools/asr_check.py](tools/asr_check.py) + [tests/sr.txt](tests/sr.txt) | measure quality instead of guessing: text → speech → ASR, per-sentence CER |

Suggested order for a first install: **01 → 02 → 03**, then **05** to tune the voice, **04** when something breaks.

## Repository layout

```
server/    tts_server.py, requirements.txt   # GPU engine (Chatterbox / StyleTTS2)
gateway/   tts_gateway.py                    # wake / idle / token / page front-end (stdlib only)
android/   full Gradle project               # system TTS engine + reader UI
deploy/    3 systemd units                   # copy & edit
tools/     make_token.sh, wake_sleep_example.sh, asr_check.py
docs/      01-server.md 02-gateway.md 03-android.md 04-troubleshooting.md 05-serbian.md
tests/     sr.txt en.txt                     # fixed sentence sets for the ASR round-trip check
```

## Download

Prebuilt APK (generic build — placeholder server URL and `CHANGE_ME` token, no personal data):
**<https://github.com/Paxy/paxytts/releases>**. Source for it is in `android/`.

### Updates

Settings has a **Check for updates** button: the app asks GitHub for the newest release of this
repository (also once on start) and, when there is one, turns the button into *Update to vX.Y.Z*.
The download then opens the APK in the browser, so the install is Android's normal "unknown source"
flow — the server URL, token and voice setting are kept.

The app deliberately does **not** request `REQUEST_INSTALL_PACKAGES` and never installs anything by
itself: an app that downloads and installs APKs is the pattern Play Protect flags as potentially
harmful.

Release APKs are signed with the project key (`CN=PaxyTTS`), read from `PAXYTTS_KEYSTORE*`
environment variables at build time, so every release can be installed over the previous one:

```bash
export PAXYTTS_KEYSTORE=/path/to/paxytts-release.jks PAXYTTS_KEYSTORE_PASSWORD=… \
       PAXYTTS_KEY_ALIAS=paxytts PAXYTTS_KEY_PASSWORD=…
cd android && gradle testDebugUnitTest assembleRelease
# -> app/build/outputs/apk/release/paxytts-<version>.apk
```

The tag-triggered workflow is disabled on purpose: GitHub's hosted runners sign with a throwaway
debug key that changes on every run, so no release built there can install over the previous one.
The 1.33 release came from that workflow, so installing 1.34 or newer over it requires one
uninstall first; after that, updates are in-place.

## Quick start

1. **GPU box** — python/torch, Chatterbox, a reference voice, and (for Serbian) the T3 head →
   [docs/01-server.md](docs/01-server.md).
   Verify: `curl "localhost:8781/tts?text=Zdravo&fmt=wav" -o t.wav`
2. **Always-on host** — gateway with a token plus wake/sleep commands → [docs/02-gateway.md](docs/02-gateway.md).
   Verify: `curl -H "X-Api-Token: $TOKEN" "http://GW:8790/tts?text=Zdravo&fmt=pcm16" | wc -c`
3. **Phone** — install the [release APK](https://github.com/Paxy/paxytts/releases) (or build from `android/`), set
   server URL + token → [docs/03-android.md](docs/03-android.md).
   Then *Settings → System → Languages → Text-to-speech → engine: your app*.
4. **Voice quality** — Serbian-specific model head, reference clip, normalisation, tuning and objective QA →
   [docs/05-serbian.md](docs/05-serbian.md).

Verify quality objectively, not by ear:

```bash
python tools/asr_check.py --url http://192.168.1.10:8790 --token "$TOKEN" --lang sr -f tests/sr.txt
```

Use **your own** IPs, MACs, hostnames, voices and tokens. Nothing in this repo is tied to a particular network:
every address in `deploy/` is a placeholder (`192.168.1.50`, `192.168.1.10`, `AA:BB:CC:DD:EE:FF`).

## Security notes

- Run the gateway on your LAN only. If you need it from outside, put it behind a VPN or a TLS reverse proxy.
- The token is a shared secret, not user auth: rotate it (`tools/make_token.sh`) and update the app.
- The Android APK ships with `DEFAULT_TOKEN = "CHANGE_ME"` — set the real token in the app's settings.
  Anyone holding the APK can read the default token baked into it, so consider per-device tokens for shared builds.

## What is *not* included

- No voices, no model weights, no audio samples. Bring your own reference clip (5–15 s, one speaker, no music).
- No cloud APIs, no telemetry.
- The wake/sleep commands in `deploy/` are examples (Wake-on-LAN + `systemctl suspend`); adapt them to your hardware
  (smart plug, IPMI, `rtcwake`, Proxmox API, …).

## License

Code: MIT (see `LICENSE`). Model weights keep their own licenses — Chatterbox is MIT; the Serbian T3 fine-tune and
any reference voice you record are your responsibility to check before publishing derived audio.
