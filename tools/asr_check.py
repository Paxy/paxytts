#!/usr/bin/env python3
"""Round-trip check: text -> TTS server -> speech -> ASR -> text.

Not part of the product: this is the judge you use while tuning a voice/model.
It reports per-sentence audio duration, synthesis time and the ASR transcript,
then a summary with a character error rate so runs are comparable.

Requirements:  pip install faster-whisper
Usage:
    python tools/asr_check.py --url http://192.168.1.10:8790 --token "$TOKEN" \
        --lang sr --sentences tests/sr.txt

    # against the server directly (no gateway):
    python tools/asr_check.py --url http://192.168.1.50:8781 --lang sr --sentences tests/sr.txt

    # English set:
    python tools/asr_check.py --url http://192.168.1.10:8790 --token "$TOKEN" --lang en -f tests/en.txt
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
import urllib.parse
import urllib.request

import numpy as np


def synth(base: str, token: str, text: str, lang: str, fmt: str = "wav") -> tuple[bytes, float, dict]:
    q = {"text": text, "fmt": fmt, "lang": lang}
    if token:
        q["token"] = token
    url = base.rstrip("/") + "/tts?" + urllib.parse.urlencode(q)
    t0 = time.time()
    with urllib.request.urlopen(url, timeout=300) as r:
        body = r.read()
        hdr = dict(r.headers)
    return body, time.time() - t0, hdr


def pcm_from_wav(data: bytes) -> np.ndarray:
    """16-bit mono WAV (or raw PCM16LE) -> float32 in [-1, 1]."""
    if data[:4] == b"RIFF":
        import wave

        with wave.open(io.BytesIO(data)) as w:
            assert w.getnchannels() == 1 and w.getsampwidth() == 2, "expected mono 16-bit wav"
            raw = w.readframes(w.getnframes())
    else:
        raw = data
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0



# --- canonical text for comparison: one script, numbers as words -------------------------
_CYR2LAT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ђ": "đ", "е": "e", "ж": "ž", "з": "z",
    "и": "i", "ј": "j", "к": "k", "л": "l", "љ": "lj", "м": "m", "н": "n", "њ": "nj", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "ћ": "ć", "у": "u", "ф": "f", "х": "h", "ц": "c",
    "ч": "č", "џ": "dž", "ш": "š",
    "А": "A", "Б": "B", "В": "V", "Г": "G", "Д": "D", "Ђ": "Đ", "Е": "E", "Ж": "Ž", "З": "Z",
    "И": "I", "Ј": "J", "К": "K", "Л": "L", "Љ": "Lj", "М": "M", "Н": "N", "Њ": "Nj", "О": "O",
    "П": "P", "Р": "R", "С": "S", "Т": "T", "Ћ": "Ć", "У": "U", "Ф": "F", "Х": "H", "Ц": "C",
    "Ч": "Č", "Џ": "Dž", "Ш": "Š",
})

_JED = ["nula", "jedan", "dva", "tri", "četiri", "pet", "šest", "sedam", "osam", "devet",
        "deset", "jedanaest", "dvanaest", "trinaest", "četrnaest", "petnaest", "šesnaest",
        "sedamnaest", "osamnaest", "devetnaest"]
_DES = ["", "", "dvadeset", "trideset", "četrdeset", "pedeset", "šezdeset", "sedamdeset",
        "osamdeset", "devedeset"]
_HUND = {1: "sto", 2: "dvesta", 3: "trista", 4: "četiristo", 5: "petsto", 6: "šeststo",
         7: "sedamsto", 8: "osamsto", 9: "devetsto"}


def _do999(n: int) -> str:
    if n < 20:
        return _JED[n]
    if n < 100:
        d, j = divmod(n, 10)
        return _DES[d] + ("" if j == 0 else " " + _JED[j])
    s, r = divmod(n, 100)
    return _HUND[s] + ("" if r == 0 else " " + _do999(r))


def num2sr(n: int) -> str:
    if n < 1000:
        return _do999(n)
    if n < 1_000_000:
        t, r = divmod(n, 1000)
        head = ("hiljadu" if t == 1 else "dve hiljade" if t == 2 else
                _do999(t) + (" hiljade" if t in (3, 4) else " hiljada"))
        return head + ("" if r == 0 else " " + _do999(r))
    return " ".join(num2sr(int(c)) for c in str(n))


def canon(text: str, lang: str) -> str:
    """Cyrillic -> Latin, same number/score/time rules the server applies, lowercase, strip punctuation.

    This matters: an ASR transcript of "3:2" is "tri prema dva", so the *reference* has to be expanded the
    same way or the metric punishes correct output.
    """
    s = text.translate(_CYR2LAT).lower()
    if lang.startswith("sr"):
        s = re.sub(r"(?<=\d)[.,](?=\d{3}(?!\d))", "", s)          # 1.250 / 1,250 -> 1250
        s = re.sub(r",0{2}(?!\d)", "", s)                            # 1.250,00 -> 1.250
        s = re.sub(r"(?<=\d),(\d{1,2})(?!\d)",
                   lambda m: " zarez " + " ".join(_JED[int(d)] for d in m.group(1)), s)
        s = re.sub(r"(\d{1,2}):(\d{2})",
                   lambda m: num2sr(int(m.group(1))) + " i " + num2sr(int(m.group(2))), s)  # 13:45
        s = re.sub(r"(\d+)\s*:\s*(\d+)",
                   lambda m: num2sr(int(m.group(1))) + " prema " + num2sr(int(m.group(2))), s)  # 3:2
        s = re.sub(r"(\d+)\s*%", lambda m: num2sr(int(m.group(1))) + " posto", s)
        s = re.sub(r"\d+", lambda m: num2sr(int(m.group(0))), s)
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def norm(s: str) -> str:
    s = s.lower()
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def cer(ref: str, hyp: str, lang: str = "sr") -> float:
    """Character error rate (Levenshtein / len(ref)) after canonicalisation."""
    a, b = canon(ref, lang), canon(hyp, lang)
    if not a:
        return 0.0 if not b else 1.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1] / len(a)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True, help="gateway or server base URL")
    ap.add_argument("--token", default="", help="API token (gateway only)")
    ap.add_argument("--lang", default="auto", help="sr | en | auto")
    ap.add_argument("--sentences", "-f", required=True, help="file with one sentence per line")
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--device", default="cuda", help="cuda | cpu")
    ap.add_argument("--asr-lang", default=None, help="ASR language (default: --lang, 'sr' if auto)")
    ap.add_argument("--json-out", default="")
    args = ap.parse_args()

    from faster_whisper import WhisperModel

    asr_lang = args.asr_lang or ("sr" if args.lang == "auto" else args.lang)
    model = WhisperModel(args.model, device=args.device, compute_type="float16"
                         if args.device == "cuda" else "int8")

    lines = [ln.strip() for ln in open(args.sentences, encoding="utf-8") if ln.strip()]
    rows, errs = [], []
    for i, sent in enumerate(lines, 1):
        try:
            audio, synth_s, hdr = synth(args.url, args.token, sent, args.lang)
        except Exception as exc:  # noqa: BLE001
            print(f"[{i:2d}] SYNTH FAILED: {exc}")
            rows.append({"text": sent, "error": str(exc)})
            errs.append(1.0)
            continue
        pcm = pcm_from_wav(audio)
        dur = len(pcm) / 24000
        segs, _ = model.transcribe(pcm, language=asr_lang, beam_size=5)
        hyp = " ".join(s.text.strip() for s in segs)
        e = cer(sent, hyp, asr_lang)
        errs.append(e)
        rows.append({"text": sent, "asr": hyp, "cer": round(e, 3),
                     "audio_s": round(dur, 2), "synth_s": round(synth_s, 2),
                     "lang": hdr.get("X-Lang") or hdr.get("x-lang") or args.lang})
        print(f"[{i:2d}] {dur:5.2f}s audio / {synth_s:5.2f}s synth  CER {e*100:5.1f}%  "
              f"lang={rows[-1]['lang']}")
        print(f"     IN : {sent}")
        print(f"     ASR: {hyp}")

    ok = sum(1 for e in errs if e <= 0.15)
    print(f"\n{ok}/{len(lines)} sentences with CER <= 15%   mean CER {100*sum(errs)/len(errs):.1f}%")
    if args.json_out:
        json.dump({"url": args.url, "lang": args.lang, "model": args.model,
                   "ok": ok, "total": len(lines),
                   "mean_cer": sum(errs) / len(errs), "rows": rows},
                  open(args.json_out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"report: {args.json_out}")
    sys.exit(0 if ok >= max(1, int(0.8 * len(lines))) else 1)


if __name__ == "__main__":
    main()
