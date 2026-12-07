# 5. Making Serbian actually work

This is the long version of "how do I get a natural Serbian voice out of this stack" — the model choice, the exact
normalisation rules, how to record a usable reference clip, how to tune it, and how to *prove* the result is correct
instead of guessing by ear.

The examples are Serbian (Latin and Cyrillic), but the method generalises to any language that has a community T3
head but no first-class support in the base model.

---

## 5.1 What "works" means — define the criteria first

A Serbian voice is usable when all four hold:

1. **Intelligibility** — an ASR model transcribes it back to (almost) the input sentence. This is measurable; ears lie.
2. **Natural intonation** — no flat monotone, no rising-falling robot pattern at every clause.
3. **Numbers and symbols are spoken, not skipped** — `22`, `13:45`, `45%`, `1.250,00`, `3:2` must all come out as words.
4. **No swallowed sounds** — the first consonant of a sentence must be audible.

Item 1 and 3 are objective and can be scripted (see §5.7). Items 2 and 4 are judgement calls, but a failed ASR usually
means a failed listener too.

---

## 5.2 Model choice — what we tried, and why we stopped there

| Engine | Serbian result | Verdict |
|---|---|---|
| **Chatterbox + Serbian T3 head** | natural prosody, 8/10 test sentences transcribed 1:1 | **chosen** |
| Piper (`sr_RS-serbski_institut-medium`) | very fast (0.5 s for 12 s of audio), intelligible, but flat; time `13:45` read as "2.45" | fallback only |
| edge-tts `sr-RS-SophieNeural` | Croatian accent, wrong numerals | rejected |
| edge-tts `sr-RS-NicholasNeural` | unintelligible | rejected |
| gTTS `lang=sr` | accurate (Google Translate voice) but clearly synthetic and cloud-only | fallback only |
| F5-TTS (`dedadev/f5-serbian`) | good intonation, but **eats the first consonant** of every sentence ("Prozor" → "Rozor") regardless of nfe steps, lead-in text or letter duplication | rejected |

The lesson: a multilingual model with a **language-specific head** beats a language-specific model with a mediocre
checkpoint. Chatterbox keeps the good vocoder/phoneme stack and only the T3 (text → speech tokens) head is swapped.

---

## 5.3 Step 1 — base server

Follow `docs/01-server.md` up to §1.3. You should already have:

```bash
curl -s localhost:8781/health | python3 -m json.tool
# {"ok": true, "engine": "chatterbox", "langs": ["sr", "en"], "device": "cuda", ...}
```

If `langs` does not contain `"sr"`, the Serbian head did not load — continue with 5.4.

---

## 5.4 Step 2 — the Serbian T3 head

```bash
# in /etc/systemd/system/paxytts-server.service (or the environment you start the server with)
Environment=SR_T3_REPO=nikolaknezevic/chatterbox-serbian-t3
Environment=SR_T3_FILE=t3_sr.safetensors
Environment=TTS_CKPT_DIR=/opt/paxytts/ckpt
```

What the code does (`tts_server.py`, `_load()`):

1. loads the base Chatterbox checkpoints from `ckpt/` (`ve.pt`, `s3gen.pt`, `conds.pt`, `t3_mtl23ls_v2.safetensors`)
2. loads **two** T3 heads — the Serbian fine-tune and the stock multilingual one — into `_st["t3"] = {"sr": …, "en": …}`
3. on each request, before `generate()`, swaps `model.t3` to the head for the detected language

Language id: the community Serbian fine-tune was trained in the **`pl` slot** of the multilingual T3, so the server
calls `generate(..., language_id="pl")` for Serbian and `"en"` for English. **Check the model card of the head you
use** — if yours was trained in another slot, change that line. A wrong language id is the #1 reason a fine-tune sounds
like gibberish.

Requirements for a different Serbian head: same architecture as `T3Config.multilingual()`, a `.safetensors` state dict
with matching keys. `strict=False` is used on purpose — small key differences are tolerated, wrong architecture is not.

Verify:

```bash
curl -s "localhost:8781/tts?text=Zdravo, ovo je proba srpskog glasa.&fmt=wav&lang=sr" -o sr.wav
```

---

## 5.5 Step 3 — the reference voice

Chatterbox clones from **one short clip**. Everything downstream depends on it, so spend ten minutes here.

**Recording rules**

- 6–15 seconds, **one** speaker, one sentence or two, natural pace
- quiet room, no music, no echo, no phone-call compression; 16 kHz or better
- speak the way you want the voice to read — a calm news-read tone clones into a calm news reader
- **same language as the text**: a Serbian clip with an English T3 head produces a foreign accent
- avoid clips that start with a plosive right at the first sample (add ~200 ms of silence at the head)

**Three to five candidates, not one.** Record/enumerate a few clips, synthesise the same test sentence with each, and
rank them with ASR (§5.7) — the winner is often not the one that sounded best in isolation.

**Prepare**

```bash
ffmpeg -i candidate.m4a -ac 1 -ar 24000 -af "highpass=f=80, loudnorm" /opt/paxytts/ref/voice.wav
```

**Keep the transcript** of the clip next to it (`ref/voice.txt`) — you will need it when comparing runs, and it makes
A/B tests reproducible.

**Point the server at it**

```bash
Environment=TTS_REF=/opt/paxytts/ref/voice.wav
```

---

## 5.6 Step 4 — text normalisation (the part that decides quality)

The Serbian head was trained on clean Latin-script prose: letters, spaces, `.,!?`. Anything else degrades it.
`prep_sr()` in `tts_server.py` rewrites the text **on the server** (never in the gateway — that would also mangle
English requests).

### Cyrillic → Latin

Serbian Cyrillic maps 1:1 (plus digraphs), so a table is enough:

```python
"а б в г д ђ е ж з и ј к л љ м н њ о п р с т ћ у ф х ц ч џ ш"
"a b v g d đ e ž z i j k l lj m n nj o p r s t ć u f h c č dž š"
```

Uppercase letters map to uppercase (`Љ` → `Lj`, `Џ` → `Dž`).

### Numbers → words

Cardinal numbers, with the traps Serbian has:

| Range | Rule | Example |
|---|---|---|
| 0–19 | table | `11` → `jedanaest` |
| 20–99 | tens + units | `45` → `četrdeset pet` |
| 100–999 | hundreds have their own forms | `200` → `dvesta`, `300` → `trista`, `400` → `četiristo`, `500` → `petsto` |
| 1 000 | `hiljadu` (not "jedna hiljada") | `1000` → `hiljadu` |
| 2 000–4 000 | **feminine** + `hiljade` | `2000` → `dve hiljade`, `3000` → `tri hiljade` |
| 5 000+ | `hiljada` | `5000` → `pet hiljada` |

Getting `dvesta` wrong ("dvasto") or `dve hiljade` ("dva hiljada") is immediately audible to a native speaker and is
the most common bug in hand-rolled number code.

### Ordinal numbers — a dot after a number is not the end of a sentence

Scraped pages and shared text are full of numbered lists (`1. First item`). Read as cardinal, the marker becomes
"jedan." plus a pause, and the list stops sounding like a list. `ord2sr()` gives the **masculine nominative**:

| Input | Output |
|---|---|
| `1.` `2.` `3.` | `prvi` `drugi` `treći` |
| `11.` `12.` `19.` | `jedanaesti` `dvanaesti` `devetnaesti` |
| `22.` `31.` `99.` | `dvadeset drugi` `trideset prvi` `devedeset deveti` |
| `100.` `215.` `999.` | `stoti` `dvesta petnaesti` `devetsto devedeset deveti` |
| `1.1.` | `prvi prvi` (nested numbering, each component spoken) |

Note `215.` → `dvesta petnaesti`, not `dva petnaesti`: the hundreds stem must come from the **cardinal** hundred
(`_do999(s * 100)`), the same trap as `dvesta` above. Composite ordinals stay two words (`dvadeset drugi`) — the
model reads them as one phrase, and one glued token (`dvadesetdrugi`) risks an unknown word.

**When is `N.` an ordinal?** Not always — `Bilo ih je 5. Sutra idemo.` really is two sentences:

- always ordinal at text start, after `. ! ? … : ; ,`, and after a newline (list position);
- mid-sentence (`poglavlje 3. govori…`) only when the next word is lowercase;
- otherwise the dot is a real sentence end and the number stays cardinal.

The Android client does not need a change: a marker is 2–3 characters, below the client's 12-character minimum for a
sentence, so `1.` always travels with the sentence it introduces.

### Dates

Serbian dates are read as ordinals with case agreement — day and month masculine genitive, **year feminine
genitive** (`šeste`, not `šestog` — the classic bug):

| Input | Output |
|---|---|
| `1. januara 2026. godine` | `prvog januara dve hiljade dvadeset šeste godine` |
| `15.03.2026.` | `petnaestog trećeg dve hiljade dvadeset šeste` |
| `u 2026. godini` | `u dve hiljade dvadeset šestoj godini` |
| `2026. godinu` | `dve hiljade dvadeset šestu godinu` |
| `pre 2026. godina` | `pre dve hiljade dvadeset šest godina` (plural, cardinal) |

Day > 31 followed by a month name is left alone (it was not a date), and the dot before `godine/godini/godinu` is
removed so the model does not pause mid-date.

Every month is listed in all the forms a text actually contains — the months in `-bar` **lose the `a`** in oblique
cases (`decembar` → `decembra`, `septembar` → `septembra`, `oktobar` → `oktobra`, `novembar` → `novembra`), so a
rule "stem + ending" silently misses `10. decembra` and the text falls through to the ordinal rule ("deseta
decembra"). Abbreviated months (`10. dec.`) are mapped to the same table.

Order matters more than any single rule; two dependencies that are easy to get wrong:

- **time and score before ordinals** — `u 13:45.` ends in a dot, and the ordinal rule would turn `45.` into
  `četrdeset peti`;
- **dot-time and ranges before units** — `u 9.30 h` must become a time, not "9 zarez 30 sati", and a range with a
  unit (`5-10 kg` → `pet do deset kilograma`) is expanded in one rule because after the range there are no digits
  left for the unit rule to find.

Also handled: decimal **point** (`1.5` → `jedan zarez pet`) — English-style decimals otherwise turn into
"jedan. pet" with a pause. Order matters: dates first, then thousands, then ordinals, then plain numbers.

Verified by ASR: Whisper renders **ordinals as digits** and cardinals as words, so `22. stavka je opciona` in the
transcript proves the ordinal was spoken (the cardinal `dvadeset dva` comes back as `dvadisit dva`).

The ordinal agrees with the noun that follows it — `1. stavka` → `prva stavka`, `1. poglavlje` → `prvo poglavlje`,
`1. korak` → `prvi korak`, `3. stavke` → `treće stavke` (feminine plural ends like the neuter singular, so `-e` is
narrowed by `-je`). A short exception list keeps masculine genitives masculine (`5. dana` → `petog dana`), and
number-words are skipped so `22. Dvadeset druga stavka` agrees with `druga`, not with `Dvadeset`.

### Everything else that makes the reading literate

| Input | Spoken | Why it matters |
|---|---|---|
| `npr.` `tj.` `itd.` `i dr.` `i sl.` | `na primer`, `to jest`, `i tako dalje`, `i drugi`, `i slično` | otherwise the letters are read out |
| `dr Petrović` `prof Jovanović` | `doktor`, `profesor` | title without a dot is the common Serbian form |
| `str. 5` `br. 12` `ul. Knez Mihailova` | `strana pet`, `broj dvanaest`, `ulica …` | |
| `5 GB` `1 km` `2,5 kg` `1,5 l` `500 MB` | `pet gigabajta`, `jedan kilometar`, `dva zarez pet kilograma`, `jedan zarez pet litara`, `petsto megabajta` | units must agree with the number: `1 kilometar` / `2 kilometra` / `5 kilometara` |
| `€150` `150 €` | `sto pedeset evra` | symbol before the number otherwise lands in front of it |
| `5-10` `2019-2021` | `pet do deset`, `dve hiljade devetnaest do dve hiljade dvadeset jedan` | a hyphen is not a pause |
| `3x4` | `tri puta četiri` | |
| `XXI vek` `II svetski rat` | `dvadeset prvi vek`, `drugi svetski rat` | with a guard so the conjunction `I` ("I onda…") is never read as one |
| `u 13.45` | `u trinaest i četrdeset pet` | dot-time only when the context is a time, so `1.5` stays a decimal |
| `-5°C` | `minus pet stepeni Celzijusa` | |

Units are expanded **before** the acronym rule, otherwise `GB` becomes "ge be". The unit table keeps three forms per
unit (1 / 2–4 / 5+), which is what makes `3 sata` and `5 sati` come out right instead of a single fixed word.

### Times, scores, percentages, money, units

| Input | Output | Why |
|---|---|---|
| `13:45` | `trinaest i četrdeset pet` | colon is not in the model's vocabulary |
| `3:2` | `tri prema dva` | score, not a time — test the time pattern first, then the score pattern |
| `45%` | `četrdeset pet posto` | |
| `1.250,00` | `hiljadu dvesta pedeset` | thousands separators removed, `,00` dropped |
| `1,5` | `jedan zarez pet` | decimal comma → word + digits read one by one |
| `22°C` | `dvadeset dva stepeni Celzijusa` | |
| `€` / `$` / `&` | `evra` / `dolara` / `i` | |

### Abbreviations are spelled out, with a list of exceptions

Serbian readers mostly spell acronyms (`SSH` → "es es ha", `PDV` → "pe de ve"), but say a handful as words
(`RAF` → "raf", `LAN` → "lan"). The server therefore **spells every 2–5 letter all-caps token by default** and keeps a
list of those that are read as words:

```bash
Environment=TTS_ACR_WORDS="RAF,ETF,MATF,FON,RATEL,LAN,WAN,VLAN,RAM,SIM,NIS,NATO,NASA"  # add your own
Environment=TTS_ACR_SPELL="..."                 # force spelling for a specific token
Environment=TTS_ACRONYMS=0                      # disable all of it
```

| Input | Spoken as |
|---|---|
| `SSH`, `GPU`, `MCP`, `API` | `es es ha`, `ge pe u`, `em ce pe`, `a pe i` |
| `PDV-om` | `pe de ve om` |
| `RAF`, `LAN`, `WAN`, `RATEL` | left alone — read as words ("raf", "lan", "van") |
| `VLAN-a` | `VLANa` (case suffix glued to a word-pronounced acronym) |

### Punctuation and symbols

- `:` and `;` → `.` (a pause; leaving them makes the model stall or swallow the next word)
- quotes (`„ “ " « »`), brackets `( ) [ ]`, `* # @ / \ |` → dropped or turned into a space
- `—`, `–`, `…` → pause
- hyphen inside a word → space: `PDV-om` → `PDV om` (otherwise it glues syllables)
- collapse repeated spaces/dots: `" ,"` → `","`, `".."` → `"."`

### Worked example

```
IN : Cena je 1.250,00 dinara (sa PDV-om) — povoljno! Rezultat: 3:2, 15% popusta.
OUT: Cena je hiljadu dvesta pedeset dinara sa PDV om. povoljno! Rezultat. tri prema dva, petnaest posto popusta.
```

Order matters: transliterate → thousands separators → decimals → time → score → percentages → digits → symbols.
(Reversing the last two turns `3:2` into `tri.dva`.)

### Digits are still digits in the *output*

This is intentional: ASR transcribes spoken numbers back as digits (`"1250 dinara"`), so comparing input and transcript
needs a light normalisation of the *expected* text, not a change to the pipeline.

---

## 5.7 Step 5 — objective QA with ASR

Use a strong Serbian ASR as a **judge**, not as part of the product. `tools/asr_check.py` in this repo does it:

```bash
pip install faster-whisper
python tools/asr_check.py --url http://192.168.1.10:8790 --token "$TOKEN" \
       --lang sr --ref ref/voice.wav --sentences tests/sr.txt
```

It prints, per sentence: the audio duration, the synthesis time, and the ASR transcript; then a summary (how many
sentences matched, mean char error rate).

**Reading the results**

- **1:1 match** (allowing number formatting) → good.
- **missing first consonant** (`Prozor` → `Rozor`) → the reference clip starts too abruptly or the model is the F5-style
  one that swallows onsets; re-cut the clip with 200 ms lead silence, or change model.
- **numbers become other numbers** (`dvadeset dva` → `2.2`) → normalisation regex matched too late (digits were still
  digits when the time pattern ran) — reorder as in §5.6.
- **words replaced by similar-sounding nonsense** → wrong language id for the head, or the text is Cyrillic and never
  transliterated.
- **long silence / cut-off end** → trailing-silence trimming grabbed too much; keep ≥ 80 ms tail.

**Baseline measured with this repo** (RTX 3090, `TTS_EXAG=0.3`, `TTS_CFG=0.5`, one female reference clip,
`faster-whisper large-v3`):

```
9/10 sentences with CER <= 15%   mean CER 8.9%
```

The one outlier was `Napolju je 22°C i duva slab vetar.` → ASR "Napuljuje … slav vetar": a genuine model-side
pronunciation slip on two words, exactly the kind of defect this check exists to surface.

> **The metric must canonicalise both sides the same way.** Comparing raw strings gives nonsense: ASR writes numbers
> as digits (`"1250 dinara"`), renders `3:2` as "tri prema dva", and may answer in Cyrillic when the input was Latin.
> `tools/asr_check.py` therefore transliterates and applies the same number/time/score/% rules to the *reference*
> too. With naive comparison the same audio scored 6/10 with 11.9% mean CER — the transcripts were fine, the metric
> was wrong. If you write your own checker, replicate §5.6 on both sides.

Ten test sentences that cover everything are in §5.10 — same set every time, so runs stay comparable.

---

## 5.8 Step 6 — tuning the voice

Two knobs, both environment variables:

| Variable | Effect | Suggested sweep |
|---|---|---|
| `TTS_EXAG` (exaggeration) | how animated the delivery is | 0.2 / 0.3 / 0.5 / 0.7 |
| `TTS_CFG` (cfg weight) | adherence to the reference voice vs. variation | 0.3 / 0.5 / 0.8 |

For a reading voice, `TTS_EXAG=0.3`, `TTS_CFG=0.5` is a good starting point: calm but not flat. Higher `exag` makes
greetings and exclamations livelier and long sentences less stable; higher `cfg` makes the voice more consistent and
slightly more monotone.

Sweep method: 4 combinations × the §5.10 set, rank by ASR match, then listen to the top two by ear. Keep the winning
values in the systemd unit, not in code.

---

## 5.9 Step 7 — check the things around the model

A perfect clip can still be ruined by the client:

- **sentence splitting** — split on `. ! ?` only; do not split on `:` or `;`; do not split inside `1.250` or `3.2`;
  merge fragments shorter than ~15 characters into the previous sentence.
- **pause length** — after trimming head 50 ms / tail 80 ms, sentence boundaries should feel like a comma-length pause.
- **prefetch** — synthesise sentence *n+1* while *n* plays, and start that request **after** the current one returns
  (starting both at once makes them queue on the single GPU and delays the audio you are waiting for).
- **sample rate** — everything is 24 kHz mono PCM16 on the wire; a mismatch plays at the wrong pitch.

---

## 5.10 Test set (Serbian)

Keep this file as `tests/sr.txt` and reuse it after every change:

```
Dobar dan, kako ste danas?
Trenutna temperatura u sobi je 22 stepena, a vlažnost 45%.
Sastanak je zakazan za 13:45 u sali broj 2012.
Utakmica se završila rezultatom 3:2.
Cena je 1.250,00 dinara sa PDV-om.
Данас је лепо време, идемо у шетњу после подне.
Molim vas pošaljite izveštaj do petka.
Prozor u dnevnoj sobi je otvoren već 15 minuta.
Napolju je 22°C i duva slab vetar.
Uvodna rečenicu čitam naglas da proverim prvi suglasnik.
```

The Cyrillic line and the `°C` / `%` / `3:2` / `1.250,00` lines are the ones that break most often.

---

## 5.11 Serbian and English in one service

`detect_lang()` decides per request:

1. any Cyrillic character → `sr`
2. any of `č ć š ž đ` → `sr`
3. otherwise compare English and Serbian stop-word counts (`the, and, is, you, of…` vs `je, su, se, na, da…`)

Force a language with `&lang=sr` / `&lang=en` — worth doing for very short utterances (`"OK"`, `"Nastavi"`), where
there is not enough context for detection.

Known limits: proper names and anglicisms inside a Serbian sentence stay Serbian (correct); an English sentence with
Serbian diacritics is misdetected (rare, force it); a single word is a coin flip (force it).

---

## 5.12 Checklist

- [ ] `/health` shows `langs: ["sr","en"]` and `device: cuda`
- [ ] reference clip: one speaker, 6–15 s, same language, silence at both ends
- [ ] `prep_sr()` output inspected by hand for one complex sentence (numbers, time, `%`, quotes)
- [ ] ASR round-trip on the 10 sentences: at least 8/10 with CER <= 15% (baseline here: 9/10, mean 8.9%)
- [ ] no swallowed first consonants
- [ ] sentence gap ≈ 100 ms, not ≈ 400 ms
- [ ] English sentence in the same service still sounds English (not Serbian-accented)
