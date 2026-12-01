"""Crawl d'un produit : un dossier par flux de l'API, chacun avec son index.html.

Trois étapes : lire l'arbre des flux (_fetch, seule étape réseau), en déduire les
dossiers à écrire (_plan, sans réseau ni écriture), puis les écrire (_write).

Par rapport au listing brut de l'API :
  - les fichiers « .md5 » ne sont pas listés, leur somme figure dans la colonne MD5 ;
  - une sous-ressource réduite à un seul fichier (ou aux volumes d'un .7z) est
    aplatie : ses fichiers sont listés dans le dossier parent ;
  - des sous-ressources typées zone et format sont rangées selon rules.GROUP_LEVELS."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import os
import re
import shutil

from . import render
from .api import Client, Listing, log
from .model import Entry, is_md5_file, last_segment, resource_id, slug
from .render import ListingRow, NavRow
from .rules import (GROUP_LEVELS, canonicalize_zones, format_label,
                    surviving_levels, unlabeled_zones)

_VOLUME_RE = re.compile(r"^(.*)\.(\d{3,})$")  # « x.7z.001 » : base « x.7z », volume « 001 »
_DEFAULT_HTTP_WORKERS = 8


class FailFast(Exception):
    """Interrompt le build à la première erreur fatale (--fail-fast)."""


class Ctx:
    """État partagé pendant un build : client, dossier de sortie, fragments de page
    communs, compteurs."""

    def __init__(self, client: Client, out_dir: str, footer: str, repo_link: str = "",
                 analytics: str = "", max_entries: int = 0,
                 workers: int = _DEFAULT_HTTP_WORKERS, fail_fast: bool = False):
        self.client = client
        self.out_dir = out_dir
        # Fragments HTML pré-rendus, identiques sur toutes les pages.
        self.footer = footer
        self.repo_link = repo_link
        self.analytics = analytics
        self.max_entries = max_entries
        self.workers = workers
        self.fail_fast = fail_fast
        self.pages = 0
        self.errors: list[str] = []      # font échouer le build
        self.warnings: list[str] = []    # signalés, sans échec

    def fatal(self, msg: str) -> None:
        """Enregistre une erreur qui fera échouer le build ; avec --fail-fast, arrête
        tout de suite."""
        self.errors.append(msg)
        if self.fail_fast:
            raise FailFast(msg)

    def write_page(self, fs_dir, title, body, crumbs):
        render.write_page(fs_dir, title, body, crumbs=crumbs, footer=self.footer,
                          repo_link=self.repo_link, analytics=self.analytics,
                          out_dir=self.out_dir)
        self.pages += 1


@dataclass
class Feed:
    """Un flux lu sur l'API, avec ses sous-flux lus récursivement. Un flux
    inaccessible ou trop volumineux n'a pas de sous-flux."""
    url: str
    listing: Listing | None             # None : flux inaccessible
    children: dict[str, Feed] = field(default_factory=dict)     # par href


@dataclass
class Folder:
    """Un dossier à écrire : son index.html et ses sous-dossiers."""
    crumbs: list[tuple[str, int]]       # fil d'Ariane ; le dernier libellé titre la page
    body: str
    subdirs: dict[str, Folder] = field(default_factory=dict)    # par nom de dossier
    prune: bool = True                  # supprimer les sous-dossiers absents de subdirs


def crawl_product(ctx: Ctx, feed_url: str, fs_dir: str, crumbs, header: str) -> None:
    """Construit dans `fs_dir` l'arborescence du produit dont `feed_url` est la
    ressource. `crumbs` : fil d'Ariane [(libellé, crans à remonter)] de sa fiche ;
    `header` : haut de la fiche, au-dessus de l'arborescence."""
    feed = _fetch(ctx, feed_url, crumbs[-1][0], ctx.client.all_entries(feed_url))
    folder = _plan(ctx, feed, crumbs, flatten=False)
    assert isinstance(folder, Folder)        # flatten=False
    folder.body = f"{header}\n{folder.body}"
    _write(ctx, fs_dir, folder)


# --------------------------------------------------------------------------- #
# 1. Lecture
# --------------------------------------------------------------------------- #

def _fetch(ctx: Ctx, url: str, label: str, listing: Listing | None) -> Feed:
    """Le flux `url`, dont `listing` vient d'être lu, avec ses sous-flux. Avec
    --fail-fast, un flux inaccessible ou partiel arrête tout dès sa lecture."""
    if ctx.fail_fast:
        _report_unreadable(ctx, label, url, listing)
    if listing is None or _oversized(ctx, listing):
        return Feed(url, listing)
    dirs, _ = _dirs_and_files(listing)
    listings = _fetch_dirs(ctx, dirs)
    return Feed(url, listing, {e.href: _fetch(ctx, e.href, _label(e), listings[e.href])
                               for e in dirs})


def _fetch_dirs(ctx: Ctx, dirs: list[Entry]) -> dict[str, Listing | None]:
    """Listings des sous-flux `dirs`, par href. Plusieurs sous-flux sont lus en
    parallèle ; un sous-flux seul est lu avec ses pages en parallèle.

    Avec --fail-fast, un sous-flux inaccessible arrête tout dès qu'il est connu : sur
    un gros produit, attendre la fin de la lecture prendrait des heures."""
    if len(dirs) < 2:
        return {e.href: ctx.client.all_entries(e.href) for e in dirs}
    workers = min(ctx.workers, len(dirs))
    # parallel=False : pas de second pool de threads pour les pages de chaque sous-flux.
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(ctx.client.all_entries, e.href,
                                   parallel=False): e
                   for e in dirs}
        listings = {}
        for future in as_completed(futures):
            entry = futures[future]
            listings[entry.href] = future.result()
            if listings[entry.href] is None and ctx.fail_fast:
                # Annule les lectures en attente ; celles en cours vont au bout.
                executor.shutdown(wait=False, cancel_futures=True)
                # Le fil d'Ariane n'existe pas encore ici : on nomme la sous-ressource.
                ctx.fatal(f"{_label(entry)} : feed inaccessible ({entry.href})")
        return listings


# --------------------------------------------------------------------------- #
# 2. Plan des dossiers, sans réseau ni écriture
# --------------------------------------------------------------------------- #

def _plan(ctx: Ctx, feed: Feed, crumbs, *, flatten: bool) -> Folder | list[ListingRow]:
    """Dossier du flux `feed`. Avec `flatten`, un flux réduit à une unité de
    téléchargement (un fichier, ou les volumes d'un même fichier) donne plutôt ses
    lignes, que le parent liste à sa place."""
    label = crumbs[-1][0]
    listing = feed.listing
    _report_unreadable(ctx, label, feed.url, listing)
    if listing is None:
        # Page de secours ; le build échouera, donc rien ne sera publié.
        return Folder(crumbs, render.unavailable_body(feed.url), prune=False)
    if _oversized(ctx, listing):
        log(f"  ~ {label} : trop volumineux ({listing.total} entrées), non déplié")
        return Folder(crumbs, render.oversized_body(feed.url, listing.total))

    dirs, files = _dirs_and_files(listing)
    if flatten and not dirs and _is_single_unit(files):
        return [_file_row(e, listing.updated) for e in files]

    # Rangement zone/date/format si toutes les sous-ressources sont typées.
    if not files and dirs and all(e.zone and e.fmt for e in dirs):
        # Zones que l'API ne nomme pas : signalées pour remonter le problème au
        # producteur.
        for e in unlabeled_zones(dirs):
            log(f"  ⚠ {label} : zone « {e.zone} » sans libellé API "
                f"→ ex. {e.title or last_segment(e.href)} ({e.href})")
            ctx.warnings.append(f"{label} : zone {e.zone} sans libellé API "
                                f"(ex. {e.href})")
        dirs, conflicts = canonicalize_zones(dirs)
        for code in conflicts:
            log(f"  ~ {label} : {code} non fusionné "
                f"(date en conflit avec son code ISO)")
            ctx.warnings.append(f"{label} : zone {code} non fusionnée "
                                f"(date en conflit avec son code ISO)")
        # L'id du produit influe sur le tri des zones (rules.zone_sort_key).
        return _grouped(ctx, feed, crumbs, dirs, GROUP_LEVELS, last_segment(feed.url))

    return _listing(ctx, feed, crumbs, dirs, files)


def _listing(ctx: Ctx, feed: Feed, crumbs, dirs: list[Entry],
             files: list[Entry]) -> Folder:
    """Dossier listant des fichiers et des sous-dossiers, ces derniers aplatis s'ils
    se réduisent à une unité. Un dossier qui ne contient que des sous-dossiers est
    rendu avec nav_table (formats et taille totale), sinon avec listing_table."""
    file_rows = [_file_row(e, feed.listing.updated) for e in files]
    subdirs, links, used = {}, [], set()
    for e in dirs:
        name = _label(e)
        child = slug(resource_id(e), used)
        node = _plan(ctx, feed.children[e.href], _descend(crumbs, name), flatten=True)
        if isinstance(node, Folder):
            subdirs[child] = node
            links.append((name, child, e))
        else:
            file_rows.extend(node)      # sous-dossier aplati : ses fichiers remontent
    if links and not file_rows:
        rows = sorted((NavRow(name, child + "/", _group_formats([e]) or None,
                              _group_bytes([e], feed), date=e.updated)
                       for name, child, e in links), key=lambda r: r.name.lower())
        return Folder(crumbs, _page(crumbs, render.nav_table(rows)), subdirs)
    rows = file_rows + [ListingRow(name, child + "/", is_dir=True, date=e.updated)
                        for name, child, e in links]
    rows.sort(key=_row_sort_key)
    return Folder(crumbs, _page(crumbs, render.listing_table(rows)), subdirs)


def _grouped(ctx: Ctx, feed: Feed, crumbs, entries: list[Entry], levels,
             product_id: str) -> Folder:
    """Range `entries` dans un sous-dossier par valeur du premier niveau de `levels`,
    puis recommence avec les niveaux suivants. Les niveaux à valeur unique sont
    d'abord retirés (rules.surviving_levels). `product_id` sert au tri des zones."""
    levels = surviving_levels(entries, levels)
    if not levels:
        if len(entries) > 1:
            return _listing(ctx, feed, crumbs, entries, [])
        # Une seule sous-ressource au bout du rangement : son nom d'API serait
        # redondant avec le chemin parcouru, on liste son contenu ici.
        node = _plan(ctx, feed.children[entries[0].href], crumbs, flatten=True)
        if isinstance(node, Folder):
            return node
        # Aplatie : on trie pour remettre les volumes .7z dans l'ordre.
        node.sort(key=_row_sort_key)
        return Folder(crumbs, _page(crumbs, render.listing_table(node)))

    level = levels[0]
    groups, labels = {}, {}
    for e in entries:
        term, label = level.key(e)
        labels.setdefault(term, label)
        groups.setdefault(term, []).append(e)

    subdirs, rows, used = {}, [], set()
    present = set(groups)
    for term in sorted(groups, key=lambda t: level.sort_key(t, present, product_id),
                       reverse=level.reverse):
        sslug = slug(term, used)
        label, grp = labels[term], groups[term]
        subdirs[sslug] = _grouped(ctx, feed, _descend(crumbs, label), grp, levels[1:],
                                  product_id)
        # Pas de colonne formats sur le niveau format lui-même.
        formats = None if level.name == "format" else _group_formats(grp)
        rows.append(NavRow(label, sslug + "/", formats, _group_bytes(grp, feed)))
    return Folder(crumbs, _page(crumbs, render.nav_table(rows)), subdirs)


def _report_unreadable(ctx: Ctx, label: str, url: str, listing: Listing | None) -> None:
    """Signale un flux inaccessible ou partiel. Le build échouera, mais ce qui a pu
    être lu est écrit."""
    if listing is None:
        ctx.fatal(f"{label} : feed inaccessible ({url})")
    elif not listing.complete:
        log(f"  ! {label} : listing partiel (une page a échoué)")
        ctx.fatal(f"{label} : listing partiel ({url})")


def _oversized(ctx: Ctx, listing: Listing) -> bool:
    """Vrai si le flux dépasse le garde-fou max_entries : il n'est pas déplié."""
    return bool(ctx.max_entries) and listing.total > ctx.max_entries


def _dirs_and_files(listing: Listing) -> tuple[list[Entry], list[Entry]]:
    """Sous-flux et fichiers à lister d'un flux, sans les « .md5 »."""
    dirs = [e for e in listing.entries if e.is_dir]
    files = [e for e in listing.entries
             if not e.is_dir and not is_md5_file(e.href, e.title)]
    return dirs, files


def _label(entry: Entry) -> str:
    """Nom affiché d'une sous-ressource."""
    return entry.title or resource_id(entry)


def _descend(crumbs, label):
    """Fil d'Ariane d'un sous-dossier : chaque niveau existant recule d'un cran."""
    return [(lbl, up + 1) for lbl, up in crumbs] + [(label, 0)]


def _is_single_unit(files: list[Entry]) -> bool:
    """Vrai si ces fichiers forment une seule unité à télécharger : un fichier, ou
    les volumes d'un même fichier découpé (X.7z.001, X.7z.002…)."""
    if len(files) <= 1:
        return len(files) == 1
    bases = set()
    for e in files:
        m = _VOLUME_RE.match(e.title or last_segment(e.href))
        if not m:
            return False
        bases.add(m.group(1))
    return len(bases) == 1


def _file_row(entry: Entry, feed_updated: str) -> ListingRow:
    return ListingRow(name=entry.title or last_segment(entry.href), href=entry.href,
                      date=entry.updated or feed_updated, size=entry.length,
                      md5=entry.md5)


def _row_sort_key(row: ListingRow):
    """Dossiers d'abord, puis par nom sans tenir compte de la casse."""
    return (not row.is_dir, row.name.lower())


def _group_formats(entries: list[Entry]) -> list[str]:
    """Libellés de format distincts d'un groupe, triés, pour la colonne « Formats
    disponibles »."""
    return sorted({format_label(e) for e in entries if e.fmt}, key=str.lower)


def _group_bytes(entries: list[Entry], feed: Feed) -> int | None:
    """Taille totale des fichiers d'un groupe de sous-ressources de `feed`. None si
    aucune taille n'est connue : mieux vaut une case vide qu'un total faux."""
    total, seen = 0, False
    for e in entries:
        listing = feed.children[e.href].listing
        if listing is None:                         # flux inaccessible
            continue
        for f in listing.entries:
            if f.is_dir or is_md5_file(f.href, f.title):
                continue
            if f.length:
                total += f.length
                seen = True
    return total if seen else None


def _page(crumbs, table: str) -> str:
    """Corps d'un index.html : lien vers le parent, puis la table."""
    up = '<a class="up" href="../">↑ Dossier parent</a>' if len(crumbs) > 1 else ""
    return up + table


# --------------------------------------------------------------------------- #
# 3. Écriture
# --------------------------------------------------------------------------- #

def _write(ctx: Ctx, fs_dir: str, folder: Folder) -> None:
    """Écrit `folder` dans `fs_dir` : ses sous-dossiers, puis son index.html, puis
    supprime les sous-dossiers restés d'un build précédent."""
    for name, sub in folder.subdirs.items():
        _write(ctx, os.path.join(fs_dir, name), sub)
    ctx.write_page(fs_dir, folder.crumbs[-1][0], folder.body,
                   render.breadcrumb(folder.crumbs))
    if folder.prune:
        prune_subdirs(fs_dir, keep=folder.subdirs)


def prune_subdirs(fs_dir: str, keep) -> None:
    """Supprime les sous-dossiers de `fs_dir` absents de `keep`, restes d'un build
    précédent."""
    keep = set(keep)
    try:
        names = os.listdir(fs_dir)
    except OSError:
        return
    for name in names:
        path = os.path.join(fs_dir, name)
        if name not in keep and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
