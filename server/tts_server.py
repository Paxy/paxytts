#!/usr/bin/env python3
"""PaxyTTS server — srpski (Chatterbox srpski T3 / StyleTTS2) i engleski (Chatterbox stock T3).

Endpoints
  GET  /health                          -> status, engine, languages, load_s
  GET  /tts?text=...&fmt=wav|pcm16&lang=auto|sr|en
  POST /tts {"text": ..., "fmt": ..., "lang": ...}

Env
  TTS_ENGINE=chatterbox|styletts2   (default chatterbox)
  TTS_PORT=8781
  TTS_REF=/opt/paxytts/ref/voice.wav  (referentni glas za srpski)
  TTS_EXAG=0.3  TTS_CFG=0.5
  TTS_VOICE=dragana                  (styletts2 preset)
  TTS_DEVICE=auto|cpu|cuda
  TTS_PRELOAD=0|1                    (1 = učita model odmah; 0 = na prvi zahtev)
  TTS_IDLE_UNLOAD=300                (sekunde mirovanja posle kojih se model istovari; 0 = nikad)
  TTS_VRAM_MIN_GB=8                  (ispod ovoliko slobodnog VRAM-a istovari ollama model)
"""
from __future__ import annotations

import collections
import gc
import io
import os
import re
import threading
import time
import wave

import numpy as np
from fastapi import FastAPI, HTTPException, Query, Response
from pydantic import BaseModel

ENGINE = os.environ.get("TTS_ENGINE", "chatterbox")
PORT = int(os.environ.get("TTS_PORT", "8781"))
REF = os.environ.get("TTS_REF", "/opt/paxytts/ref/voice.wav")
REF_EN = os.environ.get("TTS_REF_EN", "")        # klonirani glas i za engleski (prazno = podrazumevani)
MIXED = os.environ.get("TTS_MIXED", "1") == "1"
ACRONYMS = os.environ.get("TTS_ACRONYMS", "1") != "0"   # 1 = speluj SAMO one sa spiska; 0 = ne diraj ništa   # mešane rečenice: sr/en deo po deo
EXAG = float(os.environ.get("TTS_EXAG", "0.3"))
CFG = float(os.environ.get("TTS_CFG", "0.5"))
VOICE = os.environ.get("TTS_VOICE", "dragana")
DEVICE = os.environ.get("TTS_DEVICE", "auto")
SR = 24000

app = FastAPI(title="PaxyTTS")

# --- LRU keš PCM-a: brzi skokovi po tekstu koji je već pročitan ne diraju GPU ---
_CACHE_MAX_BYTES = int(os.environ.get("TTS_CACHE_MB", "96")) * 1024 * 1024
_cache: "collections.OrderedDict[tuple, bytes]" = collections.OrderedDict()
_cache_bytes = 0
_cache_lock = threading.Lock()
_synth_lock = threading.Lock()          # GPU radi jednu stvar u trenutku
_stats = {"hits": 0, "misses": 0, "busy": 0}
_waiting = 0                              # koliko zahteva čeka na GPU


def _cache_get(key):
    global _cache_bytes
    with _cache_lock:
        pcm = _cache.get(key)
        if pcm is None:
            _stats["misses"] += 1
            return None
        _cache.move_to_end(key)
        _stats["hits"] += 1
        return pcm


def _cache_put(key, pcm: bytes):
    global _cache_bytes
    if len(pcm) > _CACHE_MAX_BYTES // 4:
        return
    with _cache_lock:
        if key in _cache:
            _cache_bytes -= len(_cache[key])
            del _cache[key]
        _cache[key] = pcm
        _cache_bytes += len(pcm)
        while _cache_bytes > _CACHE_MAX_BYTES and _cache:
            _, old = _cache.popitem(last=False)
            _cache_bytes -= len(old)
_lock = threading.Lock()
_st: dict = {"ready": False, "load_s": None, "error": None, "model": None, "engine": ENGINE,
             "t3": {}, "langs": [], "last_used": 0.0, "loads": 0, "unloads": 0}

# --- model se drži samo dok se koristi: učita se na prvi zahtev, istovari posle mirovanja ---
TTS_PRELOAD = os.environ.get("TTS_PRELOAD", "0") == "1"
TTS_IDLE_UNLOAD = float(os.environ.get("TTS_IDLE_UNLOAD", "300"))  # 0 = nikad ne istovaruj
TTS_LOAD_WAIT = float(os.environ.get("TTS_LOAD_WAIT", "180"))      # koliko zahtev čeka na load
TTS_VRAM_MIN_GB = float(os.environ.get("TTS_VRAM_MIN_GB", "8"))    # ispod ovoga: istovari ollama model
_load_lock = threading.Lock()

# ---------------- detekcija jezika ----------------
_EN_WORDS = re.compile(r"\b(the|and|is|are|was|were|you|your|of|to|in|for|with|that|this|have|has|will|"
                       r"not|but|from|they|what|when|where|which|would|could|should|there|about|after|"
                       r"before|because|while|please|hello|thank|good|morning|evening)\b", re.I)
_SR_WORDS = re.compile(r"\b(je|su|se|na|da|sa|za|od|u|i|ne|koji|koja|koje|ali|ili|pri|smo|ste|nije|"
                       r"ako|kada|gde|šta|ovo|ono|može|treba|ima|nema)\b", re.I)


_EN_HINT = re.compile(r"\b(the|and|is|are|was|were|you|your|of|to|in|for|with|that|this|have|has|will|"
                      r"not|but|from|they|what|when|where|which|would|could|should|there|about|after|"
                      r"before|because|while|please|hello|thank|good|morning|evening|also|more|only|"
                      r"just|than|then|them|our|out|up|down|over|into|we|it|its|as|at|by|on|or|if)\b", re.I)
_SR_HINT = re.compile(r"\b(je|su|se|na|da|sa|za|od|u|i|ne|koji|koja|koje|ali|ili|pri|smo|ste|nije|"
                      r"ako|kada|gde|šta|ovo|ono|može|treba|ima|nema|biti|bio|bila|sve|još|samo|"
                      r"već|posle|pre|između|kroz|kod|bez|iz|do|kao|jer|zato|tako|njegov|njen)\b", re.I)


def detect_lang(text: str, hint: str = "") -> str:
    """Jezik rečenice: ćirilica je uvek srpski; inače odnos engleskih i srpskih stop-reči.

    Za vrlo kratke rečenice ("Nastavi.", "Read more.") nema dovoljno signala — tada nasleđujemo
    jezik prethodne rečenice preko `hint` (klijent ga šalje kao lang_hint).
    """
    if re.search(r"[\u0400-\u04FF]", text):
        return "sr"
    low = text.lower()
    words = re.findall(r"[a-zčćšžđ]+", low)
    if not words:
        return hint or "sr"
    diacritics = sum(low.count(c) for c in "čćšžđ")
    en = len(_EN_HINT.findall(low))
    sr = len(_SR_HINT.findall(low))
    # kratko: manje od 4 reči i nema jasnog signala -> nasledi
    if len(words) < 4 and abs(en - sr) < 2:
        # nema signala: nasledi prethodni jezik; ako ga nema, "sr" osim kad ima engleskih reči
        if hint:
            return hint
        return "en" if en and en > sr else "sr"
    if diacritics and en <= sr:
        return "sr"
    if en > sr and (en / max(1, len(words))) >= 0.15:
        return "en"
    if sr > en:
        return "sr"
    # bez ikakvog signala ne pretpostavljamo engleski — srpski je podrazumevani jezik
    if hint:
        return hint
    return "en" if (en and en > sr) else "sr"


# ---------------- priprema teksta za srpski model ----------------
_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ђ": "đ", "е": "e", "ж": "ž",
    "з": "z", "и": "i", "ј": "j", "к": "k", "л": "l", "љ": "lj", "м": "m", "н": "n",
    "њ": "nj", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "ћ": "ć", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "č", "џ": "dž", "ш": "š",
}
_CYR.update({k.upper(): v[0].upper() + v[1:] for k, v in list(_CYR.items())})

_JED = ["nula", "jedan", "dva", "tri", "četiri", "pet", "šest", "sedam", "osam", "devet",
        "deset", "jedanaest", "dvanaest", "trinaest", "četrnaest", "petnaest", "šesnaest",
        "sedamnaest", "osamnaest", "devetnaest"]
_DES = ["", "", "dvadeset", "trideset", "četrdeset", "pedeset", "šezdeset", "sedamdeset",
        "osamdeset", "devedeset"]


def _do999(n: int) -> str:
    if n < 20:
        return _JED[n]
    if n < 100:
        d, j = divmod(n, 10)
        return _DES[d] + ("" if j == 0 else " " + _JED[j])
    s, r = divmod(n, 100)
    hund = {1: "sto", 2: "dvesta", 3: "trista", 4: "četiristo", 5: "petsto",
            6: "šeststo", 7: "sedamsto", 8: "osamsto", 9: "devetsto"}[s]
    return hund + ("" if r == 0 else " " + _do999(r))


def num2sr(n: int) -> str:
    if n < 1000:
        return _do999(n)
    if n < 1_000_000:
        t, r = divmod(n, 1000)
        if t == 1:
            head = "hiljadu"
        elif t == 2:
            head = "dve hiljade"
        elif t in (3, 4):
            head = _do999(t) + " hiljade"
        else:
            head = _do999(t) + " hiljada"
        return head + ("" if r == 0 else " " + _do999(r))
    return " ".join(num2sr(int(c)) for c in str(n))


def _norm_numbers(t: str) -> str:
    """1.250 / 1,250 -> 1250 ; ,00 se briše; ,NN -> 'zarez' + cifre pojedinačno."""
    t = re.sub(r"(?<=\d)[.,](?=\d{3}(?!\d))", "", t)
    t = re.sub(r",0{2}(?!\d)", "", t)
    t = re.sub(r"(?<=\d),(\d{1,2})(?!\d)",
               lambda m: " zarez " + " ".join(_JED[int(d)] for d in m.group(1)), t)
    return t


def _norm_dot_decimals(t: str) -> str:
    """Decimalni zapis sa tačkom: '1.5' -> 'jedan zarez pet' (hiljade su već sređene pre ovoga)."""
    return re.sub(r"(?<=\d)\.(\d{1,2})(?!\d)",
                  lambda m: " zarez " + " ".join(_JED[int(d)] for d in m.group(1)), t)


# ---------------- redni brojevi i datumi ----------------
# Tačka posle broja na početku (ili posle dvotačke) NIJE kraj rečenice: "1. Prva stavka" -> "prva Prva stavka".
_ORD_UNIT = {1: "prvi", 2: "drugi", 3: "treći", 4: "četvrti", 5: "peti",
             6: "šesti", 7: "sedmi", 8: "osmi", 9: "deveti"}
_ORD_TEEN = {10: "deseti", 11: "jedanaesti", 12: "dvanaesti", 13: "trinaesti", 14: "četrnaesti",
             15: "petnaesti", 16: "šesnaesti", 17: "sedamnaesti", 18: "osamnaesti",
             19: "devetnaesti"}
_ORD_TEN = {2: "dvadeseti", 3: "trideseti", 4: "četrdeseti", 5: "pedeseti", 6: "šezdeseti",
            7: "sedamdeseti", 8: "osamdeseti", 9: "devedeseti"}
_ORD_HUND = {1: "stoti", 2: "dvestoti", 3: "tristoti", 4: "četiristoti", 5: "petstoti",
             6: "šeststoti", 7: "sedamstoti", 8: "osamstoti", 9: "devetstoti"}


def ord2sr(n: int) -> str:
    """Redni broj, muški rod, nominativ: 1 -> prvi, 22 -> dvadeset drugi, 100 -> stoti."""
    if n <= 0:
        return "nulti"
    if n < 10:
        return _ORD_UNIT[n]
    if n < 20:
        return _ORD_TEEN[n]
    if n < 100:
        d, j = divmod(n, 10)
        return _ORD_TEN[d] if j == 0 else num2sr(d * 10) + " " + _ORD_UNIT[j]
    if n < 1000:
        s, r = divmod(n, 100)
        if r == 0:
            return _ORD_HUND[s]
        return _do999(s * 100) + " " + ord2sr(r)
    if n < 1_000_000:
        t, r = divmod(n, 1000)
        if r == 0:
            return {1: "hiljaditi", 2: "dvehiljaditi"}.get(t, num2sr(t) + " hiljaditi")
        return num2sr(t * 1000) + " " + ord2sr(r)
    return num2sr(n)


def _ord_case(word: str, case: str) -> str:
    """Menja samo poslednju reč složenog rednog broja (prvi -> prvog/prva/prvo/prvim, treći -> trećeg/…)."""
    soft = word.endswith("ći")
    stem = word[:-2] if soft else word[:-1]
    if case == "gen":                       # prvog, trećeg
        return stem + ("ćeg" if soft else "og")
    if case in ("genf", "n"):               # šeste (ž. genitiv) / prvo (srednji nominativ)
        return stem + ("će" if soft else ("e" if case == "genf" else "o"))
    if case == "loc":                       # prvom? -> prvoj (ž.), trećoj
        return stem + ("ćoj" if soft else "oj")
    if case == "acc":                       # prvu, treću
        return stem + ("ću" if soft else "u")
    if case == "ins":                       # prvim, trećim
        return stem + ("ćim" if soft else "im")
    if case == "f":                         # prva, treća
        return stem + ("ća" if soft else "a")
    return word


def _ord_last(n: int, case: str) -> str:
    head, _, last = ord2sr(n).rpartition(" ")
    return (head + " " if head else "") + _ord_case(last, case)


# reči uz koje redni broj ostaje muški (genitivi množine / imenice na -a muškog roda)
_MASC_AFTER = {"dana", "meseca", "sata", "minuta", "puta", "čoveka", "evra", "dinara", "metara",
               "kilometara", "kilograma", "grama", "litara", "stepena", "posto", "godine", "godina"}
_NUM_WORDS = {"jedan", "jedna", "jedno", "dva", "dve", "tri", "četiri", "pet", "šest", "sedam",
              "osam", "devet", "deset", "jedanaest", "dvanaest", "trinaest", "četrnaest",
              "petnaest", "šesnaest", "sedamnaest", "osamnaest", "devetnaest",
              "dvadeset", "trideset", "četrdeset", "pedeset", "šezdeset", "sedamdeset",
              "osamdeset", "devedeset", "sto", "dvesta", "trista", "četiristo", "petsto",
              "šeststo", "sedamsto", "osamsto", "devetsto", "hiljadu", "hiljade", "hiljada"}


def _ord_for_next(n: int, word: str) -> str:
    """Rod rednog broja po imenici koja sledi: 1. stavka -> prva, 1. poglavlje -> prvo, 1. korak -> prvi."""
    w = re.sub(r"^[^0-9A-Za-zŠĐČĆŽšđčćž]+", "", word or "").strip(".,;:!?()[]\"„“'’")
    if not w:
        return ord2sr(n)
    lw = w.lower()
    if lw in _MASC_AFTER:
        return ord2sr(n)
    last = lw[-1]
    if last == "a":
        return _ord_last(n, "f")            # prva stavka (i srednji rod množine: prva poglavlja)
    if last == "o":
        return _ord_last(n, "n")            # prvo mesto
    if last == "e":
        # "-je" je srednji rod jednine (poglavlje, pitanje), ostalo "-e" je ženski rod množine (stavke)
        return _ord_last(n, "n") if lw.endswith("je") else _ord_last(n, "genf")
    return ord2sr(n)                        # prvi korak, prvi rezultati


_MONTH_GEN = {"januar": "januara", "februar": "februara", "mart": "marta", "april": "aprila",
              "maj": "maja", "jun": "juna", "jul": "jula", "avgust": "avgusta",
              "septembar": "septembra", "oktobar": "oktobra", "novembar": "novembra",
              "decembar": "decembra"}
# Svi oblici koje tekst stvarno sadrži. "-bar" meseci u kosim padežima gube "a" (decembar -> decembra,
# septembar -> septembra), pa se oblik ne može dobiti kao "osnova + nastavak".
_MONTH_FORMS = {
    "januar": ["januar", "januara", "januaru", "januarom"],
    "februar": ["februar", "februara", "februaru", "februarom"],
    "mart": ["mart", "marta", "martu", "martom"],
    "april": ["april", "aprila", "aprilu", "aprilom"],
    "maj": ["maj", "maja", "maju", "majem"],
    "jun": ["jun", "juna", "junu", "junom"],
    "jul": ["jul", "jula", "julu", "julom"],
    "avgust": ["avgust", "avgusta", "avgustu", "avgustom"],
    "septembar": ["septembar", "septembra", "septembru", "septembrom"],
    "oktobar": ["oktobar", "oktobra", "oktobru", "oktobrom"],
    "novembar": ["novembar", "novembra", "novembru", "novembrom"],
    "decembar": ["decembar", "decembra", "decembru", "decembrom"],
}
_MONTH_FORM2KEY = {f: k for k, forms in _MONTH_FORMS.items() for f in forms}
# skraćeni oblici iz teksta ("10. dec.", "3. nov")
_MONTH_FORM2KEY.update({"jan": "januar", "feb": "februar", "mar": "mart", "apr": "april",
                        "avg": "avgust", "sep": "septembar", "sept": "septembar",
                        "okt": "oktobar", "nov": "novembar", "dec": "decembar"})
_MONTH_ALT = "|".join(sorted(_MONTH_FORM2KEY, key=len, reverse=True))


def _norm_dates(t: str) -> str:
    """15.03.2026. -> 'petnaestog trećeg dve hiljade dvadeset šeste'; 1. januara 2026. -> 'prvog januara …'."""
    def numeric(m):
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not (1 <= d <= 31 and 1 <= mo <= 12):
            return m.group(0)
        return f"{_ord_last(d, 'gen')} {_ord_last(mo, 'gen')} {_ord_last(y, 'genf')}"

    t = re.sub(r"(?<!\d)(\d{1,2})\s*\.\s*(\d{1,2})\s*\.\s*(\d{4})(?!\d)", numeric, t)

    def named_year(m):
        d, mon, y = int(m.group(1)), _MONTH_FORM2KEY[m.group(2).lower()], int(m.group(3))
        if not 1 <= d <= 31:
            return m.group(0)
        return f"{_ord_last(d, 'gen')} {_MONTH_GEN[mon]} {_ord_last(y, 'genf')}"

    t = re.sub(rf"(?<!\d)(\d{{1,2}})\s*\.\s*({_MONTH_ALT})(?!\w)\s*\.?\s*(\d{{4}})(?!\d)",
               named_year, t, flags=re.I)

    def named(m):
        d, mon = int(m.group(1)), _MONTH_FORM2KEY[m.group(2).lower()]
        if not 1 <= d <= 31:
            return m.group(0)
        return f"{_ord_last(d, 'gen')} {_MONTH_GEN[mon]}"

    t = re.sub(rf"(?<!\d)(\d{{1,2}})\s*\.\s*({_MONTH_ALT})(?!\w)", named, t, flags=re.I)

    def year(m):
        y, w = int(m.group(1)), m.group(2).lower()
        if w == "godina":
            return f"{num2sr(y)} godina"
        case = "genf" if w == "godine" else ("loc" if w == "godini" else "acc")
        return f"{_ord_last(y, case)} {w}"

    t = re.sub(r"(?<!\d)(\d{4})\s*\.\s*(godin[eiua])\b", year, t, flags=re.I)
    # redni broj + ". godine" (npr. "dve hiljade dvadeset šeste. godine") — tačka nije kraj rečenice
    t = re.sub(r"(?<=[a-zšđčćž])\.\s*(godine|godini|godinu|godina)\b", r" \1", t)
    return t


# Godina je REDNI broj ženskog roda: "2025" -> "dve hiljade dvadeset peta", ne "…pet".
_YEAR_RE = re.compile(r"(?<![\d.,])(\d{4})(\.?)(?!\d|[.,]\d)")
# reč iza godine nosi padež
_YEAR_CASE_WORD = {"godina": "f", "godine": "genf", "godini": "loc", "godinu": "acc"}
# predlog ispred godine nosi padež (u 2025 -> u …petoj, od/do 2025 -> …pete)
_YEAR_PREP = {"u": "loc", "ka": "loc", "od": "genf", "do": "genf", "pre": "genf", "posle": "genf",
              "nakon": "genf", "tokom": "genf", "krajem": "genf", "početkom": "genf",
              "sredinom": "genf", "iz": "genf", "sa": "genf", "ne": "genf", "ni": "genf",
              "nego": "genf", "već": "genf"}


def _norm_years(t: str) -> str:
    """'2025' / '2025.' -> 'dve hiljade dvadeset peta'.

    Godina u tekstu je redni broj (podrazumevana imenica je „godina"), pa kardinalni
    oblik („dve hiljade dvadeset pet") nije srpski. Padež prati reč iza godine
    (godini -> petoj, godine -> pete) ili predlog ispred (u -> petoj, od/do -> pete),
    inače je nominativ (peta). Broj iza kojeg sledi obična reč NIJE godina nego količina
    („2000 evra", „2025 zaposlenih") — takav broj ostaje kardinalni.
    """
    def rep(m):
        y = int(m.group(1))
        dot = m.group(2) or ""
        if not (1900 <= y <= 2100):
            return m.group(0)
        nxt = t[m.end():].lstrip(" \t")
        word = re.match(r"[A-Za-zŠĐČĆŽšđčćž]+", nxt)
        case = ""
        if word:
            w = word.group(0).lower()
            if w in _YEAR_CASE_WORD:
                case = _YEAR_CASE_WORD[w]
            elif w[:1].islower() and not dot:
                return m.group(0)          # količina, ne godina
        if not case:
            pm = re.search(r"([a-zšđčćž]+)$", t[:m.start()].rstrip(" \t").lower())
            if pm and pm.group(1) in _YEAR_PREP:
                case = _YEAR_PREP[pm.group(1)]
        # tačka posle godine pred malim slovom nije kraj rečenice — i ne pravi pauzu
        # („u 2025. smo počeli“ -> „u …petoj smo počeli“, bez zareza)
        if dot and nxt[:1].islower():
            dot = ""
        return _ord_last(y, case or "f") + dot

    return _YEAR_RE.sub(rep, t)


_ORD_MARK = re.compile(r"(?<!\d)(\d{1,3})\.(?=\s|$)")
_NESTED_ORD = re.compile(r"(?<!\d)(\d{1,2}(?:\.\d{1,2})+)\.(?=\s|$)")


def _ord_marks(t: str) -> str:
    """„1. Prva stavka“ -> „prva Prva stavka“. Broj sa tačkom je redni, ne kraj rečenice.

    Redni je uvek na početku teksta/posle dvotačke ili tačke (numerisana lista). Usred rečenice
    je redni samo kad nastavlja malim slovom („poglavlje 3. govori…“); ako sledi veliko slovo,
    tačka je stvarni kraj rečenice („Bilo ih je 5. Sutra idemo.“). Rod se slaže sa imenicom koja sledi.
    """
    def nested(m):
        return " ".join(ord2sr(int(x)) for x in m.group(1).split(".")) + " "

    t = _NESTED_ORD.sub(nested, t)

    def rep(m):
        pre = t[:m.start()].rstrip(" \t")
        rest = t[m.end():].lstrip(" \t\r\n")
        nxt = rest[:1]
        at_start = (not pre) or pre[-1] in ".!?…:;," or pre.endswith("\n")
        if not at_start and not (nxt and nxt.islower()):
            return m.group(0)          # tačka je stvarni kraj rečenice
        n = int(m.group(1))
        for w in rest.split()[:2]:
            if w.strip(".,;:!?()[]\"„“").lower() in _NUM_WORDS:
                continue               # „22. Dvadeset druga stavka“ — preskoči broj-reč
            return _ord_for_next(n, w) + " "
        return ord2sr(n) + " "

    return _ORD_MARK.sub(rep, t)


# ---------------- skraćenice, jedinice, rasponi, rimski brojevi ----------------
# Sve što model izgovori „strano“ ako ostane kako jeste: npr. -> na primer, 5 GB -> pet gigabajta,
# 5-10 -> pet do deset, XXI vek -> dvadeset prvi vek, u 13.45 -> u trinaest i četrdeset pet, -5 -> minus pet.
_ABBREV = {
    "npr": "na primer", "tj": "to jest", "t.j": "to jest", "itd": "i tako dalje",
    "dr": "doktor", "prof": "profesor", "doc": "docent", "mr": "magistar",
    "str": "strana", "br": "broj", "ul": "ulica", "god": "godine", "sv": "sveti",
    "tzv": "takozvani", "o.g": "ove godine", "v.d": "vršilac dužnosti",
    "sl": "slično", "upor": "uporedi", "st": "stav", "čl": "član", "tbl": "tabela",
}
_ABBREV_PAIRS = [(re.compile(rf"\bi\s+{k}\.\s*", re.I), v) for k, v in
                 (("dr", "i drugi"), ("sl", "i slično"), ("ost", "i ostalo"))]

_ABBREV_RE = re.compile(r"\b([A-Za-zŠĐČĆŽšđčćž]{1,4}(?:\.[a-z])?)\.(?=\s|$|[,;:!?)])")


def _expand_abbrev(t: str) -> str:
    """'npr.' -> 'na primer', 'str. 5' -> 'strana 5', 'i dr.' -> 'i drugi'."""
    for rx, rep in _ABBREV_PAIRS:
        t = rx.sub(rep + " ", t)

    def rep(m):
        tok = m.group(1)
        exp = _ABBREV.get(tok.lower())
        if not exp:
            return m.group(0)
        if tok[:1].isupper():
            exp = exp[0].upper() + exp[1:]
        return exp

    t = _ABBREV_RE.sub(rep, t)
    # "dr Petrović", "prof Jovanović" — bez tačke, ali ipak titule
    t = re.sub(r"\bdr\b(?=\s+[A-ZŠĐČĆŽ])", "doktor", t)
    t = re.sub(r"\bprof\b(?=\s+[A-ZŠĐČĆŽ])", "profesor", t)
    t = re.sub(r"\bmr\b(?=\s+[A-ZŠĐČĆŽ])", "magistar", t)
    return t


_PERIOD_LOWER = re.compile(r"([A-Za-zŠĐČĆŽšđčćž]{2,})\.(\s+)(?=[a-zšđčćž])")
# „g." = godina, ali samo kad NE stoji uz broj ("2026 g." i "5 g." rešava _expand_units)
_G_ABBREV = re.compile(r"(?<!\d\s)(?<!\d)g\.(?=\s|$|[,;:!?)])", re.I)
# skraćenica koju ne znamo (jedno slovo + tačka, npr. „v.") — čita se slovo po slovo
_UNKNOWN_ABBREV = re.compile(r"(?<![\w])([A-Za-zŠĐČĆŽšđčćž])\.(?=\s|$|[,;:!?)])")


def _dot_is_ending(t: str, end: int) -> bool:
    """Da li tačka na poziciji `end` (posle skraćenice) završava rečenicu.

    Završava kad je kraj teksta ili kad sledi veliko slovo; pred malim slovom rečenica
    teče dalje („prošle g. smo bili"), pa se tačka ne čita.
    """
    after = t[end:].lstrip(" \t")
    return (not after) or after[:1].isupper()


def _expand_g_abbrev(t: str) -> str:
    """„prošle g." -> „prošle godine".

    Iza broja ovaj skraćeni oblik rešava `_expand_units` (2026 g. -> …šeste godine,
    5 g. -> pet grama), pa se ovde diraju samo samostalna „g.".
    """
    def rep(m):
        tok = m.group(0)
        w = "godine"
        w = w[0].upper() + w[1:] if tok[:1].isupper() else w
        return w + ("." if _dot_is_ending(t, m.end()) else "")
    return _G_ABBREV.sub(rep, t)


def _spell_unknown_abbrev(t: str) -> str:
    """Skraćenicu koju ne znamo izgovaramo slovo po slovo („v." -> „ve").

    Jedno slovo + tačka je uvek skraćenica, nikad reč. Samoglasnike ne diramo jer su
    to i samostalne reči („i", „u", „a", „o"); poznate skraćenice rešava `_expand_abbrev`.
    """
    def rep(m):
        ch = m.group(1)
        if ch.lower() in "aeiou" or ch.lower() in _ABBREV:
            return m.group(0)
        return _spell(ch) + ("." if _dot_is_ending(t, m.end()) else "")

    return _UNKNOWN_ABBREV.sub(rep, t)


def _period_pause(t: str) -> str:
    """Tačka posle koje rečenica nastavlja MALIM slovom nije kraj rečenice — to je pauza (zarez).

    Model na tački nasred rečenice spusti intonaciju i napravi lažni kraj, a klijent takav
    tekst ni ne seče (sve ostaje u jednom komadu). Radi PRE datuma i rednih brojeva, pa se
    ovde dira samo tačka posle REČI; `npr. ovo` i `10. decembra` rešavaju svoja pravila.
    """
    def rep(m):
        if m.group(1).lower() in _ABBREV:      # skraćenica, ne kraj rečenice
            return m.group(0)
        return m.group(1) + ", "
    return _PERIOD_LOWER.sub(rep, t)


# (jedan, 2–4, 5+), rod za broj 1 (jedan/jedna) i 2 (dva/dve)
_UNITS = {
    "km/h": (("kilometar na sat", "kilometra na sat", "kilometara na sat"), "m"),
    "m/s": (("metar u sekundi", "metra u sekundi", "metara u sekundi"), "m"),
    "km²": (("kvadratni kilometar", "kvadratna kilometra", "kvadratnih kilometara"), "m"),
    "m²": (("kvadratni metar", "kvadratna metra", "kvadratnih metara"), "m"),
    "cm³": (("kubni centimetar", "kubna centimetra", "kubnih centimetara"), "m"),
    "kWh": (("kilovat čas", "kilovat časa", "kilovat časova"), "m"),
    "mAh": (("miliamper čas", "miliamper časa", "miliamper časova"), "m"),
    "GHz": (("gigaherc", "gigaherca", "gigaherca"), "m"),
    "MHz": (("megaherc", "megaherca", "megaherca"), "m"),
    "kHz": (("kiloherc", "kiloherca", "kiloherca"), "m"),
    "GB": (("gigabajt", "gigabajta", "gigabajta"), "m"),
    "MB": (("megabajt", "megabajta", "megabajta"), "m"),
    "TB": (("terabajt", "terabajta", "terabajta"), "m"),
    "kB": (("kilobajt", "kilobajta", "kilobajta"), "m"),
    "KB": (("kilobajt", "kilobajta", "kilobajta"), "m"),
    "km": (("kilometar", "kilometra", "kilometara"), "m"),
    "cm": (("centimetar", "centimetra", "centimetara"), "m"),
    "mm": (("milimetar", "milimetra", "milimetara"), "m"),
    "kg": (("kilogram", "kilograma", "kilograma"), "m"),
    "dl": (("decilitar", "decilitra", "decilitara"), "m"),
    "ml": (("mililitar", "mililitra", "mililitara"), "m"),
    "kW": (("kilovat", "kilovata", "kilovata"), "m"),
    "MW": (("megavat", "megavata", "megavata"), "m"),
    "ms": (("milisekunda", "milisekunde", "milisekundi"), "f"),
    "min": (("minut", "minuta", "minuta"), "m"),
    "din": (("dinar", "dinara", "dinara"), "m"),
    "RSD": (("dinar", "dinara", "dinara"), "m"),
    "EUR": (("evro", "evra", "evra"), "m"),
    "eur": (("evro", "evra", "evra"), "m"),
    "USD": (("dolar", "dolara", "dolara"), "m"),
    "m": (("metar", "metra", "metara"), "m"),
    "l": (("litar", "litra", "litara"), "m"),
    "g": (("gram", "grama", "grama"), "m"),
    "t": (("tona", "tone", "tona"), "f"),
    "h": (("sat", "sata", "sati"), "m"),
    "s": (("sekunda", "sekunde", "sekundi"), "f"),
    "W": (("vat", "vata", "vata"), "m"),
    "V": (("volt", "volta", "volti"), "m"),
    "A": (("amper", "ampera", "ampera"), "m"),
}
_UNIT_ALT = "|".join(re.escape(k) for k in sorted(_UNITS, key=len, reverse=True))
_UNIT_RE = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d{3})*(?:[.,]\d{1,2})?)\s*(" + _UNIT_ALT + r")(?![\w/²³])(\.?)")
_CUR_RE = re.compile(r"([€$])\s*(\d+(?:[.,]\d{3})*(?:[.,]\d{1,2})?)")
_THOU = re.compile(r"^(\d{1,3}(?:[.,]\d{3})+)(?:[.,]\d{1,2})?$")
_DEC = re.compile(r"^(\d+)[.,](\d{1,2})$")


def _num_words(tok: str):
    """'1.250' -> ('1250', 1250, False); '1,5' -> ('jedan zarez pet', 1, True); None ako ne razume."""
    t = tok.replace(" ", "")
    m = _THOU.match(t)
    if m:
        n = int(re.sub(r"[.,]", "", m.group(1)))
        return num2sr(n), n, False
    m = _DEC.match(t)
    if m:
        whole = num2sr(int(m.group(1)))
        frac = " ".join(_JED[int(d)] for d in m.group(2))
        return f"{whole} zarez {frac}", int(m.group(1)), True
    try:
        n = int(t)
    except ValueError:
        return None
    return num2sr(n), n, False


def _num_gender(n: int, gender: str) -> str:
    w = num2sr(n)
    if gender == "f":
        return "jedna" if w == "jedan" else ("dve" if w == "dva" else w)
    if gender == "n":
        return "jedno" if w == "jedan" else w
    return w


def _unit_form(n: int, key: str) -> str:
    forms, gender = _UNITS[key]
    mod = n % 100
    if mod == 1:
        return _num_gender(n, gender) + " " + forms[0]
    if 2 <= mod <= 4:
        return _num_gender(n, gender) + " " + forms[1]
    return num2sr(n) + " " + forms[2]


def _expand_units(t: str) -> str:
    """'5 GB' -> 'pet gigabajta', '1 km' -> 'jedan kilometar', '1,5 l' -> 'jedan zarez pet litara'."""
    def rep(m):
        parsed = _num_words(m.group(1))
        if not parsed:
            return m.group(0)
        words, n, is_dec = parsed
        key = m.group(2)
        forms, _gender = _UNITS[key]
        dot = m.group(3) or ""
        if dot and t[m.end():].lstrip(" \t")[:1].islower():
            dot = ""                    # „2026 g. je nova" — tačka posle jedinice nije kraj rečenice
        if is_dec:
            return words + " " + forms[2] + dot
        if key == "g" and 1900 <= n <= 2100:        # "2026 g." je godina, ne gram
            return f"{_ord_last(n, 'genf')} godine" + dot
        return _unit_form(n, key) + dot

    def cur(m):
        parsed = _num_words(m.group(2))
        if not parsed:
            return m.group(0)
        words, n, is_dec = parsed
        key = "EUR" if m.group(1) == "€" else "USD"
        return words + " " + _UNITS[key][0][2] if is_dec else _unit_form(n, key)

    return _UNIT_RE.sub(rep, _CUR_RE.sub(cur, t))


_ROMAN_OK = {"I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII", "XIII",
             "XIV", "XV", "XVI", "XVII", "XVIII", "XIX", "XX", "XXI"}
_ROMAN_FOLLOW = {"vek", "veka", "veku", "vekom", "svetski", "svetskog", "svetskom", "rat", "rata",
                 "ratu", "svet", "poglavlje", "deo", "deo"}
_VEK_CASE = {"vek": "", "veka": "gen", "veku": "loc", "vekom": "ins"}
_ROMAN_VAL = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}
_ROMAN_RE = re.compile(r"\b([IVXLC]{1,6})\.?(?=\s+[A-Za-zŠĐČĆŽšđčćž])")


def _rom2int(s: str) -> int:
    total = 0
    prev = 0
    for ch in reversed(s):
        v = _ROMAN_VAL[ch]
        total += -v if v < prev else v
        prev = max(prev, v)
    return total


def _expand_roman(t: str) -> str:
    """'XXI vek' -> 'dvadeset prvi vek', 'II svetski rat' -> 'drugi svetski rat'."""
    def rep(m):
        tok = m.group(1)
        if tok not in _ROMAN_OK:
            return m.group(0)
        words = t[m.end():].split()
        if not words:
            return m.group(0)
        nxt_raw = words[0].strip(".,;:!?")
        nxt = nxt_raw.lower()
        if not (nxt in _ROMAN_FOLLOW or (len(tok) >= 2 and nxt_raw[:1].isupper())):
            return m.group(0)          # "I onda…" je rečca, ne rimski jedan
        n = _rom2int(tok)
        return _ord_last(n, _VEK_CASE.get(nxt, ""))

    return _ROMAN_RE.sub(rep, t)


_RANGE_RE = re.compile(r"(?<![\d.,\-–])(\d{1,4})\s*[-–]\s*(\d{1,4})(?![\d.,\-–])"
                       r"\s*(" + _UNIT_ALT + r")?(?![\w/²³])")
_MUL_RE = re.compile(r"(?<![\w.,])(\d{1,3})\s*[x×*]\s*(\d{1,3})(?![\w])")


def _norm_ranges(t: str) -> str:
    """'5-10' -> 'pet do deset', '3x4' -> 'tri puta četiri'."""
    t = _MUL_RE.sub(lambda m: f"{num2sr(int(m.group(1)))} puta {num2sr(int(m.group(2)))}", t)

    def rep(m):
        head = f"{num2sr(int(m.group(1)))} do {num2sr(int(m.group(2)))}"
        unit = m.group(3)
        if unit:                              # "5-10 kg" -> "pet do deset kilograma"
            return head + " " + _UNITS[unit][0][2]
        return head

    return _RANGE_RE.sub(rep, t)


_TIME_DOT = re.compile(r"(?<![\d.,])(\d{1,2})\.(\d{2})(?![\d.,])(\s*(?:h|sati|časa|časova)\b)?")


def _norm_time_dot(t: str) -> str:
    """'u 13.45' / '13.45 h' -> 'trinaest i četrdeset pet' (decimalni '1.5' ostaje decimala)."""
    def rep(m):
        h, mi = int(m.group(1)), int(m.group(2))
        if not (0 <= h <= 23 and 0 <= mi <= 59):
            return m.group(0)
        pre = t[:m.start()].rstrip(" \t").lower()
        looks_time = bool(m.group(3)) or pre.endswith((" u", " od", " do", " oko", " posle", " pre")) or pre == "u"
        if not looks_time:
            return m.group(0)
        return f"{num2sr(h)} i {num2sr(mi)}"

    return _TIME_DOT.sub(rep, t)


def _norm_minus(t: str) -> str:
    """'-5' -> 'minus pet' (temperature, negativni brojevi)."""
    return re.sub(r"(?<![\w\d])[-−]\s*(\d)", r"minus \1", t)


def _clean_symbols(t: str) -> str:
    """Znakovi koje model ne izgovara lepo: : ; navodnici, zagrade, crte, & € $ ° ...

    Dvotačka, tačka-zarez i crta su PAUZA, ne kraj rečenice — zato idu u zarez kad rečenica
    nastavlja malim slovom („piše: read more…“ -> „piše, read more…“). Tačka se stavlja samo
    kad posle njih ide veliko slovo ili je tu kraj teksta; inače bi TTS pravio spuštenu
    intonaciju i pauzu nasred rečenice.
    """
    def pause(m):
        after = t[m.end():].lstrip(" \t")
        return ". " if (not after or after[:1].isupper()) else ", "

    t = re.sub(r"\s*[—–…]+\s*", pause, t)
    t = re.sub(r"[„“”\"«»'’‘`]", "", t)
    t = re.sub(r"[()\[\]{}<>]", " ", t)
    t = re.sub(r"\s*[:;]+\s*", pause, t)
    t = t.replace("&", " i ").replace("€", " evra ").replace("$", " dolara ")
    t = t.replace("°C", " stepeni Celzijusa ").replace("°", " stepeni ")
    t = re.sub(r"[\\/|*#@^_~+=]", " ", t)
    t = re.sub(r"(?<=\w)-(?=\w)", " ", t)      # PDV-om -> PDV om
    t = re.sub(r"-{2,}", " ", t)
    t = re.sub(r"\s*\.\s*(?=[,.!?])", "", t)
    t = re.sub(r"\s+([,.;!?])", r"\1", t)      # zagrade ostave razmak ispred zareza
    t = re.sub(r"\s+\.", ".", t)
    t = re.sub(r"\.(?=\S)", ". ", t)
    t = re.sub(r"\.{2,}", ".", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()



# --- skraćenice se speluju (SSH -> "es es ha"), osim onih koje se čitaju kao reč ---
_LETTER_SR = {
    "a": "a", "b": "be", "c": "ce", "č": "če", "ć": "će", "d": "de", "dž": "dž", "đ": "đ",
    "e": "e", "f": "ef", "g": "ge", "h": "ha", "i": "i", "j": "je", "k": "ka", "l": "el",
    "lj": "elj", "m": "em", "n": "en", "nj": "enj", "o": "o", "p": "pe", "q": "ku", "r": "er",
    "s": "es", "t": "te", "u": "u", "v": "ve", "w": "duplo ve", "x": "iks", "y": "ipsilon",
    "z": "ze", "ž": "že", "š": "še",
}
_ACR_WORDY = {"NASA", "UNESCO", "RADAR", "LASER", "COVID", "NATO", "KFOR", "UNICEF",
              "AIDS", "SIDA", "IKEA", "FIFA", "UEFA", "RAID", "SATA", "VLAN", "SAN", "NAS",
              "PAN", "MAN", "SIM", "PIN", "ROM", "RAM", "LAN", "WAN", "NAT", "VAN", "MAG",
              "RATEL", "FON", "SOKOJ", "UNS", "DIF", "RAF", "ETF", "MATF", "FTN", "PMF", "PBF",
              "NIS", "EPS", "SBB", "MTS", "VIP"}
# sve ostale velike skraćenice 2–5 slova se speluju (SSH, GPU, MCP, SLA, KPI…)
_VOWELS = "AEIOU"
# Uvek spelovano (i kad bi po pravilu moglo da se čita kao reč): fakulteti, institucije…
_ACR_SPELL = {t.strip().upper() for t in os.environ.get(
    "TTS_ACR_SPELL",
    "SSH,GPU,CPU,USB,API,PDF,HTTPS,HTTP,TCP,IP,DNS,DHCP,VPN,SQL,JSON,XML,CSV,URL,URI,UUID,SLA,HDMI,SSD,HDD").split(",") if t.strip()}
# Uvek kao reč (dodatno na whitelist)
_ACR_WORDS_EXTRA = {t.strip().upper() for t in os.environ.get("TTS_ACR_WORDS", "").split(",") if t.strip()}


def _read_as_word(tok: str) -> bool:
    """Da li se skraćenica izgovara kao reč (LAN, WAN, RAM) ili slovo po slovo (SSH, GPU, API)?

    Pravilo: ako ima tačno jedan samoglasnik i on nije na ivici (LAN, WAN, RAM, SIM, PIN, VLAN),
    izgovara se kao reč. GPU/CPU/USB/API imaju samoglasnik na ivici -> speluju se.
    """
    if tok in _ACR_WORDS_EXTRA:
        return True
    if tok in _ACR_SPELL:
        return False
    if tok in _ACR_WORDY:
        return True
    if len(tok) < 3 or len(tok) > 5:
        return False
    if not tok.isalpha():
        return False
    idx = [i for i, ch in enumerate(tok) if ch in _VOWELS]
    if len(idx) != 1:
        return False
    return 0 < idx[0] < len(tok) - 1


def _spell(tok: str) -> str:
    low = tok.lower()
    out = []
    i = 0
    while i < len(low):
        two = low[i:i + 2]
        if two in ("dž", "lj", "nj"):
            out.append(_LETTER_SR[two])
            i += 2
        else:
            out.append(_LETTER_SR.get(low[i], low[i]))
            i += 1
    sep = os.environ.get("TTS_ACR_SEP", " ")   # razmak ili ", "
    return sep.join(out)


def expand_acronyms(t: str) -> str:
    """SSH -> es es ha; PDV -> pe de ve; NATO ostaje reč."""
    def rep(m):
        tok = m.group(0)
        if len(tok) == 1:
            return tok
        if tok in _ACR_WORDS_EXTRA or tok in _ACR_WORDY:
            return tok                      # RAF, LAN, WAN, RATEL... ostaju reči
        return _spell(tok)                  # ostale kratke skraćenice se speluju
    def rep_case(m):
        tok, suf = m.group(1), m.group(2)
        if tok in _ACR_WORDS_EXTRA or tok in _ACR_WORDY:
            return tok + suf                # VLAN-a -> VLANa, RAF-u -> RAFu
        return _spell(tok) + " " + suf       # PDV-om -> pe de ve om

    t = re.sub(r"\b([A-ZČĆŠŽĐ]{2,6})-(\w{1,3})\b", rep_case, t)
    return re.sub(r"\b[A-ZČĆŠŽĐ]{2,6}\b", rep, t)


def prep_sr(text: str) -> str:
    out = "".join(_CYR.get(ch, ch) for ch in text)
    out = _period_pause(out)        # "rečenica. nastavak" -> pauza; veliko slovo = pravi kraj
    out = _expand_g_abbrev(out)     # prošle g. -> prošle godine (posle broja: _expand_units)
    out = _expand_abbrev(out)       # npr. -> na primer, str. -> strana, i dr. -> i drugi
    out = _norm_time_dot(out)       # u 9.30 h -> u devet i trideset (PRE jedinica: "30 h" ne sme u sate)
    out = _norm_ranges(out)         # 5-10 -> pet do deset, 3x4 -> tri puta četiri
    out = _expand_units(out)        # 5 GB -> pet gigabajta (PRE skraćenica — GB se ne speluje)
    out = _expand_roman(out)        # XXI vek -> dvadeset prvi vek
    if ACRONYMS:
        out = expand_acronyms(out)
    out = _spell_unknown_abbrev(out)  # nepoznata skraćenica -> slovo po slovo (v. -> ve)
    out = _norm_dates(out)          # 10. decembra 2026. / 15.03.2026. / 2026. godine
    out = _norm_years(out)          # 2025 -> dve hiljade dvadeset peta (pre brojeva: 1.250 ostaje količina)
    out = _norm_numbers(out)        # 1.250 / 1,250 / 1,5
    # vreme i rezultat PRE rednih brojeva: "13:45." ne sme da postane "četrdeset peti"
    out = re.sub(r"(\d{1,2}):(\d{2})",
                 lambda m: num2sr(int(m.group(1))) + " i " + num2sr(int(m.group(2))), out)
    out = re.sub(r"(\d+)\s*:\s*(\d+)",
                 lambda m: num2sr(int(m.group(1))) + " prema " + num2sr(int(m.group(2))), out)
    out = re.sub(r"(\d+)\s*%", lambda m: num2sr(int(m.group(1))) + " posto", out)
    out = _ord_marks(out)           # 1. -> prvi/prva (mora pre decimala i opšte konverzije brojeva)
    out = _norm_dot_decimals(out)   # 1.5 -> jedan zarez pet
    out = _norm_minus(out)          # -5 -> minus pet
    out = re.sub(r"\d+", lambda m: num2sr(int(m.group(0))), out)
    out = _clean_symbols(out)
    return out


def prep_en(text: str) -> str:
    """Engleski: bez diranja skraćenica (opciono se uključi kroz TTS_ACRONYMS=1)."""
    t = text
    if ACRONYMS:
        t = re.sub(r"\b[A-Z]{2,6}\b",
                   lambda m: " ".join(m.group(0)) if m.group(0) in _ACR_SPELL else m.group(0), t)
    return _clean_symbols(t)


_WORD = re.compile(r"[A-Za-zČĆŠŽĐčćšžđ]+|\d+|[^\s]", re.U)
_SEG_SPLIT = re.compile(r"([:;()\[\]„“\"\u2014\u2013]+|\s-\s)")


def _seg_score(seg: str) -> tuple[float, float, int]:
    """(en_ratio, sr_ratio, broj_slova) za segment."""
    words = [w for w in re.findall(r"[A-Za-zČĆŠŽĐčćšžđ]+", seg, re.U)]
    if not words:
        return 0.0, 0.0, 0
    low = " ".join(words).lower()
    diacritics = sum(low.count(c) for c in "čćšžđ")
    en = len(_EN_HINT.findall(low))
    sr = len(_SR_HINT.findall(low))
    n = len(words)
    return en / n, (sr + diacritics) / n, n


def split_by_lang(text: str) -> list[tuple[str, str]]:
    """Deli rečenicu na delove po jeziku — samo kad je smena jezika očigledna.

    Granice su prirodne pauze (dvotačka, zagrada, navodnik, crta). Deo se proglašava engleskim kada
    engleske funkcijske reči čine >=30% njegovih reči; srpskim kada ima naše dijakritike ili >=20%
    srpskih funkcijskih reči. Sve ostalo nasleđuje jezik suseda. Vraća [] kada nema jasne smene.
    """
    if not text.strip():
        return []
    raw = _SEG_SPLIT.split(text)
    segs: list[list] = []          # [lang, tekst]
    for chunk in raw:
        if not chunk or not chunk.strip():
            continue
        if _SEG_SPLIT.fullmatch(chunk):
            # interpunkcija ostaje uz prethodni segment
            if segs:
                segs[-1][1] += chunk
            continue
        en_r, sr_r, n = _seg_score(chunk)
        if n < 3:
            lang = None
        elif en_r >= 0.30 and en_r > sr_r:
            lang = "en"
        elif sr_r >= 0.20:
            lang = "sr"
        else:
            lang = None
        if segs and (lang is None or lang == segs[-1][0]):
            segs[-1][1] += " " + chunk
        else:
            segs.append([lang, chunk.strip()])
    # segmenti bez signala nasleđuju prethodni jezik, a prvi uzima dominantni jezik teksta
    en_r_all, sr_r_all, _ = _seg_score(text)
    default_lang = "en" if (en_r_all > sr_r_all and not re.search(r"[\u0400-\u04FF]", text)) else "sr"
    merged: list[list] = []
    last_known = default_lang
    for lang, txt in segs:
        if lang is None:
            lang = last_known
        else:
            last_known = lang
        if merged and lang == merged[-1][0]:
            merged[-1][1] += " " + txt
        else:
            merged.append([lang, txt])
    # kratke delove (<3 reči) pripoji prethodnom
    out: list[list] = []
    for lang, txt in merged:
        words = re.findall(r"[A-Za-zČĆŠŽĐčćšžđ]+", txt, re.U)
        if len(words) < 3 and out:
            out[-1][1] += " " + txt
            continue
        out.append([lang, txt])
    if len(out) < 2 or len({l for l, _ in out}) < 2:
        return []
    return [(l, t.strip()) for l, t in out]


def _load():
    t0 = time.time()
    _st["error"] = None
    try:
        if ENGINE == "chatterbox":
            import glob

            import torch
            import torchaudio  # noqa: F401
            from huggingface_hub import hf_hub_download
            from safetensors.torch import load_file

            from chatterbox.models.t3 import T3
            from chatterbox.models.t3.modules.t3_config import T3Config
            from chatterbox.mtl_tts import ChatterboxMultilingualTTS

            ck = os.environ.get("TTS_CKPT_DIR", "/opt/paxytts/ckpt")
            snap = glob.glob(os.path.expanduser(
                "~/.cache/huggingface/hub/models--ResembleAI--chatterbox/snapshots/*"))[0]
            os.makedirs(ck, exist_ok=True)
            for n in ("ve.pt", "s3gen.pt", "grapheme_mtl_merged_expanded_v1.json", "conds.pt"):
                if not os.path.exists(os.path.join(ck, n)):
                    os.symlink(os.path.join(snap, n), os.path.join(ck, n))
            v2 = os.path.join(ck, "t3_mtl23ls_v2.safetensors")
            if not os.path.exists(v2):
                os.symlink(os.path.join(snap, "t3_mtl23ls_v3.safetensors"), v2)
            dev = ("cuda" if torch.cuda.is_available() else "cpu") if DEVICE == "auto" else DEVICE
            model = ChatterboxMultilingualTTS.from_local(ck, dev)

            t3_sr = T3(T3Config.multilingual())
            t3_sr.load_state_dict(load_file(hf_hub_download(
                "nikolaknezevic/chatterbox-serbian-t3", "t3_sr.safetensors")), strict=False)
            t3_sr.to(dev).eval()

            t3_en = T3(T3Config.multilingual())
            t3_en.load_state_dict(load_file(os.path.join(snap, "t3_mtl23ls_v3.safetensors")), strict=False)
            t3_en.to(dev).eval()

            model.t3 = t3_sr
            _st["t3"] = {"sr": t3_sr, "en": t3_en}
            _st["model"] = ("chatterbox", model, dev)
            _st["langs"] = ["sr", "en"]
        else:
            import sys

            sys.path.insert(0, os.environ.get("STYLETTS_DIR", "/opt/paxytts/styletts2"))
            from serbian_tts import SerbianTTS  # noqa: E402

            _st["model"] = ("styletts2", SerbianTTS(device=DEVICE), DEVICE)
            _st["langs"] = ["sr"]
        _st["load_s"] = round(time.time() - t0, 2)
        _st["ready"] = True
        _st["loads"] = _st.get("loads", 0) + 1
        _st["last_used"] = time.time()
    except Exception as exc:  # noqa: BLE001
        _st["error"] = f"{type(exc).__name__}: {exc}"


def _vram_free_bytes():
    try:
        import torch
        if not torch.cuda.is_available():
            return None
        free, _total = torch.cuda.mem_get_info()
        return free
    except Exception:  # noqa: BLE001
        return None


def _yield_ollama_vram(need_bytes: int) -> bool:
    """Ako VRAM drži ollama model (qwen4), istovari ga — govor ima prednost, LLM se sam vrati."""
    import json as _json
    import urllib.request
    url = os.environ.get("TTS_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    try:
        with urllib.request.urlopen(url + "/api/ps", timeout=4) as r:
            models = [m.get("name") for m in _json.loads(r.read().decode("utf-8", "replace")).get("models", [])]
        if not models:
            return False
        for name in models:
            if not name:
                continue
            body = _json.dumps({"model": name, "keep_alive": 0}).encode()
            req = urllib.request.Request(url + "/api/generate", data=body,
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=120).read()   # čeka i tekući turn, pa istovari
        for _ in range(30):
            time.sleep(1)
            free = _vram_free_bytes()
            if free is None or free >= need_bytes:
                break
        print("ollama model istovaren da TTS dobije VRAM", flush=True)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"upozorenje: nisam mogao da istovarim ollama model ({type(exc).__name__}: {exc})",
              flush=True)
        return False


def _ensure_loaded() -> None:
    """Model se učitava na prvi zahtev (i posle istovara); ostali zahtevi čekaju isti load."""
    if _st["ready"]:
        _st["last_used"] = time.time()
        return
    if not _load_lock.acquire(timeout=TTS_LOAD_WAIT):
        raise HTTPException(503, "model se učitava (red je pun, pokušaj ponovo)")
    try:
        if not _st["ready"]:
            if ENGINE == "chatterbox" and DEVICE != "cpu":
                need = int(TTS_VRAM_MIN_GB * 2**30)
                free = _vram_free_bytes()
                if free is not None and free < need:
                    print(f"VRAM slobodno {free / 2**30:.1f} GB < {TTS_VRAM_MIN_GB:.0f} GB", flush=True)
                    _yield_ollama_vram(need)
            _load()
    finally:
        _load_lock.release()
    if not _st["ready"]:
        raise HTTPException(503, f"model not ready ({_st['error'] or 'loading'})")
    _st["last_used"] = time.time()


def _unload(reason: str = "idle") -> None:
    """Isprazni VRAM/RAM (težine ostaju na disku); sledeći zahtev ih ponovo učita."""
    if not _st["ready"]:
        return
    _st["model"] = None
    _st["t3"] = {}
    _st["ready"] = False
    _st["load_s"] = None
    _st["last_used"] = 0.0
    _st["unloads"] = _st.get("unloads", 0) + 1
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:  # noqa: BLE001
        pass
    print(f"model istovaren ({reason}) — VRAM oslobođen", flush=True)


def _idle_watchdog() -> None:
    while True:
        time.sleep(10)
        if TTS_IDLE_UNLOAD <= 0 or not _st["ready"] or _waiting:
            continue
        if (time.time() - _st.get("last_used", 0)) < TTS_IDLE_UNLOAD:
            continue
        if _synth_lock.acquire(timeout=0.5):   # znači nema sinteze u toku
            try:
                _unload(f"idle {int(TTS_IDLE_UNLOAD)}s")
            finally:
                _synth_lock.release()



@app.on_event("startup")
def _startup():
    threading.Thread(target=_idle_watchdog, daemon=True).start()
    if TTS_PRELOAD:
        threading.Thread(target=_load, daemon=True).start()


class TTSReq(BaseModel):
    text: str
    fmt: str = "wav"
    lang: str = "auto"


def _synth(text: str, lang: str = "auto") -> tuple[np.ndarray, str]:
    text = (text or "").strip()
    if not text:
        raise HTTPException(400, "empty text")
    # Model je autoregresivan: ako tekst nije zatvoren rečenicom, ume da „izmисли" rep.
    # Zato svaki zahtev dobija završnu tačku ako je nema.
    if text[-1] not in ".!?…:;,":
        text += "."
    elif text[-1] in ":;,–-":
        text = text[:-1].rstrip() + "."
    use = detect_lang(text) if lang in ("auto", "", None) else lang
    key = (use, text)
    cached = _cache_get(key)          # keširan tekst ne dira ni VRAM ni model
    if cached is not None:
        return np.frombuffer(cached, dtype="<i2").astype(np.float32) / 32768.0, use
    _ensure_loaded()                  # učitava se na zahtev (posle istovara ponovo)
    kind, model, dev = _st["model"]
    segs = split_by_lang(text) if (MIXED and lang in ("auto", "", None)) else []
    if use not in _st["langs"]:
        raise HTTPException(400, f"jezik '{use}' nije podržan na ovom motoru ({_st['langs']})")
    global _waiting
    wait_s = float(os.environ.get("TTS_LOCK_WAIT", "12"))
    max_q = int(os.environ.get("TTS_MAX_QUEUE", "2"))     # više od ovoga = odbij odmah
    if _waiting > max_q:
        _stats["busy"] += 1
        raise HTTPException(503, "server busy (red je pun, pokušaj ponovo)")
    _waiting += 1
    try:
        acquired = _synth_lock.acquire(timeout=wait_s)
        if not acquired:
            _stats["busy"] += 1
            raise HTTPException(503, "server busy (predugo čekanje)")
        try:
            res = _synth_locked(text, use, kind, model, key)
            _st["last_used"] = time.time()
            return res
        finally:
            _synth_lock.release()
    finally:
        _waiting -= 1


def _synth_locked(text: str, use: str, kind, model, key) -> tuple[np.ndarray, str]:
    if kind == "chatterbox":
        if use == "sr":
            text = prep_sr(text)
        else:
            text = prep_en(text)
        with _lock:
            model.t3 = _st["t3"][use]
            prompt = REF if use == "sr" else (REF_EN or None)
            wav = model.generate(text, language_id=("pl" if use == "sr" else "en"),
                                 audio_prompt_path=prompt,
                                 exaggeration=EXAG, cfg_weight=CFG)
            a = wav.detach().cpu().numpy().astype(np.float32).reshape(-1)
    else:
        if use != "sr":
            raise HTTPException(400, "StyleTTS2 motor podržava samo srpski")
        text = prep_sr(text)
        with _lock:
            a = model.synthesize(text, voice=VOICE).detach().cpu().numpy().astype(np.float32).reshape(-1)
    peak = float(np.max(np.abs(a))) or 1.0
    if peak > 1.0:
        a = a / peak
    a = trim_silence(a)
    _cache_put(key, (np.clip(a, -1, 1) * 32767).astype("<i2").tobytes())
    return a, use


def trim_silence(a: np.ndarray, head_ms: int = 50, tail_ms: int = 80, thr: float = 0.008) -> np.ndarray:
    """Skida tišinu sa početka/kraja — bez toga pauza između rečenica deluje predugo."""
    if a.size == 0:
        return a
    thr_abs = max(thr * float(np.max(np.abs(a)) or 1.0), 1e-4)
    loud = np.where(np.abs(a) > thr_abs)[0]
    if loud.size == 0:
        return a
    h = int(SR * head_ms / 1000)
    t = int(SR * tail_ms / 1000)
    start = max(0, int(loud[0]) - h)
    end = min(len(a), int(loud[-1]) + t)
    return a[start:end]


def _wav_bytes(a: np.ndarray) -> bytes:
    pcm = (np.clip(a, -1, 1) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm)
    return buf.getvalue()


def _respond(text: str, fmt: str, lang: str, t0: float):
    a, used = _synth(text, lang)
    segs = split_by_lang(text) if (MIXED and lang in ("auto", "", None)) else []
    # dominantni jezik (za X-Lang): najčešći među segmentima
    if segs:
        # dominantan = jezik sa najviše znakova (ne broj segmenata)
        weight = {}
        for l, t in segs:
            weight[l] = weight.get(l, 0) + len(t)
        dominant = max(weight, key=weight.get)
    else:
        dominant = used
    hdr = {"X-Duration": f"{len(a)/SR:.2f}", "X-Synth": f"{time.time()-t0:.2f}",
           "X-Sample-Rate": str(SR), "X-Lang": dominant,
           "X-Segments": ",".join(l for l, _ in segs) if segs else used}
    if fmt == "pcm16":
        return Response(content=(np.clip(a, -1, 1) * 32767).astype("<i2").tobytes(),
                        media_type="application/octet-stream", headers=hdr)
    return Response(content=_wav_bytes(a), media_type="audio/wav", headers=hdr)


@app.get("/health")
def health():
    return {"ok": not _st["error"], "engine": ENGINE, "voice": VOICE,
            "langs": _st["langs"], "exag": EXAG, "cfg": CFG, "ref": REF, "device": DEVICE,
            "ready": _st["ready"], "warm": _st["ready"], "on_demand": not TTS_PRELOAD,
            "idle_unload_s": TTS_IDLE_UNLOAD, "loads": _st.get("loads", 0),
            "unloads": _st.get("unloads", 0),
            "last_used_s_ago": (round(time.time() - _st["last_used"]) if _st["last_used"] else None),
            "error": _st["error"], "load_s": _st["load_s"],
            "cache": {"entries": len(_cache), "mb": round(_cache_bytes / 1048576, 1),
                      "hits": _stats["hits"], "misses": _stats["misses"], "busy": _stats["busy"]},
            "queue": _waiting}


@app.get("/tts")
def tts_get(text: str = Query(..., min_length=1), fmt: str = "wav", lang: str = "auto"):
    return _respond(text, fmt, lang, time.time())


@app.post("/tts")
def tts_post(req: TTSReq):
    return _respond(req.text, req.fmt, req.lang, time.time())


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info", ws="none")
