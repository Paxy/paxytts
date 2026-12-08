#!/usr/bin/env python3
"""Testovi za prep_sr — pismenost izgovora: redni brojevi (rod), datumi, skraćenice, jedinice,
rasponi, rimski brojevi, vreme, minus, decimale.

Pokretanje (na mašini gde su numpy/fastapi u venv-u):
    /opt/paxytts/cb/venv/bin/python test_prep.py
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("tts_server", os.path.join(HERE, os.pardir, "server", "tts_server.py"))
assert spec and spec.loader
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
prep = srv.prep_sr

CASES = [
    # --- redni brojevi u listi: tačka NIJE kraj rečenice, rod se slaže sa imenicom ---
    ("1. Prva stavka je obavezna.", "prva Prva stavka je obavezna."),
    ("1. Uvod u predmet.", "prvi Uvod u predmet."),
    ("2. Pitanja i odgovori.", "druga Pitanja i odgovori."),
    ("3. Korak je jasan.", "treći Korak je jasan."),
    ("1. poglavlje govori o tome.", "prvo poglavlje govori o tome."),
    ("2. mesto na tabeli.", "drugo mesto na tabeli."),
    ("3. stavke su opcione.", "treće stavke su opcione."),
    ("11. Jedanaesta.", "jedanaesta Jedanaesta."),
    ("22. Dvadeset druga.", "dvadeset druga Dvadeset druga."),
    ("1. Uvod. 2. Metode rada.", "prvi Uvod. druge Metode rada."),
    ("poglavlje 3. govori o tome.", "poglavlje treći govori o tome."),
    ("1.1. Naslov", "prvi prvi Naslov"),
    ("215. Dvesta petnaesta stavka.", "dvesta petnaesta Dvesta petnaesta stavka."),
    # --- tačka posle broja usred rečenice ipak ostaje kraj rečenice ---
    ("Bilo ih je 5. Sutra idemo.", "Bilo ih je pet. Sutra idemo."),
    # --- datumi ---
    ("1. januara 2026. godine", "prvog januara dve hiljade dvadeset šeste godine"),
    ("15.03.2026.", "petnaestog trećeg dve hiljade dvadeset šeste."),
    ("U 2026. godini", "U dve hiljade dvadeset šestoj godini"),
    ("2026 g.", "dve hiljade dvadeset šeste godine."),
    # --- godina kao redni broj ženskog roda (2025 -> dve hiljade dvadeset peta) ---
    ("Objavljeno je 2025.", "Objavljeno je dve hiljade dvadeset peta."),
    ("Od 2020. do 2025.", "Od dve hiljade dvadesete do dve hiljade dvadeset pete."),
    ("U 2025. smo počeli.", "U dve hiljade dvadeset petoj smo počeli."),
    ("Krajem 2019. godine", "Krajem dve hiljade devetnaeste godine"),
    ("2025 godine", "dve hiljade dvadeset pete godine"),
    ("Ne 1999, nego 2001.", "Ne hiljadu devetsto devedeset devete, nego dve hiljade prve."),
    # količina u istom opsegu NIJE godina
    ("2000 evra", "dve hiljade evra"),
    ("Verzija 1.5 radi, a 2026 g. je nova.",
     "Verzija jedan zarez pet radi, a dve hiljade dvadeset šeste godine je nova."),
    ("Prešli smo 5 km. Sutra nastavljamo.", "Prešli smo pet kilometara. Sutra nastavljamo."),
    # --- „g." = godine (posle reči), a nepoznata skraćenica se čita slovo po slovo ---
    ("Prošle g. smo bili na moru.", "Prošle godine smo bili na moru."),
    ("To se desilo prošle g.", "To se desilo prošle godine."),
    ("Vidi v. 5 u priručniku.", "Vidi ve pet u priručniku."),
    ("5 g. soli", "pet grama soli"),
    ("I onda smo otišli u grad.", "I onda smo otišli u grad."),
    # --- tačka pred malim slovom nije kraj rečenice (pauza je zarez) ---
    ("Prva rečenica. druga nastavlja.", "Prva rečenica, druga nastavlja."),
    ("Prva rečenica. Druga nastavlja.", "Prva rečenica. Druga nastavlja."),
    # --- skraćenice ---
    ("npr. ovaj primer", "na primer ovaj primer"),
    ("i dr. i sl.", "i drugi i slično"),
    ("str. 5 je prazna.", "strana pet je prazna."),
    ("Prof. dr Petrović", "Profesor doktor Petrović"),
    # --- jedinice ---
    ("5 GB memorije", "pet gigabajta memorije"),
    ("1 km do cilja.", "jedan kilometar do cilja."),
    ("2,5 kg brašna", "dva zarez pet kilograma brašna"),
    ("1,5 l mleka", "jedan zarez pet litara mleka"),
    ("500 MB", "petsto megabajta"),
    ("€150", "sto pedeset evra"),
    ("3 h i 20 min", "tri sata i dvadeset minuta"),
    ("1 t tereta", "jedna tona tereta"),
    # --- rasponi, množenje, rimski brojevi ---
    ("5-10 dana", "pet do deset dana"),
    ("3x4 metra", "tri puta četiri metra"),
    ("XXI vek", "dvadeset prvi vek"),
    ("II svetski rat", "drugi svetski rat"),
    ("I onda smo otišli.", "I onda smo otišli."),
    # --- vreme, minus, decimale ---
    ("u 13.45 smo krenuli", "u trinaest i četrdeset pet smo krenuli"),
    ("-5°C napolju", "minus pet stepeni Celzijusa napolju"),
    ("Verzija 1.5 radi.", "Verzija jedan zarez pet radi."),
    # --- meseci u kosim padežima ("-bar" gubi a: decembar -> decembra) ---
    ("10. decembra", "desetog decembra"),
    ("Sastanak je 10. decembra 2026. godine u 13:45.",
     "Sastanak je desetog decembra dve hiljade dvadeset šeste godine u trinaest i četrdeset pet."),
    ("3. novembra 2026.", "trećeg novembra dve hiljade dvadeset šeste."),
    ("31. decembra 2026. godine", "trideset prvog decembra dve hiljade dvadeset šeste godine"),
    ("10.decembra", "desetog decembra"),
    ("5. oktobra u 9.30 h", "petog oktobra u devet i trideset"),
    ("5-10 kg", "pet do deset kilograma"),
    # vreme/rezultat ne smeju da postanu redni brojevi
    ("Utakmica je počela u 13:45.", "Utakmica je počela u trinaest i četrdeset pet."),
    # --- dvotačka, tačka-zarez i crta su pauza (zarez), ne kraj rečenice ---
    ("Na stranici piše: pogledajte detalje.", "Na stranici piše, pogledajte detalje."),
    ("Prva stvar; druga stvar.", "Prva stvar, druga stvar."),
    ("Kraj — Novi početak.", "Kraj. Novi početak."),
    # --- stare invarijante ---
    ("Cena je 1.250,00 dinara (sa PDV-om) — povoljno!",
     "Cena je hiljadu dvesta pedeset dinara sa pe de ve om, povoljno!"),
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
            print("       dobijeno:  " + repr(got))
            print("       ocekivano: " + repr(want))
    print(f"\n{len(CASES) - bad}/{len(CASES)} prolazi")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
