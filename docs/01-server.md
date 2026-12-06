# 1. GPU box — the TTS server

Target: a Linux machine with an NVIDIA GPU (8 GB VRAM is enough for Chatterbox at 24 kHz; 6 GB works for short
sentences). Tested with an RTX 3090, Python 3.12, CUDA 12.4 wheels.

Everything below is written for a generic user `tts` and the directory `/opt/paxytts` — change it if you like,
just keep the systemd unit in sync.

```
/opt/paxytts/
├── tts_server.py          # from server/
├── venv/                  # python -m venv
├── ckpt/                  # Chatterbox checkpoints (ve.pt, s3gen.pt, conds.pt, t3_mtl23ls_v2.safetensors)
├── ref/voice.wav          # your reference voice (for cloning)
└── styletts2/             # OPTIONAL CPU fallback engine
```

## 1.1 Python environment

```bash
sudo useradd -r -m -d /opt/paxytts tts 2>/dev/null || true
sudo -u tts python3 -m venv /opt/paxytts/venv
sudo -u tts /opt/paxytts/venv/bin/pip install --upgrade pip wheel
```

Install torch **first**, matching your driver (CUDA 12.4 example):

```bash
sudo -u tts /opt/paxytts/venv/bin/pip install \
  torch==2.5.1 torchaudio==2.5.1 --index-url https://download.pytorch.org/whl/cu124
```

> Chatterbox's PyPI metadata pins `torch==2.6.0`, and installing it normally would replace your torch and pull
> ~1.5 GB of CUDA wheels. Install it **without dependencies** and add the small ones yourself:

```bash
sudo -u tts /opt/paxytts/venv/bin/pip install --no-deps chatterbox-tts
sudo -u tts /opt/paxytts/venv/bin/pip install -r requirements.txt
```

Verify: `python -c "import torch, chatterbox; print(torch.__version__, torch.cuda.is_available())"`
→ `2.5.1+cu124 True`

## 1.2 Models

Chatterbox downloads its base checkpoints from `ResembleAI/chatterbox` on first use. To pin them explicitly, place
a snapshot in `/opt/paxytts/ckpt` (symlinks are fine):

```
ve.pt
s3gen.pt
conds.pt
grapheme_mtl_merged_expanded_v1.json
t3_mtl23ls_v2.safetensors      # the multilingual T3 head (same file as t3_mtl23ls_v3)
```

**Serbian**: replace the T3 head with a Serbian fine-tune. The server fetches it from the Hub by default:

```
SR_T3_REPO=nikolaknezevic/chatterbox-serbian-t3
SR_T3_FILE=t3_sr.safetensors
```

If that repo is gated, log in once (`huggingface-cli login`) or point `SR_T3_REPO` at your own copy.
Any other Serbian/multilingual T3 fine-tune with the same architecture works — that is the whole "make it speak
another language" step: **the T3 head carries the language, ve/s3gen stay as they are.**

## 1.3 Your own voice (reference clip)

Voice cloning needs one short clip of the target speaker:

- 5–15 s, one speaker, no music, no echo, quiet room, 16 kHz+
- the **same language** as the text you will synthesise
- obvious but crucial: a clean clip with a little silence at the start/end clones far better than a noisy one

```bash
sudo -u tts mkdir -p /opt/paxytts/ref
# copy your clip and convert to mono 24 kHz wav
ffmpeg -i my_recording.m4a -ac 1 -ar 24000 /opt/paxytts/ref/voice.wav
```

Write down **exactly** what the clip says — some pipelines want the transcript; it also helps you sanity-check
quality later. Then start the server and listen:

```bash
curl "http://localhost:8781/tts?text=Dobar dan, ovo je proba glasa.&fmt=wav" -o probe.wav
```

Not satisfied? Adjust `TTS_EXAG` (expressiveness, 0.3 is a calm read, 0.7 is animated) and `TTS_CFG`
(0.5 default; lower = more variation, higher = closer to the reference).

## 1.4 Run it

```bash
sudo cp deploy/paxytts-server.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now paxytts-server
curl -s localhost:8781/health | python3 -m json.tool
```

```json
{"ok": true, "engine": "chatterbox", "langs": ["sr", "en"], "device": "cuda", "load_s": 18.6, ...}
```

`load_s` is the cold start (weights into VRAM). After a reboot expect 15–25 s before `/tts` answers.

## 1.5 API

| Call | Result |
|---|---|
| `GET /health` | engine, languages, device, load time, error |
| `GET /tts?text=…&fmt=wav` | WAV 24 kHz mono |
| `GET /tts?text=…&fmt=pcm16` | raw PCM16LE 24 kHz mono (what the Android engine wants) |
| `GET /tts?text=…&lang=en` | force a language (`auto` default) |
| `POST /tts {"text": "…", "fmt": "pcm16"}` | same, for long text |

Response headers: `X-Lang` (detected language), `X-Duration` (seconds), `X-Synth` (time it took).

## 1.6 Optional CPU fallback

If the GPU is busy (another model holding VRAM), it is nice to still have a voice. Any second engine on a second
port works; `deploy/paxytts-fallback.service` shows a StyleTTS2 instance of the same script. The gateway prefers the
GPU port and silently falls back. If you do not need it, delete the unit — the gateway simply reports one engine.

## 1.7 Why the text gets rewritten before synthesis

Chatterbox was trained on clean prose. Digits, `:`, quotes, `€`, `°C` and Cyrillic produce artefacts (swallowed
sounds, random words, silence). `tts_server.py` therefore normalises Serbian text first:

| Input | Spoken as |
|---|---|
| `Данас је 22 степена` | `Danas je dvadeset dva stepena` (Cyrillic → Latin) |
| `13:45` | `trinaest i četrdeset pet` |
| `3:2` | `tri prema dva` |
| `45%` | `četrdeset pet posto` |
| `1.250,00` | `hiljadu dvesta pedeset` |
| `22°C` | `dvadeset dva stepeni Celzijusa` |
| `PDV-om` / `&` / `„…”` | `PDV om` / `i` / quotes dropped, `: ;` → pause |

English is left alone apart from stripping symbols it does not like.

## 1.8 Output trimming

The model likes to append a long tail of near-silence (~300 ms). Since the client plays sentence by sentence, that
tail is perceived as "the pause after full stops is too long". `trim_silence()` keeps 50 ms of head and 80 ms of
tail — cheap, and the single biggest perceived-latency win in this project.
