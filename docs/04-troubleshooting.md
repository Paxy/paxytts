# 4. Troubleshooting — the encounters that cost time

Everything here happened while building this stack; each item is a symptom → cause → fix.

## Server

**`pip install chatterbox-tts` tries to replace torch / downloads 1.5 GB of CUDA wheels**
Its metadata pins `torch==2.6.0`. Use `pip install --no-deps chatterbox-tts` and add the small dependencies
(`librosa`, `s3tokenizer`, `conformer`, `safetensors`, `pykakasi`, `pyloudnorm`, `omegaconf`, `diffusers`, `numpy<2`).
Then verify `python -c "import torch; print(torch.__version__)"` still shows *your* build.

**`ModuleNotFoundError: soundfile / librosa / tomli`**
Pulled in by the model code, not by your script. Install them one by one; do not reinstall the whole package.

**First request after a restart hangs for ~20 s**
That is `ChatterboxMultilingualTTS.from_local(...)` loading weights into VRAM. `/health` reports `ready: false`
until then, and the gateway waits. Show a "buffering" state on the client; do not lower timeouts below 30 s.

**Serbian output sounds like Polish/English nonsense**
The T3 head was not replaced. `model.t3` must be the Serbian fine-tune, and the language id passed to `generate()`
is the one that head was trained with (for `nikolaknezevic/chatterbox-serbian-t3` the community model reuses the
`pl` slot). Check `/health` → `langs: ["sr","en"]`.

**Digits are swallowed or read as gibberish** — see `docs/01-server.md` §1.7. The model is trained on prose; convert
numbers, times, percentages and symbols into words before synthesis. Do it **server-side**: if you normalise in the
gateway you will also "Serbianise" English text.

**`:` or quotes leave a hole in the audio**
Same cause. Replace `:`/`;` with a full stop, drop quotes and brackets, map `—`/`…` to a pause.

**"The pause after full stops is too long"**
Two contributors: ~300 ms of trailing silence per clip, and the client waiting for synthesis of the next sentence.
Fix both: `trim_silence()` on the server, prefetch on the client.

**Cyrillic text produces garbage**
Chatterbox was trained on Latin script. Transliterate Serbian Cyrillic → Latin before synthesis (the mapping table is
in `tts_server.py`). Latin-only text passes through unchanged.

**OOM / `CUDA out of memory` while another model is loaded**
Chatterbox needs ~6 GB at 24 kHz. If something else (an LLM server, ComfyUI) holds VRAM, either free it or run the
CPU fallback engine and let the gateway switch.

## Gateway

**`502` / `host unreachable` from the phone**
The GPU box is asleep and `WAKE_CMD` is missing or failing. Check `journalctl -u paxytts-gateway` — it logs
`host asleep -> waking` and then either `host up` or `host did not come up in time`.

**The box suspends in the middle of a long article**
Its own idle-suspend (desktop 15-minute timer, `logind`) is still armed — the gateway's `/hold` only stops the
gateway's own shutdown. Set `INHIBIT_CMD` / `ALLOW_INHIBIT_CMD` (see `docs/02-gateway.md` §2.2).

**Long playback stops after exactly 15 minutes**
Same cause. Verify with `gsettings get org.cinnamon.settings-daemon.plugins.power sleep-inactive-ac-type` →
should read `nothing` while reading, `suspend` afterwards.

**Everything returns 401 after an update**
Token file changed (or the app still holds the old token). `cat /etc/paxytts/token`, paste it into the app.

**`/page` returns menu junk or 20000 characters of nothing**
Extraction is a `HTMLParser` heuristic: it keeps `p, h1..h4, li, blockquote, article, section` and drops
`script/style/nav/header/footer/aside/form`. Sites with unusual markup fall back to stripping all tags. If a site is
consistently bad, prefetch it yourself and POST the text to `/tts` instead.

## Android

**The engine is not in the TTS list**
See `docs/03-android.md` §3.2 — `CATEGORY_DEFAULT` in the intent filter, `directBootAware="true"`, then reboot.

**"Server error 502" the first time / long silence**
Normal on a cold box (20–35 s). The status line in the app shows the current phase; the second sentence is fast.

**After skipping, the skipped sentence keeps playing / two sentences overlap**
Two bugs to avoid: audio cached in a FIFO queue instead of per-sentence map (wrong audio wins), and UI callbacks
from a stale worker. Use a generation counter checked in every loop *and* in every callback.

**The sentence list jumps around while I tap**
Auto-scroll on every sentence. Scroll only when the target row is off screen (`getFirstVisiblePosition` /
`getLastVisiblePosition`).

**Hallucinated words at the end of a sentence**
The model is autoregressive: hand it a clause that does not end (a truncated sentence, or a chunk cut at 220 chars)
and it can invent a tail — measured here: `…gde smo se` produced an extra "u Desmose" at the end, while the same text
with a closing full stop came out clean. Two rules follow: **never send an unfinished sentence** (chunk at commas and
close the chunk with `.`), and have the server append a full stop when the text has no terminal punctuation.

**Rapid seeking (dragging the slider) chokes the server and the client**
Every seek used to start a fresh `/tts` request while the previous ones were still generating, and the GPU serialises
them — so the queue grew and the UI froze. Three fixes, all needed:
*serve-side*: LRU cache of rendered sentences (re-listening a heard passage never touches the GPU — measured 2.0 s →
0.004 s) plus a bounded queue: if more than `TTS_MAX_QUEUE` requests are already waiting, answer **503 immediately**
instead of piling up (`TTS_LOCK_WAIT` caps the wait).
*client-side*: keep the audio cache across seeks (LRU by sentence index, ~80 sentences), debounce slider/next/prev by
~180 ms so one drag sends one request, and on supersede call `HttpURLConnection.disconnect()` on the in-flight request.
*retry*: treat `503`/`429` as "busy, not broken" and retry with backoff (250/600/1200/2000 ms), aborting as soon as the
request is superseded.

**Audio stops when the screen turns off**
Take `PARTIAL_WAKE_LOCK` while playing (`WAKE_LOCK` permission) and add
`FLAG_KEEP_SCREEN_ON` while the reader is open. If the OS still kills it, exclude the app from battery optimisation.

**`Read aloud` missing in Chrome**
Rolled out regionally. Use *Select to Speak* (Settings → Accessibility) — it goes through the same system engine.

**`adb` wireless debugging port changes after every reboot**
Normal. Re-pair (Wireless debugging → Pair device with pairing code) or use `adb mdns services`.

## Reproducing without a GPU

The server runs on CPU (`TTS_DEVICE=cpu`), roughly 4× slower than real time for Chatterbox — fine for testing the
gateway and the app, painful for reading. Design the client so an engine swap is invisible: it only ever sees
`/tts` on one port.
