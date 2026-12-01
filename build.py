#!/usr/bin/env python3
"""Génère le site statique de téléchargement des données de la Géoplateforme :
produits par thème, une fiche par produit, et l'arborescence de ses fichiers sur
data.geopf.fr. Bibliothèque standard uniquement, Python 3.11 ou plus.

    python build.py                          # reconstruction complète dans ./site
    python build.py --only ADMIN-EXPRESS     # un seul produit
    python build.py --only-theme admin       # un seul thème
    python build.py --check                  # écarts entre catalogue et API, sans build
    python build.py --cloud-only BDTOPO      # encart cloud-native seul, sans crawl
    python -m unittest                       # tests, sans réseau
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from gpf import cloud, render
from gpf.api import Client, fetch_capabilities, log
from gpf.catalogue import Catalogue, CatalogueError, load_catalogue
from gpf.crawl import Ctx, FailFast, build_dir, prune_subdirs
from gpf.markdown import split_sections, to_html
from gpf.model import fmt_datetime, resource_id, slug
from gpf.rules import uncurated_formats
from gpf.validate import check_drift

DEFAULT_CATALOGUE = "catalogue.jsonc"
DEFAULT_OUT = "site"
ASSETS_DIR = "assets"        # copié tel quel dans <out>/assets
PAGES_DIR = "pages"          # Markdown des pages éditoriales
TUTOS_DIR = "tutos"          # tutos/<id>.md : tutos de l'encart cloud-native
PRIVACY_SLUG = "confidentialite"  # pages/confidentialite.md, publiée à /confidentialite/
# Repère après lequel _prepend_body insère l'en-tête produit ; doit suivre render._PAGE.
_MAIN_TAG = "<main>\n"
# Marqueurs de l'encart cloud-native dans une fiche, que --cloud-only remplace.
_CLOUD_START = "<!--cloud-native:start-->"
_CLOUD_END = "<!--cloud-native:end-->"


def _section_card(product, title: str, cat: Catalogue,
                  cloud_native: bool = False) -> dict:
    """Carte d'un produit pour l'accueil et les pages de thème (cf. _cards)."""
    return {"id": product.id, "title": title, "summary": product.summary,
            "update": product.update, "order": product.order,
            "retired": product.retired, "cloud_native": cloud_native,
            "producers": cat.resolve_producers(product)}


def _product_crumbs(theme_label: str, title: str) -> list[tuple[str, int]]:
    """Fil d'Ariane d'une page /<theme>/<produit>/."""
    return [("Accueil", 2), (theme_label, 1), (title, 0)]


def _filtered_out(only: str | None, only_theme: str | None,
                  product_id: str, theme: str) -> bool:
    """Vrai si --only ou --only-theme exclut ce produit du build ; sa carte reste
    dans la navigation."""
    return bool((only and only != product_id)
                or (only_theme and only_theme != theme))


def _warn_uncurated_formats(ctx: Ctx, resources: list[dict]) -> None:
    """Signale les codes de format absents de rules.FORMAT_LABELS. Ils sont lus au
    capabilities, donc tous vérifiés, même avec --only."""
    codes = {c for r in resources for c in r.get("fmt_all", ())}
    for code in sorted(uncurated_formats(codes)):
        log(f"  ⚠ format « {code} » exposé par le service mais sans libellé curé "
            f"(repli sur l'API) — à ajouter dans rules.FORMAT_LABELS.")
        ctx.warnings.append(f"format « {code} » sans libellé curé (rules.FORMAT_LABELS)")


def _fetch_chunk_live(ctx: Ctx, cat: Catalogue) -> dict:
    """Ressources du service chunk, par id. {} si aucun produit inclus n'a d'accès
    direct, ou si le service ne répond pas : le build continue alors sans badges ni
    encarts."""
    if not any(p.cloud_native for p in cat.included()):
        return {}
    resources = fetch_capabilities(ctx.client, cat.services["chunk"],
                                   label="service cloud-native (chunk)")
    if resources is None:
        ctx.warnings.append("service cloud-native (chunk) inaccessible "
                            "— badges et encarts d'accès direct omis")
        return {}
    return {resource_id(e): e for e in resources}


def _cloud_tuto(product_id: str) -> tuple[str, list[tuple[str, str]]]:
    """Tutos d'un produit (tutos/<id>.md) découpés en onglets, ou ("", []) sans
    fichier."""
    path = os.path.join(TUTOS_DIR, f"{product_id}.md")
    if not os.path.isfile(path):
        return "", []
    with open(path, encoding="utf-8") as f:
        return split_sections(f.read())


def _cloud_block(ctx: Ctx, resource_entry: dict, product, site: dict) -> str:
    """HTML de l'encart d'accès direct d'un produit : couches lues sur le service
    chunk, puis tutos. "" si aucune couche n'est exploitable (signalé)."""
    layers = cloud.fetch_product_layers(ctx.client, resource_entry, product.cloud_edition)
    if not layers:
        rid = resource_id(resource_entry)
        log(f"  ! « {product.id} » : ressource cloud-native « {rid} » sans couche "
            "exploitable au build — encart omis.")
        ctx.warnings.append(f"{product.id} : cloud-native sans couche exploitable ({rid})")
        return ""
    # Formats annoncés mais injoignables : absents de l'encart, et signalés.
    if layers.get("degraded"):
        fmts = ", ".join(layers["degraded"])
        log(f"  ! « {product.id} » : format(s) cloud-native injoignable(s) au build "
            f"({fmts}) — retiré(s) de l'encart.")
        ctx.warnings.append(f"{product.id} : format(s) cloud injoignable(s) au build ({fmts})")
    # Édition épinglée introuvable : repli sur la plus récente, signalé.
    if product.cloud_edition and all(
            f["edition"] != product.cloud_edition for f in layers["formats"]):
        log(f"  ! « {product.id} » : édition cloud épinglée « {product.cloud_edition} » "
            "introuvable — repli sur la plus récente.")
        ctx.warnings.append(f"{product.id} : cloud_edition « {product.cloud_edition} » "
                            "introuvable (repli dernière édition)")
    tuto_intro, tuto_tabs = _cloud_tuto(product.id)
    # Sections en trop : tronquées par render._cloud_tabs, signalées ici.
    if len(tuto_tabs) > render.MAX_CLOUD_TABS:
        log(f"  ! « {product.id} » : tuto à {len(tuto_tabs)} sections pour "
            f"{render.MAX_CLOUD_TABS} onglets affichables — sections en trop tronquées.")
        ctx.warnings.append(f"{product.id} : tuto à {len(tuto_tabs)} sections, "
                            f"tronqué à {render.MAX_CLOUD_TABS} onglets")
    return render.cloud_block(layers, help_url=site["cloud_help_url"],
                              tuto_intro=tuto_intro, tuto_tabs=tuto_tabs)


def run_build(cat: Catalogue, out_dir: str, only: str | None,
              only_theme: str | None, rps: float, workers: int = 8,
              fail_fast: bool = False) -> int:
    """Reconstruit le site en re-crawlant chaque produit inclus.

    Avec `only` ou `only_theme`, seul ce produit ou ce thème est crawlé et rien n'est
    purgé ; l'accueil et les pages de thème sont quand même régénérés en entier. Avec
    `fail_fast`, le build s'arrête à la première erreur fatale, sans écrire les pages
    communes."""
    t0 = time.monotonic()
    site = cat.site
    client = Client(rps=rps, workers=workers)
    resources = fetch_capabilities(client, cat.services["download"],
                                   label="catalogue de téléchargement")
    if resources is None:
        return 1
    live = {resource_id(e): e for e in resources}

    # Heure de Paris, quel que soit le fuseau du runner.
    now_paris = datetime.now(ZoneInfo("Europe/Paris"))
    generated = f"{fmt_datetime(now_paris.isoformat())} (heure de Paris)"
    footer = render.render_footer(site["footer"], generated)
    repo_link = render.render_repo_link(site["repo_url"])
    analytics = render.render_goatcounter(site["goatcounter"])
    ctx = Ctx(client, out_dir, footer, repo_link, analytics,
              max_entries=site["max_entries"], workers=workers, fail_fast=fail_fast)
    _warn_uncurated_formats(ctx, resources)
    chunk_live = _fetch_chunk_live(ctx, cat)

    sections: dict[str, list[dict]] = {}   # cartes par thème
    keep_themes: set[str] = set()
    built = 0
    aborted = False                        # arrêt par --fail-fast

    for product in cat.included():
        # 1. Ressource API du produit ; une page éditoriale n'en a pas.
        entry = None
        if not product.page:
            entry = live.get(product.id)
            if entry is None:
                log(f"  ! « {product.id} » inclus mais absent de l'API — ignoré.")
                continue

        # 2. Carte du produit, enregistrée même si --only l'exclut : la navigation
        #    reste complète.
        theme = cat.resolve_theme(product)
        theme_dir = slug(theme)
        title = product.title or (entry and entry["title"]) or product.id
        keep_themes.add(theme_dir)
        # Accès direct annoncé par le capabilities ; le badge est retiré plus bas si
        # l'encart se révèle vide.
        cloud_entry = (chunk_live.get(product.cloud_native)
                       if product.cloud_native and not product.page else None)
        has_cloud = bool(cloud_entry and cloud.has_surfaced_format(cloud_entry))
        card = _section_card(product, title, cat, has_cloud)
        sections.setdefault(theme, []).append(card)

        # 3. Construction, sauf si un filtre exclut le produit.
        if _filtered_out(only, only_theme, product.id, theme):
            continue
        log(f"+ {title}")
        prod_dir = os.path.join(out_dir, theme_dir, product.id)
        # FailFast peut remonter de n'importe quelle profondeur du crawl.
        try:
            if product.page:
                _build_page(ctx, product, prod_dir, title, cat.theme_label(theme))
            else:
                cloud_html = (_cloud_block(ctx, cloud_entry, product, site)
                              if has_cloud else "")
                if has_cloud and not cloud_html:
                    card["cloud_native"] = False
                _build_product(ctx, product, entry, prod_dir, title,
                               cat.theme_label(theme), cloud_html)
        except FailFast as stop:
            log(f"\n--fail-fast : arrêt sur « {product.id} » après "
                f"{built} produit(s) complet(s) — {stop}")
            aborted = True
            break
        built += 1

    # Pages et fichiers communs, sauf après --fail-fast : le build échoue de toute façon.
    if not aborted:
        if not only and not only_theme:
            prune_subdirs(out_dir, keep_themes)
        _copy_assets(out_dir)
        render.write_stylesheet(out_dir)
        render.write_robots(out_dir)
        render.write_favicon(out_dir)
        _write_theme_pages(ctx, cat, sections)
        _write_home(ctx, cat, sections)
        _write_privacy_page(ctx)

    elapsed = time.monotonic() - t0
    eff_rps = client.requests / elapsed if elapsed else 0.0
    log(f"\n{'Interrompu' if aborted else 'Terminé'} : {built} produit(s) construit(s), "
        f"{ctx.pages} page(s), {client.requests} requête(s) en {elapsed/60:.1f} min "
        f"({eff_rps:.1f} req/s effectif).")
    if client.rate_limits:
        log(f"  Rate-limit : {client.rate_limits} réponse(s) 429, "
            f"{client.rate_limit_wait:.1f}s d'attente mur global.")
    if client.retries:
        log(f"  Réessais : {client.retries} échec(s) transitoire(s) (5xx/timeout/réseau), "
            f"{client.retry_wait:.1f}s de backoff cumulé.")

    if ctx.warnings:
        log(f"\nAvertissements ({len(ctx.warnings)}) :")
        for w in ctx.warnings:
            log(f"  - {w}")

    if ctx.errors:
        # Site incomplet : l'échec empêche sa publication.
        log(f"\nERREURS FATALES ({len(ctx.errors)}) :")
        for e in ctx.errors:
            log(f"  - {e}")
        return 1

    return 0


def _build_product(ctx: Ctx, product, entry, prod_dir, title, theme_label,
                   cloud_html: str = "") -> None:
    """Fiche produit : crawl de l'arborescence, puis insertion en haut de la page de
    l'en-tête du produit et de l'encart `cloud_html`."""
    build_dir(ctx, entry["href"], prod_dir, _product_crumbs(theme_label, title), depth=1)
    cloud_section = f"{_CLOUD_START}{cloud_html}{_CLOUD_END}" if cloud_html else ""
    header = render.product_header(product) + cloud_section + "<hr>"
    _prepend_body(os.path.join(prod_dir, "index.html"), header)


def _splice_cloud(page: str, inner: str) -> str | None:
    """Remplace le contenu entre les marqueurs cloud-native d'une page par `inner`.
    None si les marqueurs manquent."""
    i = page.find(_CLOUD_START)
    j = page.find(_CLOUD_END)
    if i < 0 or j < 0 or j < i:
        return None
    return page[:i] + _CLOUD_START + inner + _CLOUD_END + page[j + len(_CLOUD_END):]


def _patch_cloud(ctx: Ctx, product, resource_entry: dict, prod_dir: str, site: dict) -> bool:
    """Régénère l'encart cloud-native d'une fiche déjà construite, sans re-crawler.
    Renvoie False, sans rien écrire, si la fiche ou ses marqueurs manquent."""
    index = os.path.join(prod_dir, "index.html")
    if not os.path.isfile(index):
        log(f"  ! « {product.id} » : fiche absente ({index}) — construire la fiche une fois "
            f"d'abord : python build.py --only {product.id}")
        ctx.warnings.append(f"{product.id} : fiche absente (build complet requis)")
        return False
    with open(index, encoding="utf-8") as f:
        page = f.read()
    patched = _splice_cloud(page, _cloud_block(ctx, resource_entry, product, site))
    if patched is None:
        log(f"  ! « {product.id} » : marqueurs cloud-native absents (fiche construite avant "
            f"cette option) — reconstruire la fiche une fois : python build.py --only {product.id}")
        ctx.warnings.append(f"{product.id} : marqueurs cloud absents (build complet requis)")
        return False
    with open(index, "w", encoding="utf-8") as f:
        f.write(patched)
    return True


def run_cloud_only(cat: Catalogue, out_dir: str, only: str | None,
                   rps: float, workers: int = 8) -> int:
    """Régénère seulement les encarts cloud-native des fiches existantes (`only` : un
    produit, ou None pour tous) et style.css. L'accueil, les pages de thème et le
    gabarit ne sont pas touchés."""
    t0 = time.monotonic()
    site = cat.site
    client = Client(rps=rps, workers=workers)
    ctx = Ctx(client, out_dir, footer="", workers=workers)
    targets = [p for p in cat.included()
               if p.cloud_native and (not only or p.id == only)]
    if only and not targets:
        log(f"ERREUR : « {only} » n'est pas un produit à accès direct (champ « cloud_native »).")
        return 2

    chunk_live = _fetch_chunk_live(ctx, cat)
    render.write_stylesheet(out_dir)          # pour les retouches de CSS
    if not chunk_live:
        # {} : aucun produit concerné, ou service injoignable.
        if targets:
            log("Service cloud-native indisponible — aucun encart régénéré.")
            return 1
        log("Aucun produit à accès direct dans le catalogue — rien à régénérer.")
        return 0

    patched = 0
    for product in targets:
        entry = chunk_live.get(product.cloud_native)
        if not entry or not cloud.has_surfaced_format(entry):
            log(f"  ! « {product.id} » : « {product.cloud_native} » sans accès direct exploitable — ignoré.")
            ctx.warnings.append(f"{product.id} : cloud_native introuvable/sans format ({product.cloud_native})")
            continue
        prod_dir = os.path.join(out_dir, slug(cat.resolve_theme(product)), product.id)
        if _patch_cloud(ctx, product, entry, prod_dir, site):
            patched += 1
            log(f"~ {product.title or product.id} : encart cloud-native régénéré")

    log(f"\nTerminé : {patched}/{len(targets)} encart(s) régénéré(s), "
        f"{client.requests} requête(s) en {time.monotonic() - t0:.1f}s "
        f"(arbres de téléchargement NON re-crawlés).")
    if ctx.warnings:
        log(f"\nAvertissements ({len(ctx.warnings)}) :")
        for w in ctx.warnings:
            log(f"  - {w}")
    return 0 if patched or not targets else 1


def _build_page(ctx: Ctx, product, prod_dir, title, theme_label) -> None:
    """Page éditoriale : pages/<product.page> converti en HTML. Lève CatalogueError
    si le fichier manque."""
    md_path = os.path.join(PAGES_DIR, product.page)
    if not os.path.isfile(md_path):
        raise CatalogueError(
            f"« {product.id} » : page « {md_path} » introuvable "
            f"(créez le fichier ou corrigez le champ « page »).")
    with open(md_path, encoding="utf-8") as f:
        body = to_html(f.read())
    crumbs = render.breadcrumb(_product_crumbs(theme_label, title))
    ctx.write_page(prod_dir, title, body, crumbs)


def _prepend_body(index_path: str, html_fragment: str) -> None:
    """Insère `html_fragment` juste après <main> dans une page déjà écrite. Lève une
    erreur si le repère manque, plutôt que de perdre l'en-tête en silence."""
    with open(index_path, encoding="utf-8") as f:
        page = f.read()
    if _MAIN_TAG not in page:
        raise RuntimeError(f"repère {_MAIN_TAG!r} absent de {index_path} "
                           "(gabarit render._PAGE modifié ?)")
    page = page.replace(_MAIN_TAG, _MAIN_TAG + html_fragment + "\n", 1)
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(page)


def _cards(entries: list[dict], prefix: str, depth: int = 0) -> list[dict]:
    """Cartes prêtes à afficher, triées par `order` (ordre du catalogue à égalité).
    `prefix` précède les liens ; `depth` (0 pour l'accueil, 1 pour une page de thème)
    sert aux chemins relatifs des logos."""
    up = "../" * depth
    return [{"href": f'{prefix}{e["id"]}/', "title": e["title"],
             "summary": e["summary"], "update": e.get("update", ""),
             "retired": e.get("retired", False),
             "cloud_native": e.get("cloud_native", False),
             "producers": _card_producers(e.get("producers"), up)}
            for e in sorted(entries, key=lambda e: e["order"])]


def _card_producers(producers: list[dict] | None, up: str) -> list[dict]:
    """Producteurs d'une carte, logos en chemin relatif depuis la page (`up`)."""
    return [{"name": p["name"],
             "logo": f"{up}assets/{p['logo']}" if p["logo"] else ""}
            for p in (producers or [])]


def _write_theme_pages(ctx: Ctx, cat: Catalogue, sections) -> None:
    """Une page d'index par thème (ses produits en grille) sous /<theme>/."""
    for theme_id, label in cat.themes_in_display_order():
        entries = sections.get(theme_id)
        if not entries:
            continue
        crumbs = render.breadcrumb([("Accueil", 1), (label, 0)])
        ctx.write_page(os.path.join(ctx.out_dir, slug(theme_id)),
                       label, render.theme_body(label, _cards(entries, "", depth=1)),
                       crumbs)


def _write_home(ctx: Ctx, cat: Catalogue, sections) -> None:
    site = cat.site
    ordered = []
    for theme_id, label in cat.themes_in_display_order():
        entries = sections.get(theme_id)
        if not entries:
            continue
        ordered.append({"id": theme_id, "label": label,
                        "href": f"{slug(theme_id)}/",
                        "cards": _cards(entries, f"{slug(theme_id)}/")})
    body = render.home_body(ordered, site_title=site["title"],
                            intro=site["intro"], help_url=site["official_help_url"],
                            help_text=site["help_text"],
                            help_link_label=site["help_link_label"])
    ctx.write_page(ctx.out_dir, site["title"], body, crumbs="")


def _write_privacy_page(ctx: Ctx) -> None:
    """Page « Confidentialité et mentions légales » à la racine du site
    (/confidentialite/) : pages/confidentialite.md converti en HTML."""
    with open(os.path.join(PAGES_DIR, f"{PRIVACY_SLUG}.md"), encoding="utf-8") as f:
        body = to_html(f.read())
    title = "Confidentialité et mentions légales"
    ctx.write_page(os.path.join(ctx.out_dir, PRIVACY_SLUG), title, body,
                   render.breadcrumb([("Accueil", 1), (title, 0)]))


def _copy_assets(out_dir: str) -> None:
    """Copie ./assets dans <out>/assets, en remplaçant la copie précédente."""
    dest = os.path.join(out_dir, ASSETS_DIR)
    if not os.path.isdir(ASSETS_DIR):
        shutil.rmtree(dest, ignore_errors=True)
        return
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(ASSETS_DIR, dest)


def _parse_args(argv=None) -> argparse.Namespace:
    """Lit la ligne de commande et refuse les combinaisons d'options invalides
    (sortie en code 2)."""
    p = argparse.ArgumentParser(description="Générateur du site de téléchargement Géoplateforme.")
    p.add_argument("--catalogue", default=DEFAULT_CATALOGUE, help="fichier catalogue (défaut : catalogue.jsonc)")
    p.add_argument("--out", default=DEFAULT_OUT, help="dossier de sortie (défaut : site)")
    p.add_argument("--only", metavar="ID", help="ne construire que ce produit (test ; ne purge pas le reste)")
    p.add_argument("--only-theme", metavar="THEME", dest="only_theme",
                   help="ne construire que ce thème, par id (test ; ne purge pas le reste)")
    p.add_argument("--check", action="store_true", help="rapport de dérive catalogue ↔ API, sans rien construire")
    p.add_argument("--cloud-only", nargs="?", const="", default=None, metavar="ID", dest="cloud_only",
                   help="régénère SEULEMENT l'encart cloud-native (sans re-crawler l'arbre de "
                        "téléchargement) : ID = un produit, ou vide = tous les produits à accès direct")
    p.add_argument("--requests-per-second", type=float, default=10, dest="rps", help="débit visé (défaut : 10)")
    p.add_argument("--workers", type=int, default=8, dest="workers",
                   help="nombre de requêtes de crawl en parallèle (défaut : 8)")
    p.add_argument("--fail-fast", action="store_true", dest="fail_fast",
                   help="s'arrêter au 1er feed en erreur fatale sans dérouler le reste du "
                        "crawl (un build en échec ne publie rien de toute façon) ; défaut : "
                        "collecter toutes les erreurs avant d'échouer")
    args = p.parse_args(argv)

    if args.only and args.only_theme:
        p.error("--only et --only-theme sont exclusifs (un produit OU un thème).")

    if args.cloud_only is not None and (args.only or args.only_theme or args.check):
        p.error("--cloud-only ne se combine pas avec --only / --only-theme / --check.")

    if args.workers < 1:
        p.error("--workers doit être ≥ 1.")

    return args


def main(argv=None) -> int:
    args = _parse_args(argv)

    try:
        cat = load_catalogue(args.catalogue)
    except CatalogueError as e:
        log(f"ERREUR catalogue : {e}")
        return 2

    # Vérifiable seulement une fois le catalogue chargé.
    if args.only_theme:
        valid = {tid for tid, _ in cat.themes_in_display_order()}
        if args.only_theme not in valid:
            log(f"ERREUR : thème « {args.only_theme} » inconnu. "
                f"Thèmes disponibles : {', '.join(sorted(valid))}.")
            return 2

    if args.check:
        client = Client(rps=args.rps, workers=args.workers)
        return check_drift(client, cat)

    if args.cloud_only is not None:
        return run_cloud_only(cat, args.out, args.cloud_only or None, args.rps, args.workers)

    return run_build(cat, args.out, args.only, args.only_theme, args.rps, args.workers,
                     args.fail_fast)


if __name__ == "__main__":
    sys.exit(main())
