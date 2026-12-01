"""Règles d'affichage de l'arborescence de téléchargement : classement en dossiers,
libellés, tri et fusion des territoires. Elles sont appliquées par crawl.py et
décrites en clair dans RULES.md.

Pour ajouter, retirer ou réordonner un niveau de classement, éditer GROUP_LEVELS."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class GroupLevel:
    """Un niveau de classement des sous-ressources d'un produit (territoire, date…).

    - name, description : nom court et explication en clair de la règle.
    - key : donne (term, libellé) pour une entrée ; le term nomme le dossier.
    - reverse : tri décroissant des dossiers.
    - collapse_when_single : supprimer le niveau quand toutes les entrées ont la
      même valeur.
    - sort_key : clé de tri, appelée avec (term, present, product_id), où present
      est l'ensemble des terms du niveau. Par défaut, le term lui-même.
    """
    name: str
    description: str
    key: Callable[[dict], tuple[str, str]]
    reverse: bool
    collapse_when_single: bool
    sort_key: Callable[..., object] = lambda term, present, product_id=None: term


# Codes zone nationaux ou plus larges, triés en tête.
_NATIONAL_ZONES = {"FRA", "FXX", "FR", "EUR", "WLD"}

# Produits où « FR » est un code de bloc (LiDAR HD) et non le territoire national.
_FR_IS_BLOCK_PRODUCTS = {"LiDARHD-NUALID"}

# Régions d'outre-mer et code ISO de leur territoire, pour trier ensemble R01, GLP et
# D971. Les COM (SPM, BLM, MAF) n'ont pas de code région.
REGION_TO_ISO = {
    "R01": "GLP",           # Guadeloupe
    "R02": "MTQ",           # Martinique
    "R03": "GUF",           # Guyane
    "R04": "REU",           # La Réunion
    "R06": "MYT",           # Mayotte
}

# Noms des codes zone que l'API ne nomme pas (libellé vide ou égal au code). Seul le
# texte affiché change, au format « CODE Nom » ; le dossier garde le code.
ZONE_LABELS = {
    # DROM : normalement nommés par l'API, sauf sur certains produits.
    "D971": "Guadeloupe",
    "D972": "Martinique",
    "D973": "Guyane",
    "D974": "La Réunion",
    "D976": "Mayotte",
    # COM et collectivités, souvent non nommées par l'API.
    "D975": "Saint-Pierre-et-Miquelon",
    "D977": "Saint-Barthélemy",
    "D978": "Saint-Martin",
    "D984": "Terres australes et antarctiques françaises",
    "D986": "Wallis-et-Futuna",
    "D987": "Polynésie française",
    "D988": "Nouvelle-Calédonie",
}


def zone_label(entry: dict) -> str:
    """Libellé affiché d'une zone : celui de l'API s'il existe, sinon « CODE Nom »
    d'après ZONE_LABELS, sinon le code."""
    code = entry["zone"]
    api_label = entry["zone_label"]
    if api_label and api_label != code:
        return api_label
    name = ZONE_LABELS.get(code)
    return f"{code} {name}" if name else (api_label or code)


def unlabeled_zones(entries: list[dict]) -> list[dict]:
    """Une entrée par code zone que l'API ne nomme pas, pour que le build signale le
    fichier concerné."""
    seen: set[str] = set()
    out = []
    for e in entries:
        code, lab = e["zone"], e["zone_label"]
        if code and (not lab or lab == code) and code not in seen:
            seen.add(code)
            out.append(e)
    return out


def _is_metro_dept(term: str) -> bool:
    """Département de métropole : D001 à D095, Corse D02A et D02B comprises."""
    return (len(term) == 4 and term[0] == "D"
            and term[1:3].isdigit() and int(term[1:3]) <= 95)


def _is_region(term: str) -> bool:
    """Code région INSEE : R suivi de 2 chiffres (R11, R24, et R01 à R06 outre-mer)."""
    return len(term) == 3 and term[0] == "R" and term[1:].isdigit()


def _drom_granularity(term: str) -> int:
    """Rang d'un code d'outre-mer dans son territoire : 0 pour le code ISO (ou les
    anciens codes IGN SBA et SMA), 1 pour la région, 2 pour le département."""
    if term in REGION_TO_ISO:
        return 1
    if term in DROM_CANONICAL and term[0] == "D":
        return 2
    return 0


def _drom_territory(term: str) -> str:
    """Code ISO du territoire d'un code d'outre-mer ; un code ISO est son propre
    territoire."""
    return DROM_CANONICAL.get(term) or REGION_TO_ISO.get(term) or term


def _drom_representative(territory: str, present: set) -> str:
    """Code qui représente un territoire d'outre-mer dans le tri : le meilleur code
    présent, ISO puis région puis département. Avec GLP, R01 et D971, c'est GLP ;
    avec seulement R02 et D972, c'est R02."""
    codes = [z for z in present if _drom_territory(z) == territory] or [territory]
    return min(codes, key=lambda z: (_drom_granularity(z), z))


def zone_sort_key(term: str, present: set | None = None,
                  product_id: str | None = None) -> tuple:
    """Ordre des dossiers de territoire :
      1. national ou plus large (FRA, FXX, EUR…) ;
      2. régions de métropole, par numéro ;
      3. départements de métropole, par numéro ;
      4. outre-mer, regroupé par territoire (ISO, puis région, puis département),
         les territoires étant classés sur leur code représentant.
    `present` : les codes du même niveau ; sans lui, chaque code se représente seul."""
    national = _NATIONAL_ZONES
    if product_id in _FR_IS_BLOCK_PRODUCTS:
        national = national - {"FR"}
    if term in national:
        return (0, term)
    # Les régions d'outre-mer sont triées avec leur territoire.
    if _is_region(term) and term not in REGION_TO_ISO:
        return (1, int(term[1:]), term)
    if _is_metro_dept(term):
        return (2, int(term[1:3]), term)
    territory = _drom_territory(term)
    rep = _drom_representative(territory, present) if present else territory
    return (3, rep, _drom_granularity(term), term)


_RADIOMETRY_RE = re.compile(r"(RVB|IRC)")


def radiometry(entry: dict) -> tuple[str, str]:
    """Radiométrie d'une sous-ressource d'imagerie, lue dans son titre faute de champ
    dédié : RVB, IRC ou « Graphe de mosaïquage ». ("", "") pour les autres produits,
    ce qui replie le niveau."""
    title = entry.get("title") or ""
    m = _RADIOMETRY_RE.search(title)
    if m:
        return (m.group(1), m.group(1))
    if "GRAPHE" in title or "MOSAIQUAGE" in title:
        return ("GRAPHE", "Graphe de mosaïquage")
    return ("", "")


# Libellé affiché pour chaque code de format de l'API, qui mélange les conventions
# (« GPKG (GeoPackage) », « TIF », « jpeg », SHP et Shapefile…). Le code reste le nom
# du dossier ; un code absent garde le libellé de l'API, et le build le signale.
# Plusieurs codes peuvent partager un libellé : aucun produit n'expose deux codes
# d'un même format, donc pas de dossiers homonymes.
FORMAT_LABELS = {
    # Vecteur
    "GPKG": "GeoPackage",
    "SHP": "Shapefile",
    "Shapefile": "Shapefile",        # alias de SHP
    "FlatGeoBuf": "FlatGeoBuf",
    "FGB": "FlatGeoBuf",             # alias de FlatGeoBuf
    "GeoParquet": "GeoParquet",
    "PARQUET": "GeoParquet",         # alias de GeoParquet
    "SQL": "SQL",
    "GDB": "Geodatabase",
    "PMTILES": "PMTiles",
    "ZIP": "ZIP",
    "HYB": "Format hybride",         # jeu mêlant plusieurs formats
    # Raster
    "TIF": "GeoTIFF",
    "TIFF": "GeoTIFF",               # alias de TIF
    # Suffixe gardé : E100 sans perte, E080 compressé.
    "JP2-E080": "JPEG 2000 (E080)",
    "JP2-E100": "JPEG 2000 (E100)",
    "jp2": "JPEG 2000",
    "JPEG200": "JPEG 2000",
    "jpeg": "JPEG",
    # Nuage de points (LiDAR)
    "LAZ": "LAZ",
    "COPC": "COPC",
    # Grille altimétrique
    "ASC": "ASC",                    # grille ASCII
}


def format_label(entry: dict) -> str:
    """Libellé affiché d'un format : FORMAT_LABELS, sinon le libellé de l'API, sinon
    le code."""
    return FORMAT_LABELS.get(entry["fmt"]) or entry["fmt_label"] or entry["fmt"]


def uncurated_formats(codes) -> set[str]:
    """Codes absents de FORMAT_LABELS, que le build signale."""
    return {c for c in codes if c and c not in FORMAT_LABELS}


# --------------------------------------------------------------------------- #
# Niveaux de classement, du dossier le plus haut au plus profond.
# --------------------------------------------------------------------------- #
GROUP_LEVELS: list[GroupLevel] = [
    GroupLevel(
        name="zone",
        description="Ranger par territoire : national (FRA/FXX) d'abord, puis les "
                    "départements de métropole, puis les DROM/COM (codes d'un même "
                    "territoire rapprochés). Toujours conservé, même unique.",
        key=lambda e: (e["zone"], zone_label(e)),
        reverse=False,
        collapse_when_single=False,
        sort_key=zone_sort_key,
    ),
    GroupLevel(
        name="date",
        description="Ranger par date d'édition (millésime), la plus récente en "
                    "premier. Replié s'il n'y a qu'une seule date : la valeur "
                    "figure déjà dans le nom des fichiers.",
        key=lambda e: (e["editionDate"] or "sans-date",
                       e["editionDate"] or "(date inconnue)"),
        reverse=True,
        collapse_when_single=True,
    ),
    GroupLevel(
        name="radiometry",
        description="Ranger l'imagerie par radiométrie : RVB (couleurs naturelles), "
                    "IRC (infrarouge couleur), Graphe de mosaïquage. Lu dans le titre "
                    "(l'API ne l'expose pas en champ). Replié si valeur unique — donc "
                    "absent de tout produit non-imagerie (radiométrie vide partout).",
        key=radiometry,
        reverse=False,
        collapse_when_single=True,
    ),
    GroupLevel(
        name="format",
        description="Ranger par format (GPKG, SHP, GeoTIFF…). Replié s'il n'y a "
                    "qu'un seul format : le dossier de format n'offre alors aucun "
                    "choix (le format figure déjà dans le nom des fichiers). Le code "
                    "sert de nom de dossier, forcé en majuscules (FLATGEOBUF, "
                    "GEOPARQUET…) pour une URL uniforme ; le libellé affiché reste "
                    "curé (format_label), en casse humaine.",
        key=lambda e: (e["fmt"].upper(), format_label(e)),
        reverse=False,
        collapse_when_single=True,
    ),
]


def surviving_levels(entries: list[dict],
                     levels: list[GroupLevel]) -> list[GroupLevel]:
    """Niveaux restants pour ces entrées : un niveau `collapse_when_single` dont
    toutes les entrées ont la même valeur est retiré."""
    return [lv for lv in levels
            if not (lv.collapse_when_single
                    and len({lv.key(e)[0] for e in entries}) <= 1)]


# --------------------------------------------------------------------------- #
# Fusion des codes d'outre-mer. L'API publie certains territoires sous deux codes
# (département INSEE D971 et ISO GLP), qui donneraient deux dossiers. On les
# fusionne sous le code ISO, sauf si une même date existe sous les deux codes.
# --------------------------------------------------------------------------- #
DROM_CANONICAL = {          # code zone : code ISO 3166
    "D971": "GLP",          # Guadeloupe
    "D972": "MTQ",          # Martinique
    "D973": "GUF",          # Guyane
    "D974": "REU",          # La Réunion
    "D976": "MYT",          # Mayotte
    "D975": "SPM",          # Saint-Pierre-et-Miquelon
    "D977": "BLM",          # Saint-Barthélemy
    "D978": "MAF",          # Saint-Martin
    "SBA": "BLM",           # Saint-Barthélemy, ancien code IGN
    "SMA": "MAF",           # Saint-Martin, ancien code IGN
}


# Numéros des départements d'outre-mer, pour corriger « D0971 » en « D971 ».
_DROM_COM_DIGITS = {"971", "972", "973", "974", "975", "976", "977", "978",
                    "984", "986", "987", "988"}


def _normalize_zone_padding(code: str) -> str:
    """Retire le zéro en trop de « D0971 » (vu sur OCS GE), pour que ce code soit
    traité comme « D971 »."""
    if code.startswith("D0") and code[2:] in _DROM_COM_DIGITS:
        return "D" + code[2:]
    return code


def canonicalize_zones(entries: list[dict]) -> tuple[list[dict], list[str]]:
    """Remplace les codes INSEE d'outre-mer (D971…) par leur code ISO (GLP…) quand le
    même territoire est aussi présent sous un autre code, sauf si une même date
    d'édition existe sous les deux. Un code seul dans son territoire est gardé.

    Renvoie (nouvelles entrées, codes non fusionnés faute de date commune) ; les
    entrées d'origine ne sont pas modifiées."""
    entries = [{**e, "zone": _normalize_zone_padding(e["zone"])} for e in entries]
    dates: dict[str, set] = {}
    codes_by_territory: dict[str, set] = {}
    for e in entries:
        z = e["zone"]
        dates.setdefault(z, set()).add(e["editionDate"])
        territory = DROM_CANONICAL.get(z, z)
        codes_by_territory.setdefault(territory, set()).add(z)
    iso_label = {e["zone"]: e["zone_label"] for e in entries}

    conflicts, out = [], []
    for e in entries:
        iso = DROM_CANONICAL.get(e["zone"])
        has_duplicate = iso and len(codes_by_territory[iso]) > 1
        if not has_duplicate:
            out.append(e)
        elif dates.get(iso) and (dates[e["zone"]] & dates[iso]):
            conflicts.append(e["zone"])
            out.append(e)
        else:
            merged = dict(e)
            merged["zone"] = iso
            merged["zone_label"] = iso_label.get(iso) or e["zone_label"]
            out.append(merged)
    return out, sorted(set(conflicts))
