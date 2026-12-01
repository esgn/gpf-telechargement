"""Détection de dérive (--check) : compare le catalogue aux ressources des deux
services, pour le tenir à jour quand l'IGN ajoute ou retire des ressources."""

from __future__ import annotations

from .api import Client, fetch_capabilities, log
from .catalogue import Catalogue
from .cloud import has_surfaced_format
from .model import resource_id


def check_drift(client: Client, catalogue: Catalogue) -> int:
    """Affiche les écarts entre le catalogue et les deux services, sans rien
    construire. Renvoie 1 si le service de téléchargement est inaccessible, 0 sinon :
    les écarts et une panne du service chunk sont seulement signalés."""
    url = catalogue.services["download"]
    resources = fetch_capabilities(client, url, label="catalogue de téléchargement")
    if resources is None:
        return 1

    live = {resource_id(e): (e["title"] or resource_id(e)) for e in resources}
    # Les pages éditoriales n'ont pas de ressource dans l'API.
    editorial = {p.id for p in catalogue.products if p.page}
    known = {p.id for p in catalogue.products} - editorial
    included = {p.id for p in catalogue.included()} - editorial

    new = sorted(live.keys() - known - editorial)
    missing = sorted(known - live.keys())
    orphan = sorted(included - live.keys())

    log(f"\n--- Dérive catalogue local ↔ {url} ---")
    log(f"  catalogue : {len(known)} produit(s) déclaré(s), "
        f"{len(included)} inclus ; API : {len(live)} ressource(s).")
    _section("nouveaux dans l'API, absents du catalogue",
             [f"{i}  « {live[i]} »" for i in new])
    _section("au catalogue mais disparus de l'API", missing)
    _section("inclus mais introuvables (généreront une page vide au build)", orphan)
    if not (new or missing or orphan):
        log("  ✓ catalogue aligné avec l'API.")

    _check_cloud_drift(client, catalogue)
    return 0


def _check_cloud_drift(client: Client, catalogue: Catalogue) -> None:
    """Volet cloud-native : signale les `cloud_native` qui ne résolvent plus et les
    ressources chunk que le catalogue n'utilise pas encore. Même critère que le
    build : la ressource doit annoncer un format surfacé (has_surfaced_format).
    Seuls les produits inclus et non éditoriaux sont considérés."""
    url = catalogue.services["chunk"]
    resources = fetch_capabilities(client, url, label="service cloud-native (chunk)")
    if resources is None:
        return

    live = {resource_id(e): e for e in resources}
    declared = {p.cloud_native: p.id for p in catalogue.included()
                if p.cloud_native and not p.page}

    log(f"\n--- Dérive cloud-native ↔ {url} ---")
    log(f"  catalogue : {len(declared)} produit(s) à accès direct ; "
        f"service chunk : {len(live)} ressource(s).")
    broken = sorted(cn for cn in declared
                    if cn not in live or not has_surfaced_format(live[cn]))
    unref = sorted(rid for rid in live
                   if rid not in declared and has_surfaced_format(live[rid]))
    _section("« cloud_native » déclaré(s) mais non résolu(s) (absent ou sans format cloud-native)",
             [f"{cn}  (produit « {declared[cn]} »)" for cn in broken])
    _section("ressource(s) chunk cloud-native non référencée(s) (accès direct possible à câbler)",
             [f"{rid}  « {live[rid]['title'] or rid} »" for rid in unref])
    if not (broken or unref):
        log("  ✓ accès direct aligné avec le service chunk.")


def _section(title: str, items: list[str]) -> None:
    if items:
        log(f"\n  {len(items)} {title} :")
        for it in items:
            log(f"      {it}")
