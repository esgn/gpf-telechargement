"""Chargement et validation du catalogue éditorial (catalogue.jsonc).

L'API ne fournit ni titre affichable, ni thème, ni description, ni liens de
spécification : ces informations sont maintenues dans le catalogue et jointes aux
ressources par leur `id`."""

from __future__ import annotations

import json
import re

# Thème des produits inclus sans thème valide, pour qu'ils restent dans la navigation.
FALLBACK_THEME = "autres"
FALLBACK_THEME_LABEL = "Autres jeux de données"

# Réglages facultatifs du bloc « site », avec la valeur qui désactive l'option quand
# ils sont absents. site.title, lui, est obligatoire.
SITE_OPTIONS = {
    "intro": "", "official_help_url": "", "help_text": "", "help_link_label": "",
    "footer": "", "repo_url": "", "goatcounter": "", "max_entries": 0,
    "cloud_help_url": "",
}


class CatalogueError(Exception):
    """Catalogue absent, JSON invalide, ou contenu incohérent."""


def _as_id_list(value) -> list[str]:
    """Normalise le champ « producer » (une chaîne ou une liste) en liste d'ids, sans
    vides ni doublons, dans l'ordre déclaré."""
    if not value:
        return []
    raw = [value] if isinstance(value, str) else list(value)
    seen, out = set(), []
    for v in raw:
        v = (v or "").strip() if isinstance(v, str) else ""
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


class Product:
    __slots__ = ("id", "title", "theme", "summary", "update", "specs", "include",
                 "order", "producers", "retired", "page", "cloud_native",
                 "cloud_edition")

    def __init__(self, raw: dict):
        if not isinstance(raw, dict) or not raw.get("id"):
            raise CatalogueError(f"produit sans « id » : {raw!r}")
        self.id: str = raw["id"]
        self.title: str = raw.get("title") or ""
        self.theme: str = raw.get("theme") or ""
        self.summary: str = raw.get("summary") or ""
        self.update: str = raw.get("update") or ""
        self.include: bool = raw.get("include", True)
        # Produit arrêté : reste publié, avec un badge et un bandeau.
        self.retired: bool = raw.get("retired", False)
        # Page éditoriale : fichier Markdown de pages/, publié à la place d'un crawl.
        self.page: str = raw.get("page") or ""
        # Id de la ressource sur le service chunk, souvent différent de celui du
        # produit (BDTOPO_PQT pour BDTOPO).
        self.cloud_native: str = raw.get("cloud_native") or ""
        # Édition à privilégier pour l'accès direct ; vide pour la plus récente.
        self.cloud_edition: str = raw.get("cloud_edition") or ""
        self.order: int = raw.get("order", 100)
        self.producers: list[str] = _as_id_list(raw.get("producer"))
        # « type » choisit l'emoji du lien (render.SPEC_ICONS) ; vide pour le défaut.
        self.specs = [
            {"label": s.get("label") or s["url"], "url": s["url"],
             "type": s.get("type") or ""}
            for s in raw.get("specs", []) if isinstance(s, dict) and s.get("url")
        ]


class Catalogue:
    def __init__(self, site: dict, services: dict[str, str], themes: list[dict],
                 products: list[Product], producers: dict[str, dict] | None = None):
        self.site = site
        self.services = services                  # URL de base : download, chunk
        self.themes = themes                      # dans l'ordre d'affichage
        self.products = products
        self.producers = producers or {}          # id : {name, logo}
        self._by_id = {p.id: p for p in products}
        self._theme_labels = {t["id"]: t["label"] for t in themes}

    def get(self, product_id: str) -> Product | None:
        return self._by_id.get(product_id)

    def included(self) -> list[Product]:
        return [p for p in self.products if p.include]

    def resolve_producers(self, product: Product) -> list[dict]:
        """Producteurs d'un produit ([{name, logo}], dans l'ordre déclaré). Un id
        inconnu est ignoré."""
        return [self.producers[pid] for pid in product.producers
                if pid in self.producers]

    def theme_label(self, theme_id: str) -> str:
        return self._theme_labels.get(theme_id, FALLBACK_THEME_LABEL)

    def resolve_theme(self, product: Product) -> str:
        """Thème effectif d'un produit : le sien s'il est déclaré, sinon FALLBACK_THEME."""
        return product.theme if product.theme in self._theme_labels else FALLBACK_THEME

    def themes_in_display_order(self) -> list[tuple[str, str]]:
        """(id, label) des thèmes dans l'ordre du catalogue, plus FALLBACK_THEME s'il
        sert à un produit inclus."""
        order = [(t["id"], t["label"]) for t in self.themes]
        if any(self.resolve_theme(p) == FALLBACK_THEME for p in self.included()):
            order.append((FALLBACK_THEME, FALLBACK_THEME_LABEL))
        return order


# Trois motifs, lus de gauche à droite : une chaîne JSON (gardée, ce qui protège les
# « // » et virgules qu'elle contient), un commentaire « // » ou une virgule finale
# (retirés). Le « *+ » possessif lit un commentaire jusqu'au bout de sa ligne : sans
# lui, un « // }, » après une virgule la ferait passer pour finale.
_JSONC = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|,(?=(?:\s|//[^\n]*+)*[}\]])')


def strip_json_comments(text: str) -> str:
    """Retire les commentaires `//` et les virgules finales d'un JSON annoté à la
    main, sans toucher aux chaînes."""
    return _JSONC.sub(lambda m: m[0] if m[0].startswith('"') else "", text)


def load_catalogue(path: str) -> Catalogue:
    """Charge et valide le catalogue. Lève CatalogueError si le fichier est absent ou
    invalide, si un id est dupliqué, si un thème ou un producteur est inconnu, ou si
    le titre du site ou l'URL d'un service manque."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read()
    except OSError as e:
        raise CatalogueError(f"catalogue introuvable : {path} ({e})") from e
    try:
        data = json.loads(strip_json_comments(raw))
    except json.JSONDecodeError as e:
        raise CatalogueError(f"JSON invalide dans {path} : {e}") from e

    themes = data.get("themes", [])
    for t in themes:
        if not isinstance(t, dict) or not t.get("id") or not t.get("label"):
            raise CatalogueError(f"thème mal formé (id et label requis) : {t!r}")
    known = {t["id"] for t in themes}

    producers: dict[str, dict] = {}
    for pr in data.get("producers", []):
        if not isinstance(pr, dict) or not pr.get("id") or not pr.get("name"):
            raise CatalogueError(f"producteur mal formé (id et name requis) : {pr!r}")
        if pr["id"] in producers:
            raise CatalogueError(f"producteur dupliqué : « {pr['id']} »")
        producers[pr["id"]] = {"name": pr["name"], "logo": pr.get("logo") or ""}

    products = [Product(p) for p in data.get("products", [])]

    seen: set[str] = set()
    for p in products:
        if p.id in seen:
            raise CatalogueError(f"produit dupliqué : « {p.id} »")
        seen.add(p.id)
        if p.include and p.theme and p.theme not in known:
            raise CatalogueError(
                f"« {p.id} » : thème inconnu « {p.theme} » "
                f"(déclarez-le dans themes[] ou laissez-le vide pour « {FALLBACK_THEME} »)")
        if p.include:
            for pid in p.producers:
                if pid not in producers:
                    raise CatalogueError(
                        f"« {p.id} » : producteur inconnu « {pid} » "
                        f"(déclarez-le dans producers[] ou laissez-le vide)")

    site = {**SITE_OPTIONS, **data.get("site", {})}
    if not site.get("title"):
        raise CatalogueError("titre du site manquant (site.title)")

    services = {}
    for name in ("download", "chunk"):
        service = (data.get("services") or {}).get(name)
        url = service.get("base_url") if isinstance(service, dict) else ""
        if not url:
            raise CatalogueError(f"URL du service « {name} » manquante "
                                 f"(services.{name}.base_url)")
        services[name] = url

    return Catalogue(site, services, themes, products, producers)
