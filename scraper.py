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
import threading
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
#   mode "salle"        : liste de salle (WA « short track », 60 m, codes FFA « Salle ») :
#                         toute perf compte avec le standard salle, mention (i) ou pas
#                         (la FFA ne la met pas sur ses codes salle d'épreuves combinées)
#   mode "plein_air"    : code FFA plein air d'un concours (seuil : standard unique)
#   mode "auto"         : salle et plein air dans la même liste, la mention "(i)" tranche :
#                         standard salle si (i), sinon standard plein air (ou standard
#                         unique pour les sauts et le poids)
#   mode "plein_air_eq" : épreuve équivalente (100 m pour le 60 m…), standard plein air
#
# WA (site refondu en décembre 2026) : une discipline = un identifiant, hommes et femmes
# séparés. Les courses du 200 m au 3 000 m ont une liste plein air (qui contient aussi
# quelques perfs (i) de pistes surdimensionnées) et une liste « short track » ; les sauts et
# le poids ont une seule liste mixte. Identifiants vérifiés le 16/12/2026 sur les bilans
# français 2026. Le 60 m haies senior n'existe plus sur le nouveau site WA (seules les
# versions jeunes y sont) : pour lui, la FFA et les équivalences 110 / 100 m haies.
# ─────────────────────────────────────────────────────────────────────────────
def WA(discipline, mode):
    return {"src": "WA", "discipline": discipline, "mode": mode}


def WA_NOM(nom, mode):
    """Discipline WA désignée par son nom, cherchée à chaque run (voir resoudre_sources_wa)."""
    return {"src": "WA", "nom": nom, "mode": mode}


def FFA(code, mode):
    return {"src": "FFA", "code": code, "mode": mode}


def _par_genre(m, f):
    return {"m": m, "f": f}


def _course(wa_plein_air, wa_salle, codes_ffa):
    """Course avec une liste WA plein air (mode auto), une liste salle éventuelle, et la FFA."""
    sources = [WA(wa_plein_air, "auto")] + ([WA(wa_salle, "salle")] if wa_salle else [])
    return sources + [FFA(c, m) for c, m in codes_ffa]


def _concours(wa_mixte, code_salle, code_plein_air):
    return [WA(wa_mixte, "auto"), FFA(code_salle, "salle"), FFA(code_plein_air, "plein_air")]


SOURCES = {
    # ── Épreuves de salle (Europe en salle) ──
    "60m": _par_genre(
        [WA(10229683, "salle"), WA(10229630, "plein_air_eq"), FFA(106, "salle"), FFA(110, "plein_air_eq")],
        [WA(10229684, "salle"), WA(10229509, "plein_air_eq"), FFA(106, "salle"), FFA(110, "plein_air_eq")]),
    "400m":  _par_genre(_course(10229631, 10229554, [(140, "auto")]), _course(10229511, 10229577, [(140, "auto")])),
    "800m":  _par_genre(_course(10229501, 10229556, [(208, "auto")]), _course(10229512, 10229579, [(208, "auto")])),
    "1500m": _par_genre(_course(10229502, 10229558, [(215, "auto")]), _course(10229513, 10229581, [(215, "auto")])),
    "3000m": _par_genre(_course(10229607, 10229560, [(230, "auto"), (231, "salle")]),
                        _course(10229519, 10229584, [(230, "auto"), (231, "salle")])),
    "60mH": _par_genre(
        [WA_NOM("Men's 60 metres hurdles", "salle"), WA(10229611, "plein_air_eq"),
         FFA(354, "salle"), FFA(313, "plein_air_eq")],    # 106,7 cm
        [WA_NOM("Women's 60 metres hurdles", "salle"), WA(10229522, "plein_air_eq"),
         FFA(351, "salle"), FFA(310, "plein_air_eq")]),   # 84 cm
    "hauteur":  _par_genre(_concours(10229615, 511, 501), _concours(10229526, 511, 501)),
    "perche":   _par_genre(_concours(10229616, 512, 502), _concours(10229527, 512, 502)),
    "longueur": _par_genre(_concours(10229617, 513, 503), _concours(10229528, 513, 503)),
    "triple":   _par_genre(_concours(10229618, 514, 504), _concours(10229529, 514, 504)),
    "poids":    _par_genre(_concours(10229619, 657, 607),     # 7,26 kg
                           _concours(10229530, 654, 604)),    # 4 kg
    "combines": _par_genre(
        [WA(10229571, "salle"), WA(10229629, "plein_air_eq"), FFA(716, "salle"), FFA(710, "plein_air_eq")],   # hepta salle / déca
        [WA(10229595, "salle"), WA(10229536, "plein_air_eq"), FFA(714, "salle"), FFA(717, "plein_air_eq")]),  # penta salle / hepta
    # ── Épreuves des championnats en plein air (Mondiaux) ──
    "100m":  _par_genre(_course(10229630, None, [(110, "auto")]), _course(10229509, None, [(110, "auto")])),
    "200m":  _par_genre(_course(10229605, None, [(120, "auto")]), _course(10229510, None, [(120, "auto")])),
    "5000m": _par_genre(_course(10229609, None, [(250, "auto")]), _course(10229514, None, [(250, "auto")])),
    "10000m": _par_genre(_course(10229610, None, [(260, "auto")]), _course(10229521, None, [(260, "auto")])),
    "marathon": _par_genre(_course(10229634, None, [(295, "auto")]), _course(10229534, None, [(295, "auto")])),
    "haies":   _par_genre(_course(10229611, None, [(313, "auto")]),     # 110 m haies, 106,7 cm
                          _course(10229522, None, [(310, "auto")])),    # 100 m haies, 84 cm
    "400mH":   _par_genre(_course(10229612, None, [(342, "auto")]), _course(10229523, None, [(340, "auto")])),
    "3000mSt": _par_genre(_course(10229614, None, [(430, "auto")]), _course(10229524, None, [(431, "auto")])),
    "disque":  _par_genre(_course(10229620, None, [(620, "auto")]),     # 2 kg
                          _course(10229531, None, [(610, "auto")])),    # 1 kg
    "marteau": _par_genre(_course(10229621, None, [(637, "auto")]),     # 7,26 kg
                          _course(10229532, None, [(634, "auto")])),    # 4 kg
    "javelot": _par_genre(_course(10229636, None, [(681, "auto")]),     # 800 g
                          _course(10229533, None, [(660, "auto")])),    # 600 g
    "combines_pa": _par_genre(_course(10229629, None, [(710, "auto")]),   # décathlon
                              _course(10229536, None, [(717, "auto")])),  # heptathlon
    "semi_marche": _par_genre(_course(10230472, None, [(972, "auto")]), _course(10230473, None, [(972, "auto")])),
    "marathon_marche": _par_genre(_course(10230474, None, [(979, "auto")]), _course(10230475, None, [(979, "auto")])),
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


# World Athletics : depuis la refonte de décembre 2026, les toplists de
# https://www.worldathletics.org/en/stats/top-lists sont chargées par une « server action »
# Next.js (POST avec l'en-tête next-action). Ce n'est pas une API publique : son identifiant
# change quand WA met son site à jour, on le retrouve donc à chaque run dans les scripts de
# la page (déclaration « getTopListsData »). Utilisation validée par l'utilisateur le 16/12/2026.
WA_PAGE = "https://www.worldathletics.org/en/stats/top-lists"
# id : identifiant de l'action ; renouvele : déjà recherché à nouveau pendant ce run ;
# panne : raison si WA est inutilisable (coupe-circuit : on n'insiste pas, la FFA prend le
# relais et le garde-fou conserve les données précédentes) ; html : page, pour la table
# des disciplines.
_etat_wa = {"id": None, "renouvele": False, "panne": None, "html": None}
_verrou_wa = threading.Lock()


def _panne_wa(raison):
    _etat_wa["panne"] = _etat_wa["panne"] or raison
    raise RuntimeError(_etat_wa["panne"])


def _get_wa(url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=25)
    except requests.RequestException as e:
        _panne_wa(f"site WA injoignable ({type(e).__name__})")
    if r.status_code in (403, 429, 503):
        _panne_wa(f"site WA refuse les requêtes (HTTP {r.status_code})")
    r.raise_for_status()
    r.encoding = "utf-8"
    return r.text


def page_wa():
    """HTML de la page des bilans (scripts et table des disciplines), lu une fois par run."""
    with _verrou_wa:
        if _etat_wa["panne"]:
            raise RuntimeError(_etat_wa["panne"])
        if _etat_wa["html"] is None:
            _etat_wa["html"] = _get_wa(WA_PAGE)
        return _etat_wa["html"]


def action_wa(renouveler=False):
    """Identifiant de l'action getTopListsData, cherché dans les scripts de la page.
    Recherché à nouveau au plus une fois par run si une réponse est inattendue."""
    html = page_wa()
    with _verrou_wa:
        if _etat_wa["panne"]:
            raise RuntimeError(_etat_wa["panne"])
        if _etat_wa["id"] and not (renouveler and not _etat_wa["renouvele"]):
            return _etat_wa["id"]
        if renouveler:
            _etat_wa["renouvele"] = True
            html = _etat_wa["html"] = _get_wa(WA_PAGE)
        for script in sorted(set(re.findall(r"/en/_next/static/chunks/[\w\-]+\.js", html))):
            js = _get_wa("https://www.worldathletics.org" + script)
            m = re.search(r'createServerReference\)\("([0-9a-f]{40,})"[^;]{0,200}?"getTopListsData"', js)
            if m:
                _etat_wa["id"] = m.group(1)
                return _etat_wa["id"]
        _panne_wa("action getTopListsData introuvable dans les scripts du site WA")


def disciplines_wa():
    """Table des disciplines du site WA : nom (« Men's 60 metres hurdles ») → identifiants."""
    table = {}
    for ident, nom in re.findall(r'"disc-(\d+)":\{"standard":"([^"]+)"', page_wa().replace('\\"', '"')):
        table.setdefault(nom, []).append(ident)
    return table


def _appel_wa(discipline, annee, page, renouveler=False):
    """Une page (100 perfs) de la toplist d'une discipline : France, toutes les perfs."""
    if _etat_wa["panne"]:
        raise RuntimeError(_etat_wa["panne"])
    corps = [{"mode": "season", "season": str(annee), "disciplineId": str(discipline),
              "areaScope": "federation", "regionCode": "FRA", "ageCategory": "senior",
              "timing": "automatic", "windReading": "regular", "bestResultsOnly": False,
              "limitByCountry": "all", "page": page, "pageSize": 100, "startDate": "", "endDate": ""}]
    entetes = {**HEADERS, "Accept": "text/x-component", "Content-Type": "text/plain;charset=UTF-8",
               "next-action": action_wa(renouveler)}
    try:
        r = requests.post(WA_PAGE, headers=entetes, data=json.dumps(corps), timeout=25)
    except requests.RequestException as e:
        _panne_wa(f"site WA injoignable ({type(e).__name__})")
    if r.status_code in (403, 429, 503):
        _panne_wa(f"site WA refuse les requêtes (HTTP {r.status_code})")
    r.encoding = "utf-8"
    m = re.search(r"(?:^|\n)1:", r.text) if r.ok else None
    if not m:
        if not renouveler and not _etat_wa["renouvele"]:   # identifiant périmé (site mis à jour)
            return _appel_wa(discipline, annee, page, renouveler=True)
        _panne_wa(f"réponse WA inattendue (HTTP {r.status_code})")
    # Format « React Server Components » : la ligne « 1: » porte le JSON des résultats ;
    # strict=False tolère les retours à la ligne bruts dans certains textes.
    donnees, _ = json.JSONDecoder(strict=False).raw_decode(r.text, m.end())
    return donnees or {}   # null : discipline sans données (ex. 60 m haies senior, déc. 2026)


def resoudre_sources_wa(annee_test=2026):
    """Remplace les sources WA désignées par leur nom (WA_NOM) par un identifiant qui
    renvoie des données. Sert aux disciplines absentes du nouveau site WA (60 m haies
    senior, décembre 2026) : dès que WA les remet en ligne, elles sont utilisées sans
    toucher au code, et le run le signale. Retourne les messages à afficher."""
    messages = []
    noms = {src["nom"] for par_genre in SOURCES.values() for liste in par_genre.values()
            for src in liste if src.get("nom")}
    trouves = {}
    if noms:
        try:
            table = disciplines_wa()
            for nom in sorted(noms):
                for ident in table.get(nom, []):
                    donnees = _appel_wa(ident, annee_test, 1)
                    if (donnees.get("data") or {}).get("results"):
                        trouves[nom] = ident
                        break
        except RuntimeError as e:
            messages.append(f"⚠️ Disciplines WA à rechercher non vérifiées : {e}")
    for nom in sorted(noms):
        if nom in trouves:
            messages.append(f"🆕 WA : « {nom} » est disponible (identifiant {trouves[nom]}), utilisé automatiquement. "
                            "Penser à le fixer dans SOURCES.")
        elif not any(m.startswith("⚠️ Disciplines WA") for m in messages):
            messages.append(f"ℹ️ WA : « {nom} » toujours absent du site, FFA et équivalences seulement.")
    for par_genre in SOURCES.values():
        for genre, liste in par_genre.items():
            par_genre[genre] = [WA(trouves[src["nom"]], src["mode"]) if src.get("nom") in trouves else src
                                for src in liste if not (src.get("nom") and src["nom"] not in trouves)]
    return messages


def fetch_wa(discipline, genre, annee, seuil_large, type_epreuve, pages_max=30):
    """Toplist WA d'une année civile (France, toutes les perfs et pas seulement la
    meilleure par athlète), triée par valeur : on enchaîne les pages de 100 et on s'arrête
    dès qu'une perf ne passe plus le seuil."""
    resultats = []
    for page in range(1, pages_max + 1):
        donnees = _appel_wa(discipline, annee, page)
        lignes = (donnees.get("data") or {}).get("results") or []
        for ligne in lignes:
            perf = nettoyer_perf_wa(str(ligne.get("result", "")))
            v = valeur(perf)
            if v is None:
                continue
            if not passe_seuil(v, seuil_large, type_epreuve):
                return resultats
            athlete = ligne.get("athlete") or {}
            lieu_brut = ligne.get("venue") or ""
            naissance = (athlete.get("ISOBirthDate") or "")[:4]
            resultats.append({
                "nom": " ".join(str(athlete.get("name", "")).split()),
                "perf": perf,
                "valeur": v,
                "date": date.fromisoformat(ligne["ISODate"]) if ligne.get("ISODate") else None,
                "lieu": lieu_wa(lieu_brut),
                "naissance": int(naissance) if naissance.isdigit() else None,
                "source": "WA",
                "salle": "(i)" in lieu_brut,
                "manuel": False,
            })
        pagination = donnees.get("pagination") or {}
        if not lignes or page >= (pagination.get("totalPages") or 0):
            break
    return resultats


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
    return (src["src"], src.get("discipline") or src.get("code"))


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
            lignes = fetch_wa(src["discipline"], genre, annee, large, type_epreuve)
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

    messages_wa = resoudre_sources_wa()
    for m in messages_wa:
        print(m)
    lectures = planifier(config)
    print(f"▶ {len(lectures)} listes WA/FFA à lire pour {len(config['championnats'])} championnat(s)")
    with ThreadPoolExecutor(max_workers=6) as pool:
        reponses = list(pool.map(executer, lectures))

    # Athlètes à ne jamais afficher (suspension…), quelle que soit la source
    exclus = {cle_athlete(a["nom"]) for a in config.get("athletes_exclus", [])}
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
                    if cle in exclus:
                        continue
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


