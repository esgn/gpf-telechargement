"""Crawl d'un produit : un dossier par flux de l'API, chacun avec son index.html.

Par rapport au listing brut de l'API :
  - les fichiers « .md5 » ne sont pas listés, leur somme figure dans la colonne MD5 ;
  - une sous-ressource réduite à un seul fichier (ou aux volumes d'un .7z) est
    aplatie : ses fichiers sont listés dans le dossier parent ;
  - des sous-ressources typées zone et format sont rangées selon rules.GROUP_LEVELS."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import re
import shutil

from . import render
from .api import Client, log
from .model import is_md5_file, last_segment, resource_id, slug
from .rules import (GROUP_LEVELS, canonicalize_zones, format_label,
                    surviving_levels, unlabeled_zones)

_VOLUME_RE = re.compile(r"^(.*)\.(\d{3,})$")  # « x.7z.001 » : base « x.7z », volume « 001 »
_DEFAULT_HTTP_WORKERS = 8
_NOT_FETCHED = object()  # build_dir : listing non préchargé par le parent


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


def _file_row(entry: dict, feed_updated: str) -> dict:
    return {
        "name": entry["title"] or last_segment(entry["href"]),
        "href": entry["href"],
        "is_dir": False,
        "date": entry["updated"] or feed_updated,
        "size": entry["length"],
        "md5": entry["md5"],
    }


def _dir_row(name: str, href: str, date: str = "") -> dict:
    """Ligne d'un sous-dossier dans render.listing_table."""
    return {"name": name, "href": href, "is_dir": True,
            "date": date, "size": None, "md5": None}


def _nav_row(name: str, href: str, formats: list[str] | None, size: int | None,
             date: str = "") -> dict:
    """Ligne d'un dossier de navigation dans render.nav_table : formats disponibles
    et taille totale de son contenu, plutôt que taille et MD5. `formats` vaut None
    quand la colonne n'a pas de sens (page d'un format)."""
    return {"name": name, "href": href, "formats": formats, "size": size, "date": date}


def _row_sort_key(row: dict):
    """Dossiers d'abord, puis par nom sans tenir compte de la casse."""
    return (not row["is_dir"], row["name"].lower())


def _is_single_unit(file_entries: list[tuple[dict, str]]) -> bool:
    """Vrai si ces fichiers forment une seule unité à télécharger : un fichier, ou
    les volumes d'un même fichier découpé (X.7z.001, X.7z.002…)."""
    if len(file_entries) <= 1:
        return len(file_entries) == 1
    bases = set()
    for e, _ in file_entries:
        m = _VOLUME_RE.match(e["title"] or last_segment(e["href"]))
        if not m:
            return False
        bases.add(m.group(1))
    return len(bases) == 1


def _descend(crumbs, label):
    """Fil d'Ariane d'un sous-dossier : chaque niveau existant recule d'un cran."""
    return [(lbl, up + 1) for lbl, up in crumbs] + [(label, 0)]


def build_dir(ctx: Ctx, feed_url: str, fs_dir: str, crumbs, depth: int,
              fetched=_NOT_FETCHED):
    """Construit le dossier de `feed_url` et dit au parent comment le lister :
      ("files", rows) : dossier aplati, le parent liste ces fichiers ;
      ("dir", None) : dossier écrit, le parent liste un lien vers lui.
    `crumbs` : fil d'Ariane [(libellé, crans à remonter)] ; `depth` : 1 pour la
    ressource du produit ; `fetched` : listing déjà récupéré par le parent.

    La récursion accepte toute profondeur, mais l'API n'a en pratique que deux
    niveaux : la profondeur visible du site vient de _build_grouped."""
    got = ctx.client.all_entries(feed_url) if fetched is _NOT_FETCHED else fetched
    if got is None:
        # Page de secours ; le build échouera, donc rien ne sera publié.
        ctx.write_page(fs_dir, crumbs[-1][0], render.unavailable_body(feed_url),
                       render.breadcrumb(crumbs))
        ctx.fatal(f"{crumbs[-1][0]} : feed inaccessible ({feed_url})")
        return ("dir", None)
    total, feed_updated, entries, complete = got
    if not complete:
        # On écrit ce qu'on a, mais le build échouera.
        log(f"  ! {crumbs[-1][0]} : listing partiel (une page a échoué)")
        ctx.fatal(f"{crumbs[-1][0]} : listing partiel ({feed_url})")

    if ctx.max_entries and total > ctx.max_entries:
        log(f"  ~ {crumbs[-1][0]} : trop volumineux ({total} entrées), non déplié")
        ctx.write_page(fs_dir, crumbs[-1][0], render.oversized_body(feed_url, total),
                       render.breadcrumb(crumbs))
        prune_subdirs(fs_dir, keep=())
        return ("dir", None)

    dirs = [e for e in entries if e["is_dir"]]
    files = [(e, feed_updated) for e in entries
             if not e["is_dir"] and not is_md5_file(e["href"], e["title"])]
    dir_listings = _fetch_dirs(ctx, dirs)

    # Aplatissement, jamais pour la ressource du produit elle-même.
    if depth >= 2 and not dirs and _is_single_unit(files):
        return ("files", [_file_row(e, fu) for e, fu in files])

    # Rangement zone/date/format si toutes les sous-ressources sont typées.
    if not files and dirs and all(e["zone"] and e["fmt"] for e in dirs):
        # Zones que l'API ne nomme pas : signalées pour remonter le problème au
        # producteur.
        for e in unlabeled_zones(dirs):
            log(f"  ⚠ {crumbs[-1][0]} : zone « {e['zone']} » sans libellé API "
                f"→ ex. {e['title'] or last_segment(e['href'])} ({e['href']})")
            ctx.warnings.append(f"{crumbs[-1][0]} : zone {e['zone']} sans libellé API "
                                f"(ex. {e['href']})")
        dirs, conflicts = canonicalize_zones(dirs)
        for code in conflicts:
            log(f"  ~ {crumbs[-1][0]} : {code} non fusionné "
                f"(date en conflit avec son code ISO)")
            ctx.warnings.append(f"{crumbs[-1][0]} : zone {code} non fusionnée "
                                f"(date en conflit avec son code ISO)")
        # L'id du produit influe sur le tri des zones (rules.zone_sort_key).
        _build_grouped(ctx, fs_dir, crumbs, dirs, GROUP_LEVELS, depth,
                       product_id=last_segment(feed_url), dir_listings=dir_listings)
        return ("dir", None)

    _write_dir(ctx, fs_dir, crumbs, dirs, files, depth, dir_listings=dir_listings)
    return ("dir", None)


def _fetch_dirs(ctx: Ctx, dirs: list[dict]) -> dict[str, object]:
    """Récupère en parallèle les listings complets des sous-flux de `dirs`, indexés
    par href, pour que la descente les réutilise au lieu de les lire un par un.

    Avec --fail-fast, un sous-flux inaccessible arrête tout dès qu'il est connu : sur
    un gros produit, attendre la fin du préchargement prendrait des heures."""
    if len(dirs) < 2:
        return {}
    workers = min(ctx.workers, len(dirs))
    # parallel=False : pas de second pool de threads pour les pages de chaque sous-flux.
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(ctx.client.all_entries, e["href"],
                                   parallel=False): e
                   for e in dirs}
        listings = {}
        for future in as_completed(futures):
            entry = futures[future]
            listings[entry["href"]] = future.result()
            if listings[entry["href"]] is None and ctx.fail_fast:
                # Annule les préchargements en attente ; ceux en cours vont au bout.
                executor.shutdown(wait=False, cancel_futures=True)
                # Le fil d'Ariane n'existe pas encore ici : on nomme la sous-ressource.
                ctx.fatal(f"{entry['title'] or resource_id(entry)} : "
                          f"feed inaccessible ({entry['href']})")
        return listings


def _write_dir(ctx, fs_dir, crumbs, dirs, files, depth, dir_listings=None):
    """Écrit un dossier : ses fichiers et ses sous-dossiers (construits
    récursivement, aplatis s'ils n'ont qu'une unité), puis supprime les
    sous-dossiers obsolètes. Un dossier qui ne contient que des sous-dossiers est
    rendu avec nav_table (formats et taille totale), sinon avec listing_table."""
    dir_listings = dir_listings or {}
    file_rows = [_file_row(e, fu) for e, fu in files]
    dir_entries = []
    used, kept = set(), set()
    for e in dirs:
        name = e["title"] or resource_id(e)
        child = slug(resource_id(e), used)
        kind, payload = build_dir(ctx, e["href"], os.path.join(fs_dir, child),
                                  _descend(crumbs, name), depth + 1,
                                  fetched=dir_listings.get(e["href"], _NOT_FETCHED))
        if kind == "files":
            file_rows.extend(payload)          # enfant aplati : ses fichiers remontent
        else:
            kept.add(child)
            dir_entries.append((name, child, e))
    if dir_entries and not file_rows:
        rows = [_nav_row(name, child + "/", _group_formats([e]) or None,
                         _group_bytes([e], dir_listings), date=e["updated"])
                for name, child, e in dir_entries]
        rows.sort(key=lambda r: r["name"].lower())
        _emit(ctx, fs_dir, crumbs, rows, table=render.nav_table)
    else:
        rows = file_rows + [_dir_row(name, child + "/", e["updated"])
                            for name, child, e in dir_entries]
        rows.sort(key=_row_sort_key)
        _emit(ctx, fs_dir, crumbs, rows)
    prune_subdirs(fs_dir, keep=kept)


def _group_formats(entries: list[dict]) -> list[str]:
    """Libellés de format distincts d'un groupe, triés, pour la colonne « Formats
    disponibles »."""
    return sorted({format_label(e) for e in entries if e["fmt"]}, key=str.lower)


def _group_bytes(entries: list[dict], dir_listings: dict) -> int | None:
    """Taille totale des fichiers d'un groupe, d'après les listings préchargés. None
    si aucune taille n'est connue : mieux vaut une case vide qu'un total faux."""
    total, seen = 0, False
    for e in entries:
        got = dir_listings.get(e["href"])
        if not got:                       # flux inaccessible ou non préchargé
            continue
        _total, _updated, sub_entries, _complete = got
        for f in sub_entries:
            if f["is_dir"] or is_md5_file(f["href"], f["title"]):
                continue
            if f["length"]:
                total += f["length"]
                seen = True
    return total if seen else None


def _build_grouped(ctx, fs_dir, crumbs, entries, levels, depth, product_id=None,
                   dir_listings=None):
    """Range `entries` dans un sous-dossier par valeur du premier niveau de `levels`,
    puis recommence avec les niveaux suivants. Les niveaux à valeur unique sont
    d'abord retirés (rules.surviving_levels). `product_id` sert au tri des zones."""
    levels = surviving_levels(entries, levels)
    dir_listings = dir_listings or {}
    if not levels:
        # Une seule sous-ressource au bout du rangement : son nom d'API serait
        # redondant avec le chemin parcouru, on liste son contenu ici.
        if len(entries) == 1 and entries[0]["is_dir"]:
            kind, payload = build_dir(ctx, entries[0]["href"], fs_dir, crumbs,
                                      depth + 1,
                                      fetched=dir_listings.get(entries[0]["href"],
                                                             _NOT_FETCHED))
            if kind == "files":
                # Aplatie : build_dir n'a rien écrit. On trie pour remettre les
                # volumes .7z dans l'ordre.
                payload.sort(key=_row_sort_key)
                _emit(ctx, fs_dir, crumbs, payload)
                prune_subdirs(fs_dir, keep=())
            # Sinon, build_dir a déjà écrit fs_dir.
            return
        _write_dir(ctx, fs_dir, crumbs, entries, [], depth, dir_listings=dir_listings)
        return

    level = levels[0]
    groups, labels = {}, {}
    for e in entries:
        term, label = level.key(e)
        labels.setdefault(term, label)
        groups.setdefault(term, []).append(e)

    used, rows = set(), []
    present = set(groups)
    for term in sorted(groups, key=lambda t: level.sort_key(t, present, product_id),
                       reverse=level.reverse):
        sslug = slug(term, used)
        label = labels[term]
        grp = groups[term]
        _build_grouped(ctx, os.path.join(fs_dir, sslug),
                       _descend(crumbs, label), grp, levels[1:], depth + 1,
                       product_id=product_id, dir_listings=dir_listings)
        # Pas de colonne formats sur le niveau format lui-même.
        formats = None if level.name == "format" else _group_formats(grp)
        rows.append(_nav_row(label, sslug + "/", formats,
                             _group_bytes(grp, dir_listings)))
    _emit(ctx, fs_dir, crumbs, rows, table=render.nav_table)
    prune_subdirs(fs_dir, keep={r["href"].rstrip("/") for r in rows})


def _emit(ctx, fs_dir, crumbs, rows, *, table=render.listing_table):
    """Écrit le index.html d'un dossier : lien vers le parent, puis la table
    (listing_table par défaut, nav_table pour un niveau de rangement)."""
    body = ""
    if len(crumbs) > 1:
        body += '<a class="up" href="../">↑ Dossier parent</a>'
    body += table(rows)
    ctx.write_page(fs_dir, crumbs[-1][0], body, render.breadcrumb(crumbs))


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
