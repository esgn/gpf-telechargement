"""Accès direct (« cloud-native ») : liste les couches GeoParquet et FlatGeoBuf d'un
produit sur le service chunk, pour l'encart de sa fiche (render.cloud_block).

La descente est courte : la ressource chunk, puis une feuille par format, puis ses
fichiers. Chaque fichier est une couche thématique."""

from __future__ import annotations

from .api import Client
from .model import is_md5_file, last_segment
from .rules import FORMAT_LABELS, format_label

# Formats montrés dans l'encart, dans l'ordre de ses colonnes. On compare des libellés
# curés (rules.format_label) pour fondre les alias de l'API (PARQUET, FGB…).
CLOUD_FORMAT_LABELS = ("GeoParquet", "FlatGeoBuf")

# Extensions retirées pour obtenir le nom de couche ; « .fgb.zip » doit précéder « .zip ».
_LAYER_EXTS = (".fgb.zip", ".parquet", ".fgb", ".zip")


def layer_name(href: str) -> str:
    """Nom de couche d'une URL de fichier : « …/troncon_de_route.parquet » donne
    « troncon_de_route »."""
    seg = last_segment(href)
    low = seg.lower()
    for ext in _LAYER_EXTS:
        if low.endswith(ext):
            return seg[: -len(ext)]
    return seg


def _edition_better(ed: str, cur_ed: str, prefer: str) -> bool:
    """Vrai si l'édition `ed` est préférable à `cur_ed` : l'édition épinglée `prefer`
    d'abord, sinon la plus récente (dates ISO, comparables comme chaînes)."""
    if prefer and (ed == prefer) != (cur_ed == prefer):
        return ed == prefer
    return ed > cur_ed


def latest_leaf_per_format(entries: list[dict],
                           prefer_edition: str = "") -> list[tuple[str, dict]]:
    """Retient une feuille par format de CLOUD_FORMAT_LABELS parmi les sous-ressources
    d'une ressource chunk (une par couple format et édition) : `prefer_edition` si ce
    format l'a, sinon la plus récente. Renvoie [(libellé, entrée)] dans l'ordre de
    CLOUD_FORMAT_LABELS."""
    best: dict[str, dict] = {}
    for e in entries:
        if not e.get("is_dir"):
            continue
        label = format_label(e)
        if label not in CLOUD_FORMAT_LABELS:
            continue
        if label not in best or _edition_better(
                e.get("editionDate") or "",
                best[label].get("editionDate") or "", prefer_edition):
            best[label] = e
    return [(lbl, best[lbl]) for lbl in CLOUD_FORMAT_LABELS if lbl in best]


def has_surfaced_format(entry: dict) -> bool:
    """Vrai si une ressource du capabilities chunk annonce un format de
    CLOUD_FORMAT_LABELS. Décide du badge de carte sans requête supplémentaire."""
    return any((FORMAT_LABELS.get(t) or t) in CLOUD_FORMAT_LABELS
               for t in entry.get("fmt_all") or ())


def fetch_product_layers(client: Client, resource_entry: dict,
                         prefer_edition: str = "") -> dict | None:
    """Couches à accès direct d'un produit, lues depuis `resource_entry`, son entrée au
    capabilities chunk. None si la ressource est inaccessible ou sans couche.

        {
          "formats": [{"label": "GeoParquet", "edition": "2026-06-15", "sozip": False}, …],
          "zone_label": "France entière",   # "" si les feuilles diffèrent
          "edition": "2026-06-15",          # la plus récente des éditions retenues
          "couches": [{"name": "troncon_de_route",
                       "urls": {"GeoParquet": "https://…", "FlatGeoBuf": "https://…"}}, …],
          "degraded": ["FlatGeoBuf"],       # formats dont la feuille n'a pas répondu
        }

    Une couche absente d'un format n'a pas d'URL pour ce format."""
    got = client.all_entries(resource_entry["href"])
    if got is None or not got[3]:      # inaccessible ou listing partiel
        return None
    leaves = latest_leaf_per_format(got[2], prefer_edition)
    if not leaves:
        return None

    editions: dict[str, str] = {}      # formats ayant fourni au moins une couche
    couches: dict[str, dict] = {}
    zones: set[str] = set()
    sozip: set[str] = set()            # formats livrés en .zip
    degraded: list[str] = []
    for label, leaf in leaves:
        sub = client.all_entries(leaf["href"])
        if sub is None or not sub[3]:
            degraded.append(label)
            continue
        contributed = False
        for f in sub[2]:
            if f["is_dir"] or is_md5_file(f["href"], f["title"]):
                continue
            couches.setdefault(layer_name(f["href"]), {})[label] = f["href"]
            # Un .zip est un FlatGeoBuf en archive SOZip, interrogeable à distance comme
            # le brut ; l'encart l'indique à côté du format.
            if f["href"].lower().endswith(".zip"):
                sozip.add(label)
            contributed = True
        if contributed:
            editions[label] = leaf.get("editionDate") or ""
            if leaf.get("zone_label"):
                zones.add(leaf["zone_label"])

    if not couches:
        return None
    dated = [d for d in editions.values() if d]
    return {
        "formats": [{"label": lbl, "edition": editions[lbl], "sozip": lbl in sozip}
                    for lbl in CLOUD_FORMAT_LABELS if lbl in editions],
        "zone_label": next(iter(zones)) if len(zones) == 1 else "",
        "edition": max(dated) if dated else "",
        "couches": [{"name": name, "urls": couches[name]} for name in sorted(couches)],
        "degraded": degraded,
    }
