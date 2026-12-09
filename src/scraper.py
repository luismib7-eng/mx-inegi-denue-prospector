"""Async client for INEGI's official DENUE API v1 (Directorio Estadístico Nacional de Unidades Económicas).

Source verification (2026-12-09, from a browser in Mexico; the cloud build proxy blocks *.inegi.org.mx):

* Docs: https://www.inegi.org.mx/servicios/api_denue.html ("Guía para desarrolladores"). Parameters go in the path:
    Buscar/{condicion}/{lat},{lon}/{metros}/{token}                 radius search, max 5,000 m, NOT paged
    BuscarEntidad/{condicion}/{entidad 01-32|00}/{reg_ini}/{reg_fin}/{token}    paged by record numbers
    Nombre/{nombre o razón social}/{entidad 01-32|00}/{reg_ini}/{reg_fin}/{token}  paged by record numbers
    Ficha/{id}/{token}
  "condicion" searches name, razón social, street, colonia, SCIAN class, state, municipality and locality;
  several words are comma-separated; "todos" = every establishment.
* Responses are a JSON array of objects with string values: CLEE, Id, Nombre, Razon_social, Clase_actividad,
  Estrato ("0 a 5 personas" ... "251 y más personas"), Tipo_vialidad, Calle, Num_Exterior, Num_Interior, Colonia,
  CP, Ubicacion ("LOCALIDAD, Municipio, ENTIDAD"), Telefono, Correo_e, Sitio_internet, Tipo, Longitud, Latitud
  (+ a few shopping-centre / industrial-corridor fields that differ per method).
* Checked live with a dummy token: the API answers HTTP 200, Content-Type text/plain, body
  "No autorizado. Utilice una clave válida." (BuscarEntidad) / "No Autorizado, utilice una clave valida." (Buscar).
  So errors must be detected from the body, not the status code.
* The CLEE embeds the 6-digit SCIAN class at positions 6-11 (e.g. 01001 462112 003932 -> 462112, which matches
  CLASE_ACTIVIDAD_ID in the documented BuscarAreaAct example).

The token is a secret: it is only ever placed in the request path and is redacted from every message.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import random
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from urllib.parse import quote

import httpx

from .models import EMPLOYEE_STRATA, ActorInput, BusinessLead, SearchMode

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)  # httpx logs full URLs (with the token) at INFO
logging.getLogger("httpcore").setLevel(logging.WARNING)

BASE_URL = "https://www.inegi.org.mx/app/api/denue/v1/consulta/"
PAGE_SIZE = 50
MAX_SCAN_ROWS = 20000  # hard cap of DENUE rows read per run when client-side filters discard rows
CACHE_TTL_S = 24 * 3600
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
MX_TZ = timezone(timedelta(hours=-6), name="CST")  # Guadalajara / CDMX (no DST since 2022)

USER_AGENT = "mx-inegi-denue-prospector/1.0 (+https://apify.com)"


class DenueError(RuntimeError):
    """DENUE did not give a usable answer."""


class DenueAuthError(DenueError):
    """The INEGI token was rejected ("No autorizado")."""


class Cache(Protocol):
    async def get(self, key: str) -> Any: ...
    async def set(self, key: str, value: Any) -> None: ...


def now_mx() -> datetime:
    return datetime.now(MX_TZ).replace(microsecond=0)


def redact(text: str, token: str | None) -> str:
    if token:
        text = text.replace(token, "***").replace(quote(token, safe=""), "***")
    return text


def _seg(value: str) -> str:
    return quote(value, safe=",")


def build_path(method: str, *parts: str | int) -> str:
    """Path WITHOUT the token (safe to log and to use as cache key)."""
    return method + "/" + "/".join(_seg(str(p)) for p in parts)


def make_client(timeout: float = 30.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=15.0),
        headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"},
        follow_redirects=True,
        http2=False,
    )


class KvCache:
    """Apify Key-Value Store cache with TTL. Keys are hashes of the token-free path."""

    def __init__(self, store: Any, ttl_s: int = CACHE_TTL_S) -> None:
        self.store = store
        self.ttl_s = ttl_s

    @staticmethod
    def _key(path: str) -> str:
        return "DENUE-" + hashlib.sha1(path.encode("utf-8")).hexdigest()

    async def get(self, key: str) -> Any:
        rec = await self.store.get_value(self._key(key))
        if isinstance(rec, dict) and time.time() - rec.get("t", 0) < self.ttl_s:
            return rec.get("rows")
        return None

    async def set(self, key: str, value: Any) -> None:
        await self.store.set_value(self._key(key), {"t": time.time(), "rows": value})


class DenueClient:
    def __init__(self, http: httpx.AsyncClient, token: str, cache: Cache | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, max_retries: int = 4,
                 base_url: str = BASE_URL) -> None:
        if not token:
            raise DenueAuthError("No INEGI DENUE token configured")
        self.http = http
        self._token = token
        self.cache = cache
        self.sleep = sleep
        self.max_retries = max_retries
        self.base_url = base_url
        self.requests_made = 0
        self.cache_hits = 0

    def __repr__(self) -> str:  # never expose the token
        return f"DenueClient(requests_made={self.requests_made})"

    async def get_rows(self, path: str) -> list[dict]:
        if self.cache is not None:
            try:
                cached = await self.cache.get(path)
            except Exception as exc:  # cache problems must never break a run
                log.warning("Cache read failed: %s", type(exc).__name__)
                cached = None
            if cached is not None:
                self.cache_hits += 1
                return cached
        rows = await self._fetch(path)
        if self.cache is not None:
            try:
                await self.cache.set(path, rows)
            except Exception as exc:
                log.warning("Cache write failed: %s", type(exc).__name__)
        return rows

    async def _fetch(self, path: str) -> list[dict]:
        url = f"{self.base_url}{path}/{_seg(self._token)}"
        last = ""
        for attempt in range(self.max_retries + 1):
            if attempt:
                delay = min(2 ** (attempt - 1), 16) + random.uniform(0, 0.5)
                log.warning("DENUE %s: %s, retry %d/%d in %.1fs", path, last, attempt, self.max_retries, delay)
                await self.sleep(delay)
            self.requests_made += 1
            try:
                resp = await self.http.get(url)
            except httpx.HTTPError as exc:
                last = redact(f"{type(exc).__name__}: {exc}", self._token)[:200]
                continue
            if resp.status_code in RETRY_STATUS:
                last = f"HTTP {resp.status_code}"
                continue
            if resp.status_code != 200:
                raise DenueError(f"DENUE {path}: HTTP {resp.status_code}")
            return parse_body(resp.text, path, self._token)
        raise DenueError(f"DENUE {path}: gave up after {self.max_retries + 1} attempts ({last})")

    async def radius(self, keyword: str, lat: float, lon: float, meters: int) -> list[dict]:
        return await self.get_rows(build_path("Buscar", keyword, f"{lat:.8f},{lon:.8f}", meters))

    async def state_page(self, keyword: str, state: str, start: int, end: int) -> list[dict]:
        return await self.get_rows(build_path("BuscarEntidad", keyword, state, start, end))

    async def name_page(self, name: str, state: str, start: int, end: int) -> list[dict]:
        return await self.get_rows(build_path("Nombre", name, state, start, end))


def parse_body(text: str, path: str, token: str | None = None) -> list[dict]:
    body = (text or "").strip().lstrip("﻿")
    if not body:
        return []
    try:
        data = json.loads(body)
    except ValueError:
        low = body.lower()
        if "autorizad" in low or "clave v" in low:
            raise DenueAuthError("INEGI rejected the DENUE token (No autorizado). Check INEGI_DENUE_TOKEN / inegiToken.")
        if "no se encontr" in low or "sin resultados" in low or "no hay" in low:
            return []
        # Undocumented plain-text answer: treat as no results but surface it (token-free, truncated).
        log.warning("DENUE %s answered non-JSON text: %r", path, redact(body, token)[:160])
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise DenueError(f"DENUE {path}: unexpected JSON type {type(data).__name__}")
    return [r for r in data if isinstance(r, dict)]


# ---------------------------------------------------------------- normalization

_EMPTY = {"", "NINGUNO", "NINGUNA", "NULL", "NONE", "N/A", "NA", "-", "0"}


def clean(value: Any) -> str | None:
    if value is None:
        return None
    s = " ".join(str(value).split())
    return None if s.upper() in _EMPTY else s


def normalize_stratum(raw: Any) -> str | None:
    """'0 a 5 personas' -> '0-5', '251 y más personas' -> '251+'."""
    s = clean(raw)
    if not s:
        return None
    nums = [int(n) for n in re.findall(r"\d+", s)]
    if not nums:
        return None
    for key, (_, lo, hi) in EMPLOYEE_STRATA.items():
        if nums[0] == lo and (hi is None or len(nums) < 2 or nums[1] == hi):
            return key
    return s


def normalize_phone(raw: Any) -> str | None:
    s = clean(raw)
    if not s:
        return None
    first = re.split(r"[/;,]| y | Y |EXT", s)[0]
    digits = re.sub(r"\D", "", first)
    if digits.startswith("52") and len(digits) == 12:
        digits = digits[2:]
    return digits if len(digits) >= 7 else None


def normalize_email(raw: Any) -> str | None:
    s = clean(raw)
    if not s:
        return None
    s = re.split(r"[\s;,]+", s.lower())[0]
    return s if re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z0-9.-]+", s) else None


def normalize_website(raw: Any) -> str | None:
    s = clean(raw)
    if not s:
        return None
    s = s.split()[0].lower().rstrip("/")
    return s if "." in s else None


def to_float(raw: Any) -> float | None:
    try:
        f = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return None if f == 0 or math.isnan(f) else f


def build_address(row: dict) -> str | None:
    parts = [clean(row.get("Tipo_vialidad")), clean(row.get("Calle"))]
    ext = clean(row.get("Num_Exterior"))
    if ext:
        parts.append(ext)
    inner = clean(row.get("Num_Interior"))
    if inner:
        parts.append(f"INT {inner}")
    addr = " ".join(p for p in parts if p)
    return addr or None


def scian_code(row: dict) -> str | None:
    code = clean(row.get("CLASE_ACTIVIDAD_ID"))
    if code and code.isdigit():
        return code
    clee = clean(row.get("CLEE")) or ""
    return clee[5:11] if len(clee) >= 11 and clee[5:11].isdigit() else None


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def parse_row(row: dict, scraped_at: str, distance_m: float | None = None) -> BusinessLead:
    return BusinessLead(
        clee=clean(row.get("CLEE")),
        establishment_id=str(row.get("Id") or "").strip(),
        business_name=clean(row.get("Nombre")),
        legal_name=clean(row.get("Razon_social")),
        scian_activity=clean(row.get("Clase_actividad")),
        scian_code=scian_code(row),
        employee_stratum=normalize_stratum(row.get("Estrato")),
        address=build_address(row),
        neighborhood=clean(row.get("Colonia")),
        postal_code=clean(row.get("CP")),
        city_state=clean(row.get("Ubicacion")),
        phone=normalize_phone(row.get("Telefono")),
        email=normalize_email(row.get("Correo_e")),
        website=normalize_website(row.get("Sitio_internet")),
        latitude=to_float(row.get("Latitud")),
        longitude=to_float(row.get("Longitud")),
        distance_meters=round(distance_m) if distance_m is not None else None,
        scraped_at=scraped_at,
    )


def matches_filters(lead: BusinessLead, cfg: ActorInput) -> bool:
    if cfg.employee_size_filter and lead.employee_stratum not in cfg.employee_size_filter:
        return False
    if cfg.only_with_contact and not (lead.phone or lead.email or lead.website):
        return False
    return True


# ---------------------------------------------------------------- iteration

async def iter_leads(client: DenueClient, cfg: ActorInput, scraped_at: str | None = None) -> AsyncIterator[BusinessLead]:
    """Yield filtered, de-duplicated leads until cfg.max_results is reached or DENUE runs out."""
    scraped_at = scraped_at or now_mx().isoformat()
    seen: set[str] = set()
    yielded = 0

    def accept(lead: BusinessLead) -> bool:
        key = lead.establishment_id or lead.clee or ""
        if not key or key in seen:
            return False
        seen.add(key)
        return matches_filters(lead, cfg)

    if cfg.search_mode is SearchMode.RADIUS:
        assert cfg.latitude is not None and cfg.longitude is not None
        rows = await client.radius(cfg.keyword, cfg.latitude, cfg.longitude, cfg.radius_meters)
        leads = []
        for row in rows:
            lat, lon = to_float(row.get("Latitud")), to_float(row.get("Longitud"))
            dist = haversine_m(cfg.latitude, cfg.longitude, lat, lon) if lat is not None and lon is not None else None
            leads.append(parse_row(row, scraped_at, dist))
        leads.sort(key=lambda ld: ld.distance_meters if ld.distance_meters is not None else 10**9)
        for lead in leads:
            if accept(lead):
                yield lead
                yielded += 1
                if yielded >= cfg.max_results:
                    return
        return

    state = cfg.state_code or "00"
    fetch = client.state_page if cfg.search_mode is SearchMode.STATE else client.name_page
    filtering = bool(cfg.employee_size_filter or cfg.only_with_contact)
    scan_cap = min(MAX_SCAN_ROWS, max(cfg.max_results * 20, 1000)) if filtering else cfg.max_results + PAGE_SIZE * 4
    start = 1
    while start <= scan_cap:
        end = start + PAGE_SIZE - 1
        rows = await fetch(cfg.keyword, state, start, end)
        for row in rows:
            lead = parse_row(row, scraped_at)
            if accept(lead):
                yield lead
                yielded += 1
                if yielded >= cfg.max_results:
                    return
        if len(rows) < PAGE_SIZE:
            return
        start = end + 1
    log.info("Stopped after scanning %d DENUE rows (scan cap) with %d matching leads.", start - 1, yielded)
