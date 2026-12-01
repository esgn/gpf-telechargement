"""Entrée de flux Atom, et fonctions pures de formatage et d'identification des
ressources."""

from __future__ import annotations

import re
import unicodedata
import urllib.parse
from dataclasses import dataclass
from datetime import datetime

_MD5_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MONTHS = ("janv.", "févr.", "mars", "avr.", "mai", "juin",
           "juil.", "août", "sept.", "oct.", "nov.", "déc.")


@dataclass(frozen=True)
class Entry:
    """Une entrée de flux Atom : un sous-flux (is_dir) ou un fichier. Un champ absent
    du flux garde sa valeur par défaut."""
    title: str = ""
    id: str = ""
    updated: str = ""
    is_dir: bool = False
    href: str = ""
    length: int | None = None
    md5: str | None = None
    fmt: str | None = None           # premier format déclaré
    fmt_label: str | None = None
    fmt_all: tuple[str, ...] = ()    # tous les formats déclarés
    zone: str | None = None
    zone_label: str | None = None
    edition: str | None = None       # <gpf_dl:editionDate>


def human_size(n: int | None) -> str:
    """Taille lisible en base 1024 : « 143 », « 9.8 Kio », « 233 Mio ». Un tiret si
    la taille est inconnue ou négative."""
    if n is None or n < 0:
        return "—"
    if n < 1024:
        return str(n)
    size = float(n)
    unit = "Kio"
    for unit in ("Kio", "Mio", "Gio", "Tio", "Pio", "Eio"):
        size /= 1024.0
        if size < 1024.0:
            break
    # Une décimale sous 10. Un arrondi qui atteint 1024 passe à l'unité suivante.
    if size >= 10:
        rounded = round(size)
        if rounded >= 1024 and unit != "Eio":
            _units = ("Kio", "Mio", "Gio", "Tio", "Pio", "Eio")
            return f"1.0 {_units[_units.index(unit) + 1]}"
        return f"{rounded} {unit}"
    return f"{size:.1f} {unit}"


def fmt_date(s: str | None) -> str:
    """Date ISO en « 15 juil. 2025 », ou "" si illisible."""
    if not s:
        return ""
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return ""
    return f"{dt.day} {_MONTHS[dt.month - 1]} {dt.year}"


def fmt_datetime(s: str | None) -> str:
    """Date et heure ISO en « 15 juil. 2025 à 14:30 », sans conversion de fuseau, ou
    "" si illisible."""
    if not s:
        return ""
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return ""
    return f"{dt.day} {_MONTHS[dt.month - 1]} {dt.year} à {dt.hour:02d}:{dt.minute:02d}"


def slug(name: str, used: set[str] | None = None) -> str:
    """Nom de dossier sûr ([A-Za-z0-9._-]), accents translittérés (« Différentiel »
    donne « Differentiel »). Avec `used`, une collision est suffixée -2, -3… et le
    résultat y est ajouté."""
    ascii_name = (unicodedata.normalize("NFKD", name)
                  .encode("ascii", "ignore").decode("ascii"))
    s = _SLUG_RE.sub("_", ascii_name).strip("_") or "item"
    if used is not None:
        base, i = s, 2
        while s in used:
            s = f"{base}-{i}"
            i += 1
        used.add(s)
    return s


def last_segment(url: str) -> str:
    """Dernier segment d'une URL (décodé), sans slash final."""
    return urllib.parse.unquote(url.rstrip("/").rsplit("/", 1)[-1])


def resource_id(entry: Entry) -> str:
    """Identifiant d'une ressource, clé de jointure avec le catalogue : dernier
    segment de son <id> Atom (les titres peuvent se répéter), à défaut de son href ou
    de son titre."""
    return (last_segment(entry.id) or last_segment(entry.href)
            or entry.title or "item")


def is_md5(text: str | None) -> bool:
    return bool(text) and bool(_MD5_RE.match(text.strip()))


def is_md5_file(href: str, title: str = "") -> bool:
    """Vrai pour un fichier de somme « .md5 », non listé : sa somme figure dans la
    colonne MD5 du fichier qu'il accompagne."""
    return (title or last_segment(href)).lower().endswith(".md5")
