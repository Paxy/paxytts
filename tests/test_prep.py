#!/usr/bin/env python3
"""Testovi za prep_sr — redni brojevi, datumi, decimale, brojevi.

Pokretanje (na mašini gde su numpy/fastapi u venv-u):
    python3 tests/test_prep.py        (na mašini gde su numpy i fastapi)
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "tts_server", os.path.join(HERE, os.pardir, "server", "tts_server.py"))
assert spec and spec.loader
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
prep = srv.prep_sr

CASES = [
    # redni brojevi u listi — tačka NIJE kraj rečenice
    ("1. Prva stavka je obavezna.", "prvi Prva stavka je obavezna."),
    ("2. Druga stvar, 3. Treća stvar.", "drugi Druga stvar, treći Treća stvar."),
    ("11. Jedanaesta.", "jedanaesti Jedanaesta."),
    ("22. Dvadeset druga.", "dvadeset drugi Dvadeset druga."),
    ("1. Uvod u predmet. 2. Metode rada.", "prvi Uvod u predmet. drugi Metode rada."),
    ("poglavlje 3. govori o tome.", "poglavlje treći govori o tome."),
    ("1.1. Naslov", "prvi prvi Naslov"),
    ("215. Dvesta petnaesta.", "dvesta petnaesti Dvesta petnaesta."),
    ("999. Devetsto devedeset deveta.", "devetsto devedeset deveti Devetsto devedeset deveta."),
    # tačka posle broja usred rečenice ipak ostaje kraj rečenice
    ("Bilo ih je 5. Sutra idemo.", "Bilo ih je pet. Sutra idemo."),
    # datumi
    ("1. januara 2026. godine", "prvog januara dve hiljade dvadeset šeste godine"),
    ("15.03.2026.", "petnaestog trećeg dve hiljade dvadeset šeste."),
    ("U 2026. godini", "U dve hiljade dvadeset šestoj godini"),
    # brojevi, decimale, vreme, procenti — stare invarijante
    ("Cena je 1.250,00 dinara (sa PDV-om) — povoljno!", "Cena je hiljadu dvesta pedeset dinara sa pe de ve om. povoljno!"),
    ("Verzija 1.5 radi.", "Verzija jedan zarez pet radi."),
    ("U 13:45 je bilo 22 stepena.", "U trinaest i četrdeset pet je bilo dvadeset dva stepena."),
    ("Rezultat 3:2, 15% popusta.", "Rezultat tri prema dva, petnaest posto popusta."),
]


def main() -> int:
    bad = 0
    for src, want in CASES:
        got = prep(src)
        ok = got == want
        if not ok:
            bad += 1
        print(("OK   " if ok else "FAIL ") + repr(src))
        if not ok:
            print("       dobijeno: " + repr(got))
            print("       ocekivano: " + repr(want))
    print(f"\n{len(CASES) - bad}/{len(CASES)} prolazi")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())