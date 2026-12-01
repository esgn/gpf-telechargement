"""Rendu HTML : gabarit de page, feuille de style partagée (style.css) et fragments
(tables, fiche produit, encart cloud-native, cartes).

Le gabarit utilise string.Template, que les accolades d'un corps HTML ne gênent
pas, contrairement à str.format."""

from __future__ import annotations

import html
import os
import shutil
from dataclasses import dataclass, field
from string import Template

from .api import log
from .cloud import DirectAccess
from .model import fmt_date, human_size


@dataclass(frozen=True)
class ListingRow:
    """Ligne de listing_table : un fichier, ou un sous-dossier (is_dir)."""
    name: str
    href: str
    is_dir: bool = False
    date: str = ""
    size: int | None = None
    md5: str | None = None


@dataclass(frozen=True)
class NavRow:
    """Ligne de nav_table : un dossier de navigation, décrit par ses formats et la
    taille totale de son contenu."""
    name: str
    href: str
    formats: list[str] | None = None    # None : colonne sans objet (page d'un format)
    size: int | None = None
    date: str = ""


@dataclass
class Card:
    """Carte d'un produit, sur l'accueil et sur la page de son thème."""
    id: str                             # dossier du produit dans celui du thème
    title: str
    summary: str = ""
    update: str = ""
    order: int = 0                      # rang dans la grille ; à égalité, catalogue
    retired: bool = False
    cloud_native: bool = False
    producers: list[dict] = field(default_factory=list)   # [{name, logo}] du catalogue

# --------------------------------------------------------------------------- #
# Fichiers statiques de gpf/static : style.css, copié à la racine du site, et les
# scripts, insérés dans les pages.
# --------------------------------------------------------------------------- #

_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


def _script(name: str) -> str:
    """Balise <script> du fichier `name` de gpf/static, sans son indentation, ses
    lignes vides ni ses lignes de commentaire."""
    with open(os.path.join(_STATIC_DIR, name), encoding="utf-8") as f:
        lines = [line.strip() for line in f]
    code = "\n".join(line for line in lines if line and not line.startswith("//"))
    return f"<script>{code}</script>"


_THEME_INIT = _script("theme-init.js")          # dans <head>, avant l'affichage
_THEME_TOGGLE = ('<button id="theme-toggle" type="button"'
                 ' aria-label="Basculer le thème clair/sombre"'
                 ' title="Basculer le thème clair/sombre"></button>'
                 + _script("theme-toggle.js"))
_CODE_COPY_JS = _script("code-copy.js")

_PAGE = Template("""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<link rel="icon" type="image/svg+xml" href="$favicon_href">
<title>$title</title>
$theme_init<link rel="stylesheet" href="$css_href">
</head>
<body>
<div class="top-actions">$repo_link$theme_toggle</div>
$crumbs<main>
$body
</main>
$footer
$code_copy
$analytics
</body>
</html>
""")


# --------------------------------------------------------------------------- #
# Assemblage de page + fragments
# --------------------------------------------------------------------------- #

def esc(s) -> str:
    """Échappe une valeur pour insertion dans du HTML (texte ou attribut)."""
    return html.escape(str(s), quote=True)


# Logo GitHub (Octicons), de la couleur du lien ; c'est le lien qui porte l'aria-label.
_GITHUB_ICON = (
    '<svg viewBox="0 0 16 16" width="1.4em" height="1.4em" fill="currentColor"'
    ' aria-hidden="true"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59'
    '.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23'
    '-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87'
    '.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82'
    '-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0'
    ' 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27'
    '.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2'
    ' 0 .21.15.46.55.38A8.013 8.013 0 0 0 16 8c0-4.42-3.58-8-8-8z"/></svg>')


def render_repo_link(repo_url: str) -> str:
    """Icône GitHub vers le dépôt, en haut à droite de chaque page ; rien si
    `repo_url` est vide."""
    if not repo_url:
        return ""
    return (f'<a class="repo-link" href="{esc(repo_url)}" target="_blank"'
            f' rel="noopener" aria-label="Code source sur GitHub"'
            f' title="Code source sur GitHub">{_GITHUB_ICON}</a>')


_GOATCOUNTER_OPTOUT_JS = _script("goatcounter-optout.js")


def render_goatcounter(host: str) -> str:
    """Comptage GoatCounter de l'instance `host`, avec son bouton de refus ; rien si
    `host` est vide."""
    if not host:
        return ""
    h = esc(host)
    return (_GOATCOUNTER_OPTOUT_JS +
            f'<script data-goatcounter="https://{h}/count"'
            f' async src="//{h}/count.js"></script>')


def render_footer(footer_md: str, generated: str) -> str:
    """Bloc <footer> : « Généré le <generated>. » puis le texte Markdown du pied de
    page."""
    prefix = f"Généré le {esc(generated)}. " if generated else ""
    return f"<footer>{prefix}{md_to_html_inline(footer_md)}</footer>"


def md_to_html_inline(md: str) -> str:
    """Markdown converti en HTML, sans le <p> englobant s'il n'y a qu'un paragraphe."""
    from .markdown import to_html
    html_out = to_html(md).strip()
    if html_out.startswith("<p>") and html_out.endswith("</p>") and html_out.count("<p>") == 1:
        html_out = html_out[3:-4]
    return html_out


STYLESHEET = "style.css"   # nom du CSS partagé, à la racine du site
ROBOTS = "robots.txt"      # fichier robots servi à la racine du site
FAVICON = "favicon.svg"    # icône SVG servie à la racine du site


def write_stylesheet(out_dir: str) -> None:
    """Écrit style.css à la racine du site : un fichier unique que le navigateur met
    en cache, plutôt qu'un CSS répété dans des milliers de pages."""
    os.makedirs(out_dir, exist_ok=True)
    shutil.copyfile(os.path.join(_STATIC_DIR, STYLESHEET), os.path.join(out_dir, STYLESHEET))


# Les moteurs de recherche restent autorisés, pour lire le « noindex » de chaque page
# qui empêche l'indexation. Les robots d'IA sont bloqués, s'ils respectent le fichier.
_ROBOTS_TXT = """\
# Crawlers d'IA / entraînement (respect volontaire)
User-agent: GPTBot
User-agent: OAI-SearchBot
User-agent: ChatGPT-User
User-agent: ClaudeBot
User-agent: anthropic-ai
User-agent: Google-Extended
User-agent: CCBot
User-agent: PerplexityBot
User-agent: Bytespider
User-agent: Amazonbot
User-agent: Applebot-Extended
User-agent: Meta-ExternalAgent
Disallow: /

User-agent: *
Disallow:
"""


def write_robots(out_dir: str) -> None:
    """Écrit robots.txt à la racine du site."""
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, ROBOTS), "w", encoding="utf-8") as f:
        f.write(_ROBOTS_TXT)


# Favicon : flèche de téléchargement blanche sur la couleur d'accent du site.
_FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
  <rect width="32" height="32" rx="7" fill="#0b57d0"/>
  <g fill="none" stroke="#ffffff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">
    <path d="M16 7 V19"/>
    <path d="M10.5 14.5 L16 20 L21.5 14.5"/>
    <path d="M8 24.5 H24"/>
  </g>
</svg>
"""


def write_favicon(out_dir: str) -> None:
    """Écrit la favicon SVG à la racine du site (une seule fois)."""
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, FAVICON), "w", encoding="utf-8") as f:
        f.write(_FAVICON_SVG)


def write_page(fs_dir: str, title: str, body: str, *, crumbs: str,
               footer: str, out_dir: str, repo_link: str = "",
               analytics: str = "") -> None:
    """Écrit `fs_dir`/index.html. `out_dir`, racine du site, sert aux chemins
    relatifs vers style.css et la favicon."""
    os.makedirs(fs_dir, exist_ok=True)
    rel = os.path.relpath(fs_dir, out_dir)     # "." à la racine, "a/b" en profondeur
    depth = 0 if rel == os.curdir else len(rel.split(os.sep))
    css_href = "../" * depth + STYLESHEET
    favicon_href = "../" * depth + FAVICON
    page = _PAGE.substitute(title=esc(title), css_href=css_href,
                            favicon_href=favicon_href, body=body,
                            crumbs=crumbs, footer=footer, repo_link=repo_link,
                            theme_init=_THEME_INIT, theme_toggle=_THEME_TOGGLE,
                            code_copy=_CODE_COPY_JS, analytics=analytics)
    with open(os.path.join(fs_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(page)


def breadcrumb(crumbs: list[tuple[str, int]]) -> str:
    """Fil d'Ariane. `crumbs` : [(libellé, crans à remonter)], 0 pour la page
    courante, non cliquable."""
    parts = []
    for label, up in crumbs:
        if up > 0:
            parts.append(f'<a href="{"../" * up}">{esc(label)}</a>')
        else:
            parts.append(f'<span aria-current="page">{esc(label)}</span>')
    return '<nav class="crumbs" aria-label="Fil d\'Ariane">' + " / ".join(parts) + "</nav>"


def listing_table(rows: list[ListingRow]) -> str:
    """Table de fichiers et dossiers, `rows` déjà triés. Les data-label servent
    d'en-têtes de colonne sur mobile, où le CSS empile les lignes."""
    trs = []
    for r in rows:
        cls = ' class="dir"' if r.is_dir else ""
        name = f'<a href="{esc(r.href)}"{cls}>{esc(r.name)}</a>'
        size = "" if r.is_dir else human_size(r.size)
        md5 = f"<code>{esc(r.md5)}</code>" if r.md5 else ""
        trs.append(
            f"<tr><td>{name}</td>"
            f'<td data-label="Modifié le">{esc(fmt_date(r.date))}</td>'
            f'<td class="num" data-label="Taille">{size}</td>'
            f'<td class="md5">{md5}</td></tr>')
    return (
        '<div class="scroll"><table class="listing">'
        "<thead><tr><th>Nom</th><th>Modifié le</th><th>Taille</th><th>MD5</th></tr></thead>"
        f'<tbody>{"".join(trs)}</tbody></table></div>')


def nav_table(rows: list[NavRow]) -> str:
    """Table de dossiers de navigation. Une colonne n'apparaît que si au moins une
    ligne la renseigne."""
    show_date = any(r.date for r in rows)
    show_formats = any(r.formats for r in rows)
    show_size = any(r.size is not None for r in rows)
    head = ["<th>Nom</th>"]
    if show_date:
        head.append("<th>Modifié le</th>")
    if show_formats:
        head.append("<th>Formats disponibles</th>")
    if show_size:
        head.append("<th>Taille</th>")
    trs = []
    for r in rows:
        # class="dir" : mêmes repères visuels (📁 + « / ») que les dossiers du listing.
        cells = [f'<td><a href="{esc(r.href)}" class="dir">{esc(r.name)}</a></td>']
        if show_date:
            cells.append(f'<td data-label="Modifié le">{esc(fmt_date(r.date))}</td>')
        if show_formats:
            fmts = ", ".join(esc(f) for f in (r.formats or []))
            cells.append(f'<td class="formats" data-label="Formats disponibles">{fmts}</td>')
        if show_size:
            size = human_size(r.size) if r.size is not None else ""
            cells.append(f'<td class="num" data-label="Taille">{size}</td>')
        trs.append(f"<tr>{''.join(cells)}</tr>")
    return (
        '<div class="scroll"><table class="listing">'
        f'<thead><tr>{"".join(head)}</tr></thead>'
        f'<tbody>{"".join(trs)}</tbody></table></div>')


# Emoji de chaque lien de spécification, selon son champ « type » dans le catalogue.
SPEC_ICONS = {
    "contenu": "📄",      # descriptif de contenu
    "livraison": "📦",    # descriptif de livraison
    "fiche": "📋",        # fiche produit / présentation
    "guide": "📖",        # guide d'utilisation
    "tutoriel": "🧪",     # tutoriel technique
    "interface": "🖱️",    # interface interactive de téléchargement
    "carte": "🗺️",        # carte / emprise
    "explorateur": "🧭",   # explorateur interactif du produit (ex. BD TOPO Explorer)
}
_SPEC_ICON_DEFAULT = "📄"


def _spec_icon(spec: dict) -> str:
    """Emoji d'une spec ; celui par défaut si le type est vide, ou inconnu (signalé,
    probablement une faute de frappe)."""
    t = spec.get("type") or ""
    if not t:
        return _SPEC_ICON_DEFAULT
    if t not in SPEC_ICONS:
        log(f"  ! type de spec inconnu « {t} » (label : {spec.get('label', '')!r})")
        return _SPEC_ICON_DEFAULT
    return SPEC_ICONS[t]


def product_header(product) -> str:
    """En-tête d'une fiche produit : titre, bandeau si le produit est arrêté (motif
    repris du champ `update`), résumé, liens de spécification."""
    out = [f"<h1>{esc(product.title or product.id)}</h1>"]
    if getattr(product, "retired", False):
        motif = f" — {esc(product.update)}" if product.update else ""
        out.append('<p class="retired-banner" role="note"><strong>Produit '
                   f"arrêté</strong> : ce jeu de données n'est plus mis à "
                   f"jour{motif}.</p>")
    if product.summary:
        out.append(f'<p class="lead">{esc(product.summary)}</p>')
    if product.specs:
        items = "".join(
            f'<li><a href="{esc(s["url"])}" target="_blank" rel="noopener">'
            f'<span class="spec-icon" aria-hidden="true">{_spec_icon(s)}</span> '
            f'{esc(s["label"])}</a></li>'
            for s in product.specs)
        out.append(f'<h2>Spécifications</h2><ul class="specs">{items}</ul>')
    return "".join(out)


_CLOUD_COPY_JS = _script("cloud-copy.js")


# Le CSS des onglets (.cloud-tab-radio:nth-of-type) n'en prévoit que ce nombre.
MAX_CLOUD_TABS = 4


def _cloud_tabs(intro: str, tabs: list[tuple[str, str]] | None) -> str:
    """Tutos en onglets sans JS (boutons radio cachés et :checked), repliés dans un
    <details>. `tabs` : [(libellé, HTML)] de split_sections, tronqué à
    MAX_CLOUD_TABS. "" s'il n'y a aucun onglet."""
    if not tabs:
        return ""
    tabs = tabs[:MAX_CLOUD_TABS]
    controls, panels = [], []
    for i, (label, body) in enumerate(tabs):
        checked = " checked" if i == 0 else ""
        controls.append(
            f'<input type="radio" name="cloud-tuto" id="cloud-tab-{i}"'
            f' class="cloud-tab-radio"{checked}>'
            f'<label for="cloud-tab-{i}" class="cloud-tab-label">{esc(label)}</label>')
        panels.append(f'<div class="cloud-tab-panel">{body}</div>')
    intro_html = f'<div class="cloud-tuto-intro">{intro}</div>' if intro else ""
    tabs_html = ('<div class="cloud-tabs">' + "".join(controls)
                 + '<div class="cloud-tab-panels">' + "".join(panels) + "</div></div>")
    return ('<details class="cloud-tuto"><summary>Comment interroger ces couches&nbsp;?'
            '</summary><div class="cloud-tuto-body">' + intro_html + tabs_html
            + "</div></details>")


def cloud_block(access: DirectAccess, *, help_url: str = "", tuto_intro: str = "",
                tuto_tabs: list[tuple[str, str]] | None = None) -> str:
    """Encart « Accès direct pour l'analyse », replié, en haut de la fiche : formats,
    tutos en onglets, puis table des couches avec un bouton « Copier » par format (ces
    fichiers de plusieurs Gio s'interrogent à distance, on ne les télécharge pas)."""
    # (clé de c.urls, libellé affiché, suffixé « (SOZip) » pour un format zippé).
    labels = [(f.label, f"{f.label} (SOZip)" if f.sozip else f.label)
              for f in access.formats]

    meta = [", ".join(esc(disp) for _, disp in labels)]
    if access.zone_label:
        meta.append(esc(access.zone_label))
    meta.append("un fichier par couche")
    if access.edition:
        meta.append("dernière édition " + esc(access.edition))

    # Une ligne par couche, une colonne par format (un tiret si la couche y manque).
    head = "<th>Couche</th>" + "".join(f"<th>{esc(disp)}</th>" for _, disp in labels)
    trs = []
    for c in access.layers:
        cells = [f'<td>{esc(c.name)}</td>']
        for key, disp in labels:
            url = c.urls.get(key)
            if url:
                cells.append(
                    f'<td data-label="{esc(disp)}"><a class="cloud-copy"'
                    f' href="{esc(url)}"'
                    f' title="Copier l\'URL {esc(disp)}">Copier</a></td>')
            else:
                cells.append(f'<td class="cloud-none" data-label="{esc(disp)}">—</td>')
        trs.append(f"<tr>{''.join(cells)}</tr>")
    table = ('<div class="scroll"><table class="listing cloud-layers">'
             f'<thead><tr>{head}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>')

    how = ('<p class="cloud-how">Interrogez la donnée à distance avec DuckDB, GDAL '
           "ou Pyarrow : seuls les objets que vous filtrez (par emprise ou par attribut) "
           "sont rapatriés, jamais le fichier entier. "
           "Données interrogeables via le <a href=\"https://cartes.gouv.fr/aide/fr/partenaires/ign/generalites-ign/actualites/2026-06-flatgeobuf-geoparquet/\" target=\"_blank\" rel=\"noopener\">service de téléchargement partiel</a>.")
    if help_url:
        how += (f' <a href="{esc(help_url)}" target="_blank" rel="noopener">'
                "exemples et tutoriels</a>.")
    how += "</p>"

    n = len(access.layers)
    tuto = _cloud_tabs(tuto_intro, tuto_tabs)
    return (
        '<details class="cloud-dt">'
        '<summary><span class="cloud-bolt" aria-hidden="true">⚡</span>'
        '<span class="cloud-sum"><strong>Accès direct pour l\'analyse</strong> : '
        "interroger la donnée à distance, sans tout télécharger</span>"
        '<span class="cloud-tag">Cloud-native</span>'
        '<span class="cloud-disclose" aria-hidden="true"></span></summary>'
        '<div class="cloud-body">'
        f'<p class="cloud-meta">{" · ".join(meta)}</p>'
        f"{how}"
        f"{tuto}"
        f'<details class="cloud-couches"><summary>Couches disponibles ({n})</summary>'
        f"{table}</details>"
        "</div>"
        f"{_CLOUD_COPY_JS}"
        "</details>")


def _producer_badge(producers: list[dict], up: str) -> str:
    """Badge des producteurs d'une carte : le logo de chacun, ou son nom s'il n'en a
    pas. `up` mène de la page à la racine du site, où se trouve assets/."""
    if not producers:
        return ""
    parts = []
    for p in producers:
        name = esc(p["name"])
        if p["logo"]:
            src = esc(f"{up}assets/{p['logo']}")
            parts.append(f'<img src="{src}" alt="{name}" loading="lazy">')
        else:
            parts.append(f"<span>{name}</span>")
    return f'<span class="producer">{"".join(parts)}</span>'


def _card_grid(cards: list[Card], *, prefix: str = "", up: str = "") -> str:
    """Grille de cartes triées par `order`. `prefix` précède le lien de chaque carte ;
    `up` mène de la page à la racine du site, pour les logos."""
    items = []
    for c in sorted(cards, key=lambda c: c.order):
        li_cls = ' class="retired"' if c.retired else ""
        a_cls = "card card--retired" if c.retired else "card"
        flag = '<span class="retired-flag">Arrêté</span>' if c.retired else ""
        head = ('<span class="card-head">'
                + f"<strong>{esc(c.title)}</strong>"
                + _producer_badge(c.producers, up)
                + "</span>")
        cloud = ('<span class="cloud-badge" title="Interrogeable à distance '
                 '(GeoParquet, FlatGeoBuf), sans tout télécharger">⚡ Cloud-native</span>'
                 if c.cloud_native else "")
        summary = (f'<span class="summary">{esc(c.summary)}</span>'
                   if c.summary else "")
        update = (f'<span class="update">Mise à jour&nbsp;: {esc(c.update)}</span>'
                  if c.update else "")
        href = esc(f"{prefix}{c.id}/")
        items.append(f'<li{li_cls}><a class="{a_cls}" href="{href}">'
                     + flag + head + cloud + summary + update + "</a></li>")
    return f'<ul class="grid">{"".join(items)}</ul>'


def home_body(sections: list[dict], *, site_title: str, intro: str,
              help_url: str, help_text: str = "", help_link_label: str = "") -> str:
    """Page d'accueil. `sections` : [{id, label, href, cards}], une par thème, dans
    l'ordre ; les liens des cartes partent de `href`. `intro` et le bloc d'aide sont
    omis s'ils sont vides."""
    out = [f"<h1>{esc(site_title)}</h1>"]
    if intro:
        out.append(f'<p class="lead">{esc(intro)}</p>')
    # Sommaire : ancres vers les sections de cette page (le titre de section, lui,
    # mène à la page du thème).
    if len(sections) > 1:
        links = "".join(f'<a href="#{esc(sec["id"])}">{esc(sec["label"])}</a>'
                         for sec in sections)
        out.append(f'<nav class="theme-nav" aria-label="Thèmes">{links}</nav>')
    for sec in sections:
        out.append(
            f'<section class="theme"><h2 id="{esc(sec["id"])}">'
            f'<a href="{esc(sec["href"])}">{esc(sec["label"])}</a></h2>'
            f'{_card_grid(sec["cards"], prefix=sec["href"])}</section>')
    if help_text:
        link = (f' <a href="{esc(help_url)}">{esc(help_link_label)}</a>'
                if help_link_label else "")
        out.append(f'<hr><p class="meta">{esc(help_text)}{link}.</p>')
    return "".join(out)


def theme_body(label: str, cards: list[Card]) -> str:
    """Page d'un thème, /<thème>/ : ses produits en grille."""
    return f"<h1>{esc(label)}</h1>{_card_grid(cards, up='../')}"


def unavailable_body(feed_url: str) -> str:
    """Corps de secours quand un feed est temporairement inaccessible au build."""
    return ('<p>Contenu temporairement indisponible lors de la dernière '
            f'génération. Source&nbsp;: <a href="{esc(feed_url)}" target="_blank" '
            f'rel="noopener">{esc(feed_url)}</a>.</p>')


def oversized_body(feed_url: str, total: int) -> str:
    """Corps pour un dossier trop volumineux pour être déplié (garde-fou)."""
    return (f"<p>Cette ressource contient <strong>{total}</strong> entrées : trop "
            "volumineuse pour être dépliée ici. Consultez-la directement via son "
            f'<a href="{esc(feed_url)}" target="_blank" rel="noopener">flux de '
            f'téléchargement</a>.</p>')
