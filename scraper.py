#!/usr/bin/env python3
"""Scraper minima 2027.

Lit data/championnats.json (épreuves, standards, périodes), interroge les toplists
World Athletics et les bilans FFA, en salle et en plein air, puis écrit
data/achievements.json (format décrit dans CLAUDE.md).

Usage : python scraper.py
"""

import json
import re
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

RACINE = Path(__file__).parent
CONFIG = RACINE / "data" / "championnats.json"
SORTIE = RACINE / "data" / "achievements.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept-Language": "fr,fr-FR;q=0.8,en;q=0.5",
}

MOIS_EN = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}

# Épreuves où les chronos manuels sont refusés (règlements EA et WA)
CHRONO_ELECTRONIQUE_OBLIGATOIRE = {"60m", "100m", "200m", "400m", "800m", "60mH", "haies", "400mH"}


# ─────────────────────────────────────────────────────────────────────────────
# Sources par épreuve
#   mode "salle"        : épreuve ou code de salle (60 m, 60 m haies, codes FFA « Salle ») :
#                         toute perf compte avec le standard salle, mention (i) ou pas
#                         (la FFA ne la met pas sur ses codes salle d'épreuves combinées)
#   mode "plein_air"    : code FFA plein air d'un concours (seuil : standard unique)
#   mode "auto"         : salle et plein air dans la même liste, la mention "(i)" tranche :
#                         standard salle si (i), sinon standard plein air (ou standard
#                         unique pour les sauts et le poids)
#   mode "plein_air_eq" : épreuve équivalente (100 m pour le 60 m…), standard plein air
#
# WA : les segments indoor / outdoor / all de l'URL renvoient la même liste (vérifié le
# 03/11/2026) → une seule liste "all" par année civile, la salle se lit à "(i)" dans le lieu.
# ─────────────────────────────────────────────────────────────────────────────
def WA(slug, mode):
    return {"src": "WA", "slug": slug, "mode": mode}


def FFA(code, mode):
    return {"src": "FFA", "code": code, "mode": mode}


def _course_identique(slug_wa, codes_ffa):
    return [WA(slug_wa, "auto")] + [FFA(c, m) for c, m in codes_ffa]


def _concours(slug_wa, code_salle, code_plein_air):
    return [WA(slug_wa, "auto"), FFA(code_salle, "salle"), FFA(code_plein_air, "plein_air")]


SOURCES = {
    "60m": {g: [WA("sprints/60-metres", "salle"), WA("sprints/100-metres", "plein_air_eq"),
                FFA(106, "salle"), FFA(110, "plein_air_eq")] for g in ("m", "f")},
    "400m":  {g: _course_identique("sprints/400-metres", [(140, "auto")]) for g in ("m", "f")},
    "800m":  {g: _course_identique("middlelong/800-metres", [(208, "auto")]) for g in ("m", "f")},
    "1500m": {g: _course_identique("middlelong/1500-metres", [(215, "auto")]) for g in ("m", "f")},
    "3000m": {g: _course_identique("middlelong/3000-metres", [(230, "auto"), (231, "salle")]) for g in ("m", "f")},
    "60mH": {
        "m": [WA("hurdles/60-metres-hurdles", "salle"), WA("hurdles/110-metres-hurdles", "plein_air_eq"),
              FFA(354, "salle"), FFA(313, "plein_air_eq")],
        "f": [WA("hurdles/60-metres-hurdles", "salle"), WA("hurdles/100-metres-hurdles", "plein_air_eq"),
              FFA(351, "salle"), FFA(310, "plein_air_eq")],
    },
    "hauteur":  {g: _concours("jumps/high-jump", 511, 501) for g in ("m", "f")},
    "perche":   {g: _concours("jumps/pole-vault", 512, 502) for g in ("m", "f")},
    "longueur": {g: _concours("jumps/long-jump", 513, 503) for g in ("m", "f")},
    "triple":   {g: _concours("jumps/triple-jump", 514, 504) for g in ("m", "f")},
    "poids": {
        "m": _concours("throws/shot-put", 657, 607),   # 7,26 kg
        "f": _concours("throws/shot-put", 654, 604),   # 4 kg
    },
    "combines": {
        # WA n'a pas de liste française des combinées en salle : la FFA s'en charge (716 / 714)
        "m": [WA("combined-events/heptathlon", "salle"), WA("combined-events/decathlon", "plein_air_eq"),
              FFA(716, "salle"), FFA(710, "plein_air_eq")],
        "f": [WA("combined-events/pentathlon", "salle"), WA("combined-events/heptathlon", "plein_air_eq"),
              FFA(714, "salle"), FFA(717, "plein_air_eq")],
    },
    # ── Épreuves des championnats en plein air (Mondiaux) ──
    "100m":  {g: _course_identique("sprints/100-metres", [(110, "auto")]) for g in ("m", "f")},
    "200m":  {g: _course_identique("sprints/200-metres", [(120, "auto")]) for g in ("m", "f")},
    "5000m": {g: _course_identique("middlelong/5000-metres", [(250, "auto")]) for g in ("m", "f")},
    "10000m": {g: _course_identique("middlelong/10000-metres", [(260, "auto")]) for g in ("m", "f")},
    "marathon": {g: _course_identique("road-running/marathon", [(295, "auto")]) for g in ("m", "f")},
    "haies": {
        "m": _course_identique("hurdles/110-metres-hurdles", [(313, "auto")]),   # 106 cm
        "f": _course_identique("hurdles/100-metres-hurdles", [(310, "auto")]),   # 84 cm
    },
    "400mH": {
        "m": _course_identique("hurdles/400-metres-hurdles", [(342, "auto")]),   # 91 cm
        "f": _course_identique("hurdles/400-metres-hurdles", [(340, "auto")]),   # 76 cm
    },
    "3000mSt": {
        "m": _course_identique("middlelong/3000-metres-steeplechase", [(430, "auto")]),
        "f": _course_identique("middlelong/3000-metres-steeplechase", [(431, "auto")]),
    },
    "disque": {
        "m": _course_identique("throws/discus-throw", [(620, "auto")]),    # 2 kg
        "f": _course_identique("throws/discus-throw", [(610, "auto")]),    # 1 kg
    },
    "marteau": {
        "m": _course_identique("throws/hammer-throw", [(637, "auto")]),    # 7,26 kg
        "f": _course_identique("throws/hammer-throw", [(634, "auto")]),    # 4 kg
    },
    "javelot": {
        "m": _course_identique("throws/javelin-throw", [(681, "auto")]),   # 800 g
        "f": _course_identique("throws/javelin-throw", [(660, "auto")]),   # 600 g
    },
    "combines_pa": {
        "m": _course_identique("combined-events/decathlon", [(710, "auto")]),
        "f": _course_identique("combined-events/heptathlon", [(717, "auto")]),
    },
    "semi_marche": {g: _course_identique("race-walks/half-marathon-race-walk", [(972, "auto")]) for g in ("m", "f")},
    "marathon_marche": {g: _course_identique("race-walks/marathon-race-walk", [(979, "auto")]) for g in ("m", "f")},
}


# ─────────────────────────────────────────────────────────────────────────────
# Parsing des performances, dates et noms
# ─────────────────────────────────────────────────────────────────────────────
def valeur(perf_wa):
    """'6.58' → 6.58 · '1:45.60' → 105.6 · '1:02:30' → 3750 · '6250' → 6250."""
    if perf_wa is None:
        return None
    try:
        total = 0.0
        for partie in str(perf_wa).split(":"):
            total = total * 60 + float(partie)
        return total
    except ValueError:
        return None


def nettoyer_perf_wa(texte):
    """Perf WA brute ('6.54', '8.17 A', '1:45.60h') → format WA propre, ou None."""
    t = re.sub(r"[^0-9:.]", "", texte.split("(")[0])
    return t if valeur(t) is not None else None


def perf_ffa_vers_wa(texte, type_epreuve):
    """Perf FFA ("6''54 (i) (RP)", "1'45''60", "7m31 (+0.0)", "6250 pts") → (perf WA, salle?, manuel?)."""
    salle = "(i)" in texte
    sans_mentions = re.sub(r"\([^)]*\)", " ", texte).strip()
    if type_epreuve == "combines":   # "4 634 pts" : espace des milliers
        chiffres = re.sub(r"\D", "", sans_mentions)
        return (chiffres or None), salle, False
    t = sans_mentions.split()[0] if sans_mentions else ""
    t = t.replace("''", '"').replace("’", "'")
    if type_epreuve == "concours":
        m = re.match(r"^(\d+)[m.,](\d{1,2})$", t)
        return (f"{int(m.group(1))}.{int(m.group(2)):02d}" if m else None), salle, False
    m = re.match(r"^(?:(\d+)h)?(?:(\d+)')?(\d+)\"(\d*)$", t)
    if not m:
        return None, salle, False
    h, mi, s, cs = m.groups()
    manuel = len(cs) == 1
    cs = f".{cs}" if cs else ""
    if h:
        return f"{int(h)}:{int(mi or 0):02d}:{int(s):02d}{cs}", salle, manuel
    if mi:
        return f"{int(mi)}:{int(s):02d}{cs}", salle, manuel
    return f"{int(s)}{cs}", salle, manuel


def date_wa(texte):
    """'28 FEB 2026' ou '27-28 FEB 2026' → date."""
    m = re.search(r"(\d{1,2})\s+([A-Z]{3})\s+(\d{4})", texte.upper())
    return date(int(m.group(3)), MOIS_EN[m.group(2)], int(m.group(1))) if m else None


def date_ffa(texte):
    """'28/02/26' → date."""
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", texte)
    if not m:
        return None
    a = int(m.group(3))
    return date(a + 2000 if a < 100 else a, int(m.group(2)), int(m.group(1)))


def sans_accents(s):
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def est_nom_de_famille(jeton):
    lettres = [c for c in jeton if c.isalpha()]
    return bool(lettres) and all(c.isupper() for c in lettres)


def nom_depuis_ffa(texte):
    """'LE CLEZIO Corentin' → 'Corentin LE CLEZIO' (les jetons en majuscules forment le NOM)."""
    jetons = texte.split()
    i = 0
    while i < len(jetons) and est_nom_de_famille(jetons[i]):
        i += 1
    return " ".join(jetons[i:] + jetons[:i]) if 0 < i < len(jetons) else texte.strip()


def cle_athlete(nom_affiche):
    """Clé de dédoublonnage : NOM + premier prénom, sans accents ni casse.
    Résiste à l'ordre des mots, aux prénoms tronqués par la FFA ('Muhammad Abdall') et aux
    traits d'union présents d'un côté seulement ('ROUDOLFF LEVISSE' / 'ROUDOLFF-LEVISSE')."""
    jetons = nom_affiche.replace("-", " ").split()
    famille = sorted(sans_accents(j).casefold() for j in jetons if est_nom_de_famille(j))
    prenoms = [sans_accents(j).casefold() for j in jetons if not est_nom_de_famille(j)]
    if not famille:   # nom sans majuscules distinctives : repli sur tous les jetons triés
        return "|".join(sorted(sans_accents(j).casefold() for j in jetons))
    return "|".join(famille) + "#" + (prenoms[0] if prenoms else "")


def lieu_wa(texte):
    """'Stadium Jean-Pellez, Aubière (FRA) (i)' → 'Aubière (FRA)' ;
    'Track, Lexington, KY (USA)' → 'Lexington, KY (USA)'."""
    parties = [x.strip() for x in texte.replace("(i)", "").split(",")]
    if len(parties) >= 3 and re.match(r"^[A-Z]{2} \(", parties[-1]):
        return f"{parties[-2]}, {parties[-1]}"
    return parties[-1]


# ─────────────────────────────────────────────────────────────────────────────
# Récupération des données
# ─────────────────────────────────────────────────────────────────────────────
def passe_seuil(v, seuil, type_epreuve):
    return v <= seuil if type_epreuve == "course" else v >= seuil


def fetch_wa(slug, genre, annee, seuil_large, type_epreuve, pages_max=10):
    """Toplist WA d'une année civile : France, salle + plein air, toutes les perfs (pas
    seulement la meilleure par athlète). Pages de 100 lignes : on les enchaîne et on
    s'arrête dès qu'une perf ne passe plus le seuil (liste triée par valeur)."""
    resultats = []
    for page in range(1, pages_max + 1):
        lignes, fini = _page_wa(slug, genre, annee, page, seuil_large, type_epreuve)
        resultats += lignes
        if fini:
            break
    return resultats


def _page_wa(slug, genre, annee, page, seuil_large, type_epreuve):
    """Lit une page de toplist WA. Retourne (perfs, fini) ; fini = rien d'utile après."""
    sexe = "women" if genre == "f" else "men"
    url = (f"https://worldathletics.org/records/toplists/{slug}/all/{sexe}/senior/{annee}"
           "?regionType=countries&region=fra&timing=electronic&windReading=regular"
           f"&page={page}&bestResultsOnly=false&maxResultsByCountry=all")
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    # Depuis la refonte du site WA (décembre 2026), ces adresses redirigent vers
    # /en/stats/top-lists, dont les données arrivent en JavaScript : on le signale comme
    # une erreur (le garde-fou garde alors les données précédentes) plutôt qu'une liste vide.
    if "/records/toplists/" not in r.url:
        raise RuntimeError(f"toplist WA indisponible (redirigée vers {r.url.split('?')[0]})")
    soup = BeautifulSoup(r.content, "html.parser")
    table = soup.find("table", {"class": "records-table"})
    if not table or not table.find("tbody"):
        return [], True
    entetes = [th.get_text(strip=True).lower() for th in table.find("thead").find_all("th")]
    col = {nom: entetes.index(nom) for nom in ("mark", "competitor", "dob", "venue", "date") if nom in entetes}

    resultats = []
    lignes = table.find("tbody").find_all("tr")
    for ligne in lignes:
        cells = ligne.find_all("td")
        if len(cells) <= max(col.values()):
            continue
        lieu_brut = cells[col["venue"]].get_text(" ", strip=True)
        perf = nettoyer_perf_wa(cells[col["mark"]].get_text(strip=True))
        v = valeur(perf)
        if v is None:
            continue
        if not passe_seuil(v, seuil_large, type_epreuve):
            return resultats, True
        dob = re.search(r"(19|20)\d{2}", cells[col["dob"]].get_text()) if "dob" in col else None
        resultats.append({
            "nom": " ".join(cells[col["competitor"]].get_text(" ", strip=True).split()),
            "perf": perf,
            "valeur": v,
            "date": date_wa(cells[col["date"]].get_text(strip=True)),
            "lieu": lieu_wa(lieu_brut),
            "naissance": int(dob.group(0)) if dob else None,
            "source": "WA",
            "salle": "(i)" in lieu_brut,
            "manuel": False,
        })
    return resultats, len(lignes) < 100


def fetch_ffa(code, genre, annee, seuil_large, type_epreuve):
    """Bilans FFA (Français uniquement, vent régulier). Même logique d'arrêt anticipé.
    Attention : la FFA ne donne que la meilleure perf de la saison par athlète."""
    url = ("https://www.athle.fr/bases/liste.aspx?frmpostback=true&frmbase=bilans&frmmode=1&frmespace=0"
           f"&frmannee={annee}&frmepreuve={code}&frmsexe={'F' if genre == 'f' else 'M'}"
           "&frmcategorie=&frmdepartement=&frmligue=&frmnationalite=1&frmvent=VR&frmamaxi=")
    r = requests.get(url, headers=HEADERS, timeout=40)
    r.raise_for_status()
    table = BeautifulSoup(r.content, "html.parser").find("table", {"id": "ctnBilans"})
    if not table:
        return []

    resultats = []
    for ligne in table.find_all("tr"):
        if "detail-row" in (ligne.get("class") or []):
            continue
        cells = ligne.find_all("td")
        if len(cells) < 9:
            continue
        perf, salle, manuel = perf_ffa_vers_wa(cells[1].get_text(" ", strip=True), type_epreuve)
        v = valeur(perf)
        if v is None:
            continue
        if not passe_seuil(v, seuil_large, type_epreuve):
            break
        # Le nom est le premier texte de la cellule : la FFA y ajoute parfois (affichage
        # mobile, balise mal fermée) club, ligue et département, avec un lien sur la ligue.
        # Prendre le premier lien donnait des « athlètes » nommés I-F, G-E, N-A…
        nom = next((t.strip() for t in cells[2].find_all(string=True) if t.strip()), "")
        naissance = re.search(r"/\s*(\d{2})", cells[6].get_text())
        aa = int(naissance.group(1)) if naissance else None
        resultats.append({
            "nom": nom_depuis_ffa(" ".join(nom.split())),
            "perf": perf,
            "valeur": v,
            "date": date_ffa(cells[7].get_text(strip=True)),
            "lieu": cells[8].get_text(" ", strip=True),
            "naissance": (2000 + aa if aa <= 30 else 1900 + aa) if aa is not None else None,
            "source": "FFA",
            "salle": salle,
            "manuel": manuel,
        })
    return resultats


# ─────────────────────────────────────────────────────────────────────────────
# Critères (minima EA / WA / FFA…) : seuils et périodes lus dans championnats.json
# ─────────────────────────────────────────────────────────────────────────────
# achievements.json : athlètes avec un bloc par critère réalisé. Version 3 (16/12/2026) :
# repart de zéro pour purger les noms erronés (codes de ligue FFA pris pour des noms).
VERSION_SORTIE = 3


def periode_critere(critere, ep):
    """(début, fin) du critère pour cette épreuve, ou None s'il ne s'y applique pas."""
    periodes = critere["periodes"]
    groupe = ep.get("groupe")
    p = periodes[groupe] if groupe in periodes else periodes.get("defaut")
    return (date.fromisoformat(p[0]), date.fromisoformat(p[1])) if p else None


def seuils_critere(standard, critere, mode):
    """(seuil salle, seuil plein air) du critère pour une source ; None = non applicable.
    Le plein air prend le standard '<seuil>_plein_air' s'il existe, sinon le standard unique
    (sauts, poids, championnats en plein air)."""
    base = standard.get(critere["seuil"])
    equivalent = (standard.get(critere["seuil"] + "_plein_air") or {}).get("valeur")
    if mode == "plein_air_eq":
        return None, valeur(equivalent) if equivalent else None
    if base is None:
        return None, None
    salle, plein_air = valeur(base), valeur(equivalent or base)
    conditions = critere.get("conditions")
    if conditions:
        salle = salle if "salle" in conditions else None
        plein_air = plein_air if "plein_air" in conditions else None
    return salle, plein_air


def annees_a_lire(champ, ep):
    """Années de bilans à lire pour couvrir toutes les périodes des critères de l'épreuve.
    WA : année civile ; FFA : année de saison (la liste 2026 commence dès septembre 2025),
    couverte aussi puisqu'on lit chaque année de la période."""
    periodes = [p for c in champ["criteres"] if (p := periode_critere(c, ep))]
    if not periodes:
        return []
    return list(range(min(p[0].year for p in periodes), max(p[1].year for p in periodes) + 1))


def cle_source(src):
    return (src["src"], src.get("slug") or src.get("code"))


def planifier(config):
    """Regroupe les besoins de tous les championnats : chaque liste WA/FFA (source, genre,
    année) n'est lue qu'une fois, avec le seuil le plus permissif de ses utilisations."""
    lectures = {}
    for champ in config["championnats"]:
        for ep in champ["epreuves"]:
            for genre in ("m", "f"):
                if not ep.get(genre) or ep["id"] not in SOURCES:
                    continue
                for src in SOURCES[ep["id"]][genre]:
                    seuils = [s for c in champ["criteres"] if periode_critere(c, ep)
                              for s in seuils_critere(ep[genre], c, src["mode"]) if s is not None]
                    if not seuils:
                        continue
                    for annee in annees_a_lire(champ, ep):
                        cle = (cle_source(src), genre, annee)
                        lecture = lectures.setdefault(cle, {"src": src, "genre": genre, "annee": annee,
                                                            "type": ep["type"], "seuils": [], "usages": []})
                        lecture["seuils"] += seuils
                        lecture["usages"].append((champ, ep, src))
    return list(lectures.values())


def executer(lecture):
    src, genre, annee, type_epreuve = lecture["src"], lecture["genre"], lecture["annee"], lecture["type"]
    # Seuil le plus permissif pour l'arrêt anticipé, le tri fin se fait ensuite
    large = max(lecture["seuils"]) if type_epreuve == "course" else min(lecture["seuils"])
    try:
        if src["src"] == "WA":
            lignes = fetch_wa(src["slug"], genre, annee, large, type_epreuve)
        else:
            lignes = fetch_ffa(src["code"], genre, annee, large, type_epreuve)
        return lecture, lignes, None
    except Exception as e:  # réseau, HTTP, page inattendue
        return lecture, [], f"{type(e).__name__}: {e}"


def qualifiant(ligne, champ, ep, genre, src, critere):
    """La perf remplit-elle ce critère ? Seuil, période, chrono électronique, âge."""
    periode = periode_critere(critere, ep)
    if not periode:
        return None
    mode = src["mode"]
    # La mention (i) n'est fiable que dans les listes mixtes (mode auto) : les codes FFA
    # « Salle » des combinées ne l'ont jamais, et un 60 m couru dehors reste un 60 m.
    if mode == "plein_air_eq" and ligne["salle"]:
        return None   # ex. 100 m couru en salle : ce n'est pas l'équivalence prévue
    if mode == "auto":
        condition = "salle" if ligne["salle"] else "plein_air"
    else:
        condition = "salle" if mode == "salle" else "plein_air"
    s_salle, s_plein_air = seuils_critere(ep[genre], critere, mode)
    seuil = s_salle if condition == "salle" else s_plein_air
    if seuil is None or not passe_seuil(ligne["valeur"], seuil, ep["type"]):
        return None
    if not ligne["date"] or not (periode[0] <= ligne["date"] <= periode[1]):
        return None
    if ligne["manuel"] and ep["id"] in CHRONO_ELECTRONIQUE_OBLIGATOIRE:
        return None
    naissance_max = champ.get("naissance_max_epreuves", {}).get(f"{ep['id']}:{genre}", champ.get("naissance_max"))
    if ligne["naissance"] and naissance_max and ligne["naissance"] > naissance_max:
        return None
    return {
        "nom": ligne["nom"],
        "perf": ligne["perf"],
        "valeur": ligne["valeur"],
        "date": ligne["date"].isoformat(),
        "lieu": ligne["lieu"],
        "source": ligne["source"],
        "condition": condition,
        "epreuve_realisee": ep[genre][critere["seuil"] + "_plein_air"]["epreuve"] if mode == "plein_air_eq" else None,
    }


def meilleure(a, b, type_epreuve):
    """Entre deux perfs d'un même athlète pour un même critère : aux concours (même
    standard salle et plein air), la meilleure valeur ; sinon la salle prime (c'est
    l'épreuve du championnat en salle), puis la meilleure valeur, puis WA à égalité."""
    if type_epreuve == "concours" and abs(a["valeur"] - b["valeur"]) > 1e-9:
        return a if a["valeur"] > b["valeur"] else b
    if a["condition"] != b["condition"]:
        return a if a["condition"] == "salle" else b
    if a["epreuve_realisee"] == b["epreuve_realisee"] and abs(a["valeur"] - b["valeur"]) > 1e-9:
        meilleur_a = a["valeur"] < b["valeur"] if type_epreuve == "course" else a["valeur"] > b["valeur"]
        return a if meilleur_a else b
    if a["source"] != b["source"]:
        return a if a["source"] == "WA" else b
    return a


def trier(athletes, champ, type_epreuve):
    """Ordre d'affichage : critère principal d'abord (puis les suivants), salle avant plein
    air pour les courses et combinées, puis la perf."""
    rang = {c["id"]: i for i, c in enumerate(champ["criteres"])}
    sens = 1 if type_epreuve == "course" else -1

    def cle(a):
        cid = min(a["criteres"], key=lambda c: rang.get(c, 99))
        perf = a["criteres"][cid]
        return (rang.get(cid, 99), type_epreuve != "concours" and perf["condition"] != "salle",
                sens * (valeur(perf["perf"]) or 0))
    return sorted(athletes, key=cle)


def main():
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    ancien = json.loads(SORTIE.read_text(encoding="utf-8")) if SORTIE.exists() else {}
    if ancien.get("version") != VERSION_SORTIE:
        ancien = {}   # ancien format : pas de reprise possible par le garde-fou
    sortie = {"version": VERSION_SORTIE, "maj": datetime.now().astimezone().isoformat(timespec="minutes"),
              "championnats": {}}
    erreurs, avertissements, nouveaux = [], [], []

    lectures = planifier(config)
    print(f"▶ {len(lectures)} listes WA/FFA à lire pour {len(config['championnats'])} championnat(s)")
    with ThreadPoolExecutor(max_workers=6) as pool:
        reponses = list(pool.map(executer, lectures))

    par_champ = {c["id"]: {} for c in config["championnats"]}   # champ → (genre, épreuve) → clé → athlète
    en_echec = {c["id"]: set() for c in config["championnats"]}
    for lecture, lignes, erreur in reponses:
        genre = lecture["genre"]
        if erreur:
            (source, ref) = cle_source(lecture["src"])
            erreurs.append(f"{genre} {source} {ref} {lecture['annee']} → {erreur}")
            for champ, ep, _ in lecture["usages"]:
                en_echec[champ["id"]].add((genre, ep["id"]))
            continue
        for champ, ep, src in lecture["usages"]:
            athletes = par_champ[champ["id"]].setdefault((genre, ep["id"]), {})
            for ligne in lignes:
                for critere in champ["criteres"]:
                    q = qualifiant(ligne, champ, ep, genre, src, critere)
                    if not q:
                        continue
                    cle = cle_athlete(q["nom"])
                    athlete = athletes.setdefault(cle, {"nom": q["nom"], "criteres": {}})
                    if q["source"] == "WA":
                        athlete["nom"] = q["nom"]   # WA : prénoms complets (la FFA les tronque)
                    deja = athlete["criteres"].get(critere["id"])
                    athlete["criteres"][critere["id"]] = meilleure(deja, q, ep["type"]) if deja else q

    for champ in config["championnats"]:
        par_epreuve = par_champ[champ["id"]]
        # Garde-fous : on réintègre les athlètes du run précédent pour une épreuve si une
        # source a échoué, ou si l'épreuve tombe à zéro qualifié alors qu'elle en avait.
        # Les périodes sont fixes : un qualifié ne perd pas son minima, une chute à zéro
        # vient d'une source qui a mal répondu (ex. WA en maintenance le matin).
        # Pour retirer volontairement un athlète (faux positif corrigé), éditer achievements.json.
        precedent = ancien.get("championnats", {}).get(champ["id"], {})
        tombees_a_zero = {(g, id_ep) for g in ("m", "f") for id_ep, liste in precedent.get(g, {}).items()
                          if liste and not par_epreuve.get((g, id_ep))}
        for genre, id_ep in sorted(tombees_a_zero - en_echec[champ["id"]]):
            avertissements.append(f"{champ['id']} {genre} {id_ep} : 0 qualifié au lieu de "
                                  f"{len(precedent[genre][id_ep])}, données précédentes conservées")
        for genre, id_ep in en_echec[champ["id"]] | tombees_a_zero:
            athletes = par_epreuve.setdefault((genre, id_ep), {})
            for a in precedent.get(genre, {}).get(id_ep, []):
                athletes.setdefault(cle_athlete(a["nom"]), a)

        types = {ep["id"]: ep["type"] for ep in champ["epreuves"]}
        courts = {c["id"]: c["court"] for c in champ["criteres"]}
        resultat = {"m": {}, "f": {}}
        print(f"\n▶ {champ['nom']} {champ['ville']}")
        for (genre, id_ep), athletes in sorted(par_epreuve.items()):
            if not athletes:
                continue
            liste = [{"nom": a["nom"], "criteres": {cid: {k: v for k, v in perf.items() if k not in ("nom", "valeur")}
                                                    for cid, perf in a["criteres"].items()}}
                     for a in trier(athletes.values(), champ, types[id_ep])]
            resultat[genre][id_ep] = liste
            print(f"  {genre.upper()} {id_ep:<15} {len(liste)} athlète(s) : " + ", ".join(
                f"{a['nom']} [" + " / ".join(f"{courts.get(cid, cid)} {p['perf']}" for cid, p in a["criteres"].items()) + "]"
                for a in liste))
            deja = {(cle_athlete(a["nom"]), cid) for a in precedent.get(genre, {}).get(id_ep, []) for cid in a["criteres"]}
            nouveaux += [f"{a['nom']} ({champ['ville']}, {id_ep} {'H' if genre == 'm' else 'F'}, {courts.get(cid, cid)} {p['perf']})"
                         for a in liste for cid, p in a["criteres"].items()
                         if (cle_athlete(a["nom"]), cid) not in deja]
        sortie["championnats"][champ["id"]] = resultat

    SORTIE.write_text(json.dumps(sortie, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"\n✅ {SORTIE.relative_to(RACINE)} écrit ({sortie['maj']})")
    print(f"🆕 Nouveaux minima : {', '.join(nouveaux)}" if nouveaux else "🆕 Aucun nouveau minima")
    for a in avertissements:
        print(f"⚠️ {a}")
    if erreurs:
        print(f"⚠️ {len(erreurs)} requête(s) en échec (données précédentes conservées pour ces épreuves) :")
        # Une même panne (ex. site WA indisponible) touche des dizaines de listes : on regroupe
        par_cause = {}
        for e in erreurs:
            source, cause = e.split(" ", 2)[1], e.split(" → ", 1)[-1]
            par_cause.setdefault((source, cause), []).append(e.split(" → ", 1)[0])
        for (source, cause), listes in par_cause.items():
            print(f"   {source} ×{len(listes)} : {cause}" if len(listes) > 3 else "\n".join(f"   {l} → {cause}" for l in listes))
    return 0


if __name__ == "__main__":
    sys.exit(main())


