"""Lecture des flux Atom de la Géoplateforme.

L'API a trois niveaux, tous des <feed> Atom de même structure :

    1. catalogue       GET {base}/capabilities              ressources
    2. ressource       GET {base}/resource/{NOM}             sous-ressources
    3. sous-ressource  GET {base}/resource/{NOM}/{SOUS-NOM}  fichiers

Un <link> de type application/atom+xml désigne un niveau inférieur ; tout autre
type, un fichier. Les volumes d'un fichier découpé (.7z.001…) sont en rel="section".
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from .model import is_md5

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "gpf_dl": "https://data.geopf.fr/annexes/ressources/xsd/gpf_dl.xsd",
}
_GPF = "{%s}" % NS["gpf_dl"]        # préfixe des attributs gpf_dl ({URI}nom)
_ATOM_TYPE = "application/atom+xml"
_FILE_RELS = {"alternate", "section"}


def parse_feed(xml_bytes: bytes):
    """Lit un <feed> Atom. Renvoie (pagecount, totalentries, feed_updated, entries).

    Chaque entrée est un dict : title, id, updated, is_dir, href, length, md5,
    fmt, fmt_label, fmt_all, zone, zone_label, editionDate. `fmt` est le premier
    format déclaré, `fmt_all` la liste de tous (utile au niveau capabilities). Les
    entrées sans lien exploitable sont ignorées. Lève ET.ParseError si le XML est
    tronqué."""
    root = ET.fromstring(xml_bytes)
    pagecount = _int(_gpf_attr(root, "pagecount"), 1)
    totalentries = _int(_gpf_attr(root, "totalentries"), 0)
    feed_updated = root.findtext("atom:updated", default="", namespaces=NS)

    entries = []
    for e in root.findall("atom:entry", NS):
        link = _pick_link(e)
        if link is None or not link.get("href"):
            continue

        content = (e.findtext("atom:content", default="", namespaces=NS) or "").strip()
        fmt = e.find("gpf_dl:format", NS)
        zone = e.find("gpf_dl:zone", NS)

        entries.append({
            "title": e.findtext("atom:title", default="", namespaces=NS).strip(),
            "id": e.findtext("atom:id", default="", namespaces=NS).strip(),
            "updated": e.findtext("atom:updated", default="", namespaces=NS).strip(),
            "is_dir": (link.get("type") or "").strip() == _ATOM_TYPE,
            "href": link.get("href"),
            "length": _int(_gpf_attr(link, "length"), None),
            # <content> contient le MD5 pour un fichier, une description sinon.
            "md5": content if is_md5(content) else None,
            "fmt": _plain_attr(fmt, "term"),
            "fmt_label": _plain_attr(fmt, "label"),
            "fmt_all": [t for f in e.findall("gpf_dl:format", NS)
                        if (t := _plain_attr(f, "term"))],
            "zone": _plain_attr(zone, "term"),
            "zone_label": _plain_attr(zone, "label"),
            "editionDate": (e.findtext("gpf_dl:editionDate", default="",
                                       namespaces=NS).strip() or None),
        })
    return pagecount, totalentries, feed_updated, entries


def _int(value, default):
    """int() qui renvoie `default` si la valeur est absente ou non numérique."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _gpf_attr(el: ET.Element, name: str, default=None):
    """Attribut de l'espace de noms gpf_dl (pagecount, length…)."""
    return el.get(_GPF + name, default)


def _plain_attr(el: ET.Element | None, name: str):
    """Attribut sans espace de noms (term, label). Les attributs n'héritent pas de
    l'espace de noms de leur élément : ceux de <gpf_dl:format> sont nus."""
    return el.get(name) if el is not None else None


def _pick_link(entry) -> ET.Element | None:
    """Le <link> utile d'une entrée : rel="alternate" ou "section", à défaut le
    premier sans rel. None si aucun."""
    fallback = None
    for ln in entry.findall("atom:link", NS):
        rel = ln.get("rel")
        if rel in _FILE_RELS:
            return ln
        if rel is None and fallback is None:
            fallback = ln
    return fallback
