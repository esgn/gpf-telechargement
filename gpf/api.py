"""Client HTTP de la Géoplateforme : débit global plafonné (l'API limite chaque IP à
10 requêtes par seconde), réessais et pagination des flux Atom."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import email.utils
import gzip
import random
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from typing import NamedTuple

from .atom import FeedPage, parse_feed
from .model import Entry

# Le pare-feu de data.geopf.fr renvoie 403 au User-Agent par défaut de urllib et à
# tout User-Agent contenant « bot ».
_HEADERS = {
    "User-Agent": "geopf-index/1.0 (+https://github.com/esgn/gpf-telechargement)",
    "Accept": "application/atom+xml, application/xml, */*",
}

_BACKOFF_CAP = 60.0   # secondes, avant aléa


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


class Listing(NamedTuple):
    """Toutes les entrées d'un flux, pages réunies. `complete` est faux si une page
    autre que la première a échoué."""
    total: int              # nombre d'entrées annoncé par le flux
    updated: str
    entries: list[Entry]
    complete: bool


def _parse_retry_after(headers) -> float | None:
    """Délai en secondes demandé par l'en-tête Retry-After (nombre de secondes ou
    date HTTP), ou None s'il est absent ou illisible."""
    if headers is None:
        return None
    raw = headers.get("Retry-After")
    if not raw:
        return None
    raw = raw.strip()
    if raw.isdigit():
        return float(raw)
    try:
        dt = email.utils.parsedate_to_datetime(raw)
    except (ValueError, TypeError):
        return None
    delay = dt.timestamp() - time.time()
    return delay if delay > 0 else None


def _backoff(attempt: int) -> float:
    """Délai exponentiel plafonné, avec ±50 % d'aléa pour que des workers en échec
    au même moment ne réessaient pas ensemble."""
    base = min(_BACKOFF_CAP, 2.0 ** attempt)
    return base * random.uniform(0.5, 1.5)


class Client:
    """Client HTTP limité à `rps` requêtes par seconde, tous threads confondus.

    Réessaie jusqu'à `max_retries` fois sur 429, 5xx, timeout, erreur réseau et 404 :
    le catalogue de l'API se met à jour progressivement, et une ressource listée peut
    répondre 404 le temps d'une publication. Renvoie None une fois les essais
    épuisés ; l'appelant décide si c'est fatal.

    Un 429 pose une pause commune à tous les workers jusqu'à la fin du Retry-After :
    si les autres continuaient, le blocage de l'API ne retomberait jamais."""

    def __init__(self, rps: float = 10, timeout: int = 30,
                 max_retries: int = 8, page_size: int = 50, workers: int = 8):
        # Borné à ]0, 10] : l'API plafonne à 10 requêtes/s par IP.
        rps = min(10.0, rps) if rps and rps > 0 else 10.0
        self.min_interval = 1.0 / rps
        self.timeout = timeout
        self.max_retries = max_retries
        self.page_size = page_size       # 50 au plus côté API
        self.workers = max(1, workers)
        self.requests = 0
        self.rate_limits = 0          # réponses 429
        self.rate_limit_wait = 0.0    # secondes de pause commune
        self.retries = 0              # réessais après 5xx, timeout ou erreur réseau
        self.retry_wait = 0.0         # secondes d'attente, additionnées sur les workers
        self._last = 0.0
        self._retry_until = 0.0       # fin de la pause commune (time.monotonic)
        self._throttle_lock = threading.Lock()

    def _pause_all(self, delay: float) -> None:
        """Repousse la pause commune d'au moins `delay` secondes, sans jamais la
        raccourcir. `rate_limit_wait` ne compte que l'allongement effectif : deux 429
        simultanés ne comptent pas double."""
        with self._throttle_lock:
            now = time.monotonic()
            new_until = now + delay
            self.rate_limit_wait += max(0.0, new_until - max(self._retry_until, now))
            self._retry_until = max(self._retry_until, new_until)

    def _backoff_sleep(self, attempt: int) -> None:
        """Attente avant réessai après 5xx, timeout ou erreur réseau, propre à chaque
        worker. Rien après le dernier essai, puisque aucun réessai ne suit."""
        if attempt >= self.max_retries - 1:
            return
        delay = _backoff(attempt)
        with self._throttle_lock:
            self.retries += 1
            self.retry_wait += delay
        time.sleep(delay)

    def _wait_for_slot(self) -> None:
        """Attend son tour de départ : fin de la pause commune, puis intervalle
        minimal depuis la requête précédente. Le verrou reste pris pendant l'attente,
        c'est voulu : les départs sont espacés pour tous les threads, qui attendent
        ensuite leurs réponses en parallèle."""
        with self._throttle_lock:
            wall = self._retry_until - time.monotonic()
            if wall > 0:
                time.sleep(wall)
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.requests += 1

    def _get(self, url: str) -> bytes | None:
        last_cause = "cause inconnue"   # pour le message d'échec final
        for attempt in range(self.max_retries):
            self._wait_for_slot()
            try:
                req = urllib.request.Request(url, headers=_HEADERS)
                req.add_header("Accept-Encoding", "gzip")
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = resp.read()
                    # urllib ne décompresse pas lui-même une réponse gzip.
                    if resp.headers.get("Content-Encoding") == "gzip":
                        data = gzip.decompress(data)
                    return data
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    # Pause commune : Retry-After s'il est fourni, sinon backoff.
                    # « Retry-After: 0 » est valide, d'où le test à None.
                    last_cause = f"HTTP 429 {e.reason}"
                    with self._throttle_lock:
                        self.rate_limits += 1
                    ra = _parse_retry_after(e.headers)
                    self._pause_all(ra if ra is not None else _backoff(attempt))
                    continue
                if e.code == 404 or 500 <= e.code < 600:
                    # 404 compris : voir la docstring de Client.
                    last_cause = f"HTTP {e.code} {e.reason}"
                    self._backoff_sleep(attempt)
                    continue
                log(f"  ! HTTP {e.code} {e.reason} sur {url}")
                return None
            except (TimeoutError, socket.timeout):
                last_cause = f"timeout ({self.timeout}s)"
                self._backoff_sleep(attempt)
            except urllib.error.URLError as e:
                last_cause = f"URLError: {e.reason}"    # DNS, connexion refusée, TLS…
                self._backoff_sleep(attempt)
            except (ConnectionError, OSError) as e:
                last_cause = f"{type(e).__name__}: {e}"
                self._backoff_sleep(attempt)
        log(f"  ! échec définitif après {self.max_retries} essais "
            f"(dernière cause : {last_cause}) : {url}")
        return None

    def feed(self, feed_url: str, page: int = 1) -> FeedPage | None:
        """Une page d'un flux, ou None si elle est inaccessible ou que son XML est
        invalide."""
        sep = "&" if "?" in feed_url else "?"
        data = self._get(f"{feed_url}{sep}page={page}&limit={self.page_size}")
        if data is None:
            return None
        try:
            return parse_feed(data)
        except ET.ParseError as e:
            log(f"  ! XML invalide ({e}) sur {feed_url} (page {page})")
            return None

    def all_entries(self, feed_url: str, parallel: bool = True) -> Listing | None:
        """Toutes les entrées d'un flux, ou None si sa première page échoue.

        Les pages 2 et suivantes partent en parallèle si `parallel`. Passer
        parallel=False quand l'appel tourne déjà dans un worker (crawl._fetch_dirs),
        pour ne pas imbriquer deux pools : le débit est plafonné de toute façon."""
        first = self.feed(feed_url, page=1)
        if first is None:
            return None
        entries = list(first.entries)
        rest = range(2, first.pagecount + 1)

        # Pages concaténées dans l'ordre d'arrivée : les appelants trient eux-mêmes.
        if parallel and rest:
            workers = min(self.workers, len(rest))
            with ThreadPoolExecutor(max_workers=workers) as executor:
                results = as_completed(executor.submit(self.feed, feed_url, p)
                                       for p in rest)
                pages = [f.result() for f in results]
        else:
            pages = (self.feed(feed_url, page=p) for p in rest)

        complete = True
        for page in pages:
            if page is None:
                complete = False
                continue
            entries.extend(page.entries)

        # Un écart avec le total annoncé, sans page en échec, trahit une anomalie de l'API.
        if complete and len(entries) != first.total:
            log(f"  ! {feed_url} : {len(entries)} entrées collectées "
                f"pour {first.total} annoncées (flux Atom)")
        return Listing(first.total, first.updated, entries, complete)


def fetch_capabilities(client: Client, base_url: str, *,
                       label: str = "catalogue") -> list[Entry] | None:
    """Ressources d'un service (niveau capabilities), ou None si la liste est
    inaccessible ou incomplète : une liste tronquée ferait disparaître des produits.
    L'appelant décide si c'est fatal ; `label` nomme le service dans les messages."""
    listing = client.all_entries(base_url + "/capabilities")
    if listing is None:
        log(f"  ! {label} inaccessible.")
        return None
    if not listing.complete:
        log(f"  ! {label} partiellement récupéré (une page a échoué).")
        return None
    return listing.entries
