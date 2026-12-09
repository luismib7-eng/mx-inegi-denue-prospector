"""Offline tests replay INEGI's DENUE API responses as documented in the official developer guide
(https://www.inegi.org.mx/servicios/api_denue.html, read 2026-12-09) plus the real "No autorizado" bodies the live API
returned for a dummy token. No token was available in the build environment, so the JSON fixtures are INEGI's
published examples, not captured responses (see tests/fixtures/README.md). Paging tests clone those records.

Live tests (`pytest -m live`) need INEGI_DENUE_TOKEN and a machine that can reach www.inegi.org.mx."""

from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from src.main import resolve_token
from src.models import ActorInput, SearchMode
from src.scraper import (
    BASE_URL,
    DenueAuthError,
    DenueClient,
    DenueError,
    build_path,
    haversine_m,
    iter_leads,
    make_client,
    normalize_email,
    normalize_phone,
    normalize_stratum,
    normalize_website,
    parse_body,
    parse_row,
)

FIX = Path(__file__).parent / "fixtures"
SCRAPED = "2026-12-09T16:00:00-06:00"
TOKEN = "11111111-2222-3333-4444-555555555555"


def load(name: str) -> list[dict]:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


HOTEL = load("doc_buscar_camiones.json")[0]
LONCHERIA = load("doc_ficha_34185.json")[0]
OXXO = load("doc_buscarentidad_restaurantes_14.json")[0]
OXXO_AREA = load("doc_buscarareaact_oxxo.json")[0]


def clone(base: dict, i: int, **over: str) -> dict:
    row = copy.deepcopy(base)
    row["Id"] = str(9000000 + i)
    row["CLEE"] = base["CLEE"][:11] + f"{i:06d}"
    row.update(over)
    return row


async def no_sleep(_s: float) -> None:
    return None


class FakeDenue:
    """httpx MockTransport answering like the DENUE API: JSON arrays, text/plain errors with HTTP 200."""

    def __init__(self, rows: list[dict] | None = None, radius_rows: list[dict] | None = None,
                 fail_first: int = 0, body: str | None = None) -> None:
        self.rows = rows or []
        self.radius_rows = radius_rows or []
        self.fail_first = fail_first
        self.body = body
        self.paths: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        assert path.startswith("/app/api/denue/v1/consulta/")
        parts = path.split("/")[6:]
        self.paths.append(path)
        if self.fail_first > 0:
            self.fail_first -= 1
            return httpx.Response(503, text="Service Unavailable")
        if self.body is not None:
            return httpx.Response(200, text=self.body, headers={"content-type": "text/plain; charset=utf-8"})
        if parts[-1] != TOKEN:
            return httpx.Response(200, text="No autorizado. Utilice una clave válida.",
                                  headers={"content-type": "text/plain; charset=utf-8"})
        method = parts[0]
        if method == "Buscar":
            return httpx.Response(200, json=self.radius_rows)
        if method in ("BuscarEntidad", "Nombre"):
            start, end = int(parts[3]), int(parts[4])
            return httpx.Response(200, json=self.rows[start - 1:end])
        return httpx.Response(404)


def client_for(fake: FakeDenue, token: str = TOKEN, cache=None) -> tuple[DenueClient, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return DenueClient(http, token, cache=cache, sleep=no_sleep), http


async def collect(client: DenueClient, cfg: ActorInput) -> list:
    return [lead async for lead in iter_leads(client, cfg, scraped_at=SCRAPED)]


class DictCache:
    def __init__(self) -> None:
        self.data: dict = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


# ---------------------------------------------------------------- input


def test_input_defaults_need_only_keyword():
    cfg = ActorInput.model_validate({"keyword": "gasolineras"})
    assert cfg.search_mode is SearchMode.STATE
    assert cfg.state_code is None and cfg.max_results == 100 and cfg.radius_meters == 1000
    assert cfg.only_with_contact is False and cfg.employee_size_filter == []


def test_input_state_code_padding_and_validation():
    assert ActorInput.model_validate({"keyword": "x", "stateCode": "9"}).state_code == "09"
    assert ActorInput.model_validate({"keyword": "x", "stateCode": 14}).state_code == "14"
    assert ActorInput.model_validate({"keyword": "x", "stateCode": ""}).state_code is None
    with pytest.raises(ValidationError):
        ActorInput.model_validate({"keyword": "x", "stateCode": "33"})
    with pytest.raises(ValidationError):
        ActorInput.model_validate({"keyword": "x", "stateCode": "JAL"})


def test_input_radius_requires_coordinates_and_limit():
    with pytest.raises(ValidationError):
        ActorInput.model_validate({"searchMode": "radius", "keyword": "farmacias"})
    with pytest.raises(ValidationError):
        ActorInput.model_validate({"searchMode": "radius", "keyword": "x", "latitude": 20.67,
                                   "longitude": -103.35, "radiusMeters": 5001})
    with pytest.raises(ValidationError):  # outside Mexico (Madrid)
        ActorInput.model_validate({"searchMode": "radius", "keyword": "x", "latitude": 40.4, "longitude": -3.7})


def test_input_name_mode_needs_real_name():
    with pytest.raises(ValidationError):
        ActorInput.model_validate({"searchMode": "name"})


def test_input_employee_strata_aliases():
    cfg = ActorInput.model_validate({"keyword": "x",
                                     "employeeSizeFilter": ["11-30", "31 a 50 personas", "7", "251 y más", "11-30"]})
    assert cfg.employee_size_filter == ["11-30", "31-50", "251+"]
    with pytest.raises(ValidationError):
        ActorInput.model_validate({"keyword": "x", "employeeSizeFilter": ["10-20"]})


def test_input_keyword_slashes_removed():
    # A '/' would break DENUE's path-parameter URL.
    assert ActorInput.model_validate({"keyword": "  bares / cantinas "}).keyword == "bares cantinas"
    assert ActorInput.model_validate({"keyword": ""}).keyword == "todos"


def test_token_resolution_input_wins(monkeypatch):
    monkeypatch.setenv("INEGI_DENUE_TOKEN", "env-token")
    assert resolve_token(ActorInput.model_validate({"keyword": "x"})) == ("env-token", "env INEGI_DENUE_TOKEN")
    assert resolve_token(ActorInput.model_validate({"keyword": "x", "inegiToken": " mine "}))[0] == "mine"
    monkeypatch.delenv("INEGI_DENUE_TOKEN")
    assert resolve_token(ActorInput.model_validate({"keyword": "x"})) == (None, "none")


def test_token_not_in_repr():
    cfg = ActorInput.model_validate({"keyword": "x", "inegiToken": TOKEN})
    assert TOKEN not in repr(cfg) and TOKEN not in str(cfg)


# ---------------------------------------------------------------- normalization


def test_parse_documented_hotel_record():
    lead = parse_row(HOTEL, SCRAPED)
    assert lead.model_dump() == {
        "clee": "01001721112000684",
        "establishment_id": "9321560",
        "business_name": "HOTEL FAIRFIELD INN SUITES MARRIOT",
        "legal_name": "OPERADORA HOTELERA AGS DTL S. DE R.L. DE C.V. SC DE RL DE CV",
        "scian_activity": "Hoteles con otros servicios integrados",
        "scian_code": "721112",
        "employee_stratum": "31-50",
        "address": "CALLE GENERAL IGNACIO ZARAGOZA 103",
        "neighborhood": "LOS ARELLANO",
        "postal_code": "20290",
        "city_state": "AGUASCALIENTES, Aguascalientes, AGUASCALIENTES",
        "phone": None,
        "email": None,
        "website": None,
        "latitude": 21.81024256,
        "longitude": -102.28521368,
        "distance_meters": None,
        "scraped_at": SCRAPED,
    }


def test_parse_contact_fields_and_empty_legal_name():
    lead = parse_row(LONCHERIA, SCRAPED)
    assert lead.phone == "4492214831" and lead.legal_name is None and lead.employee_stratum == "0-5"
    assert lead.business_name == "LONCHERÍA LOS CUATES" and lead.scian_code == "722514"
    oxxo = parse_row(OXXO, SCRAPED)
    assert oxxo.email == "atencionclientes@oxxo.com" and oxxo.website == "www.oxxo.com"
    assert oxxo.employee_stratum == "6-10" and oxxo.scian_code == "462112"


def test_scian_code_from_clase_id_matches_clee():
    assert parse_row(OXXO_AREA, SCRAPED).scian_code == "462112"


@pytest.mark.parametrize("raw,expected", [
    ("0 a 5 personas", "0-5"), ("6 a 10 personas", "6-10"), ("11 a 30 personas", "11-30"),
    ("31 a 50 personas", "31-50"), ("51 a 100 personas", "51-100"), ("101 a 250 personas", "101-250"),
    ("251 y más personas", "251+"), ("", None), (None, None),
])
def test_normalize_stratum(raw, expected):
    assert normalize_stratum(raw) == expected


def test_normalize_contacts():
    assert normalize_phone("(33) 3613-4567") == "3336134567"
    assert normalize_phone("3336134567 / 3336134568") == "3336134567"
    assert normalize_phone("+52 33 3613 4567") == "3336134567"
    assert normalize_phone("123") is None and normalize_phone("") is None
    assert normalize_email("VENTAS@EMPRESA.COM.MX") == "ventas@empresa.com.mx"
    assert normalize_email("SIN CORREO") is None
    assert normalize_website("WWW.EMPRESA.COM.MX/") == "www.empresa.com.mx"
    assert normalize_website("NINGUNO") is None


def test_address_with_interior_and_missing_parts():
    row = dict(HOTEL, Num_Interior="B", Tipo_vialidad="NINGUNO")
    assert parse_row(row, SCRAPED).address == "GENERAL IGNACIO ZARAGOZA 103 INT B"


def test_haversine_known_distance():
    # Documented Buscar example: center 21.85717833,-102.28487238 vs Ficha 34185 at 21.85796749,-102.28485913.
    assert 85 < haversine_m(21.85717833, -102.28487238, 21.85796749, -102.28485913) < 90


# ---------------------------------------------------------------- body parsing


def test_parse_body_unauthorized_variants():
    for name in ("unauthorized_buscarentidad.txt", "unauthorized_buscar.txt"):
        with pytest.raises(DenueAuthError):
            parse_body((FIX / name).read_text(encoding="utf-8"), "X")


def test_parse_body_empty_and_unknown_text():
    assert parse_body("[]", "X") == []
    assert parse_body("", "X") == []
    assert parse_body("No se encontraron resultados", "X") == []
    assert parse_body('{"CLEE":"1","Id":"2"}', "X") == [{"CLEE": "1", "Id": "2"}]
    with pytest.raises(DenueError):
        parse_body("42", "X")


def test_build_path_encodes_spanish_and_keeps_commas():
    assert build_path("BuscarEntidad", "panaderías,tortillerías", "14", 1, 50) == \
        "BuscarEntidad/panader%C3%ADas,tortiller%C3%ADas/14/1/50"
    assert build_path("Nombre", "GRUPO BIMBO", "00", 1, 50) == "Nombre/GRUPO%20BIMBO/00/1/50"


# ---------------------------------------------------------------- client + iteration


async def test_state_mode_pages_in_blocks_of_50_and_stops_at_max():
    rows = [clone(OXXO, i) for i in range(130)]
    fake = FakeDenue(rows=rows)
    client, http = client_for(fake)
    async with http:
        leads = await collect(client, ActorInput.model_validate({"keyword": "oxxo", "stateCode": "14",
                                                                  "maxResults": 120}))
    assert len(leads) == 120
    assert [p.split("/")[6:10] for p in fake.paths] == [
        ["BuscarEntidad", "oxxo", "14", "1"], ["BuscarEntidad", "oxxo", "14", "51"], ["BuscarEntidad", "oxxo", "14", "101"]]
    assert fake.paths[0].endswith(f"/1/50/{TOKEN}")


async def test_state_mode_last_short_page_ends_iteration():
    fake = FakeDenue(rows=[clone(OXXO, i) for i in range(60)])
    client, http = client_for(fake)
    async with http:
        leads = await collect(client, ActorInput.model_validate({"keyword": "oxxo", "maxResults": 1000}))
    assert len(leads) == 60 and len(fake.paths) == 2
    assert "/BuscarEntidad/oxxo/00/1/50/" in fake.paths[0]  # no stateCode -> 00 (all Mexico)


async def test_empty_result_costs_one_request():
    fake = FakeDenue(rows=[])
    client, http = client_for(fake)
    async with http:
        assert await collect(client, ActorInput.model_validate({"keyword": "zzzzqqq"})) == []
    assert len(fake.paths) == 1


async def test_filters_employee_size_and_contact():
    rows = []
    for i in range(100):
        stratum = ["0 a 5 personas", "11 a 30 personas", "31 a 50 personas"][i % 3]
        phone = "3312345678" if i % 2 == 0 else ""
        rows.append(clone(HOTEL, i, Estrato=stratum, Telefono=phone))
    fake = FakeDenue(rows=rows)
    client, http = client_for(fake)
    async with http:
        leads = await collect(client, ActorInput.model_validate({
            "keyword": "hoteles", "employeeSizeFilter": ["11-30", "31-50"], "onlyWithContact": True, "maxResults": 500}))
    assert leads and all(ld.employee_stratum in ("11-30", "31-50") and ld.phone for ld in leads)
    assert len(leads) == sum(1 for i in range(100) if i % 3 != 0 and i % 2 == 0)


async def test_duplicates_are_dropped():
    rows = [clone(OXXO, 1), clone(OXXO, 1), clone(OXXO, 2)]
    fake = FakeDenue(rows=rows)
    client, http = client_for(fake)
    async with http:
        leads = await collect(client, ActorInput.model_validate({"keyword": "oxxo"}))
    assert [ld.establishment_id for ld in leads] == ["9000001", "9000002"]


async def test_name_mode_uses_nombre_method():
    fake = FakeDenue(rows=[OXXO])
    client, http = client_for(fake)
    async with http:
        leads = await collect(client, ActorInput.model_validate({"searchMode": "name", "keyword": "CADENA COMERCIAL OXXO",
                                                                  "stateCode": "1"}))
    assert leads[0].legal_name == "CADENA COMERCIAL OXXO SA DE CV"
    assert "/Nombre/CADENA%20COMERCIAL%20OXXO/01/1/50/" in fake.paths[0]


async def test_radius_mode_sorted_by_distance_and_truncated():
    # Documented Buscar example center; Ficha 34185 is ~88 m away, the hotel ~5.2 km.
    fake = FakeDenue(radius_rows=[HOTEL, LONCHERIA, OXXO])
    client, http = client_for(fake)
    async with http:
        leads = await collect(client, ActorInput.model_validate({
            "searchMode": "radius", "keyword": "todos", "latitude": 21.85717833, "longitude": -102.28487238,
            "radiusMeters": 5000, "maxResults": 2}))
    assert [ld.establishment_id for ld in leads] == ["34185", "6846393"]
    assert leads[0].distance_meters == 88
    assert "/Buscar/todos/21.85717833,-102.28487238/5000/" in fake.paths[0]


async def test_retries_on_503_then_succeeds():
    fake = FakeDenue(rows=[OXXO], fail_first=2)
    client, http = client_for(fake)
    async with http:
        leads = await collect(client, ActorInput.model_validate({"keyword": "oxxo"}))
    assert len(leads) == 1 and client.requests_made == 3


async def test_gives_up_after_retries():
    fake = FakeDenue(rows=[OXXO], fail_first=99)
    client, http = client_for(fake)
    async with http:
        with pytest.raises(DenueError):
            await collect(client, ActorInput.model_validate({"keyword": "oxxo"}))
    assert client.requests_made == 5


async def test_bad_token_raises_auth_error_and_is_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    secret = "99999999-bad0-bad0-bad0-999999999999"
    fake = FakeDenue(rows=[OXXO])
    client, http = client_for(fake, token=secret)
    async with http:
        with pytest.raises(DenueAuthError) as exc:
            await collect(client, ActorInput.model_validate({"keyword": "oxxo"}))
    assert secret not in str(exc.value) and secret not in caplog.text and secret not in repr(client)


async def test_transport_error_message_redacts_token(caplog):
    caplog.set_level(logging.DEBUG)

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    http = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    client = DenueClient(http, TOKEN, sleep=no_sleep, max_retries=1)
    async with http:
        with pytest.raises(DenueError) as exc:
            await client.state_page("oxxo", "14", 1, 50)
    assert TOKEN not in str(exc.value) and TOKEN not in caplog.text


async def test_cache_avoids_second_request_and_key_has_no_token():
    cache = DictCache()
    fake = FakeDenue(rows=[OXXO])
    client, http = client_for(fake, cache=cache)
    cfg = ActorInput.model_validate({"keyword": "oxxo"})
    async with http:
        await collect(client, cfg)
        await collect(client, cfg)
    assert len(fake.paths) == 1 and client.cache_hits == 1
    assert all(TOKEN not in k for k in cache.data)


async def test_auth_error_is_not_cached():
    cache = DictCache()
    client, http = client_for(FakeDenue(rows=[OXXO]), token="wrong", cache=cache)
    async with http:
        with pytest.raises(DenueAuthError):
            await client.state_page("oxxo", "14", 1, 50)
    assert cache.data == {}


def test_client_requires_token():
    with pytest.raises(DenueAuthError):
        DenueClient(httpx.AsyncClient(), "")


def test_base_url_is_official_v1():
    assert BASE_URL == "https://www.inegi.org.mx/app/api/denue/v1/consulta/"


# ---------------------------------------------------------------- live (needs token + network to inegi.org.mx)

LIVE_TOKEN = os.environ.get("INEGI_DENUE_TOKEN", "").strip()
live = pytest.mark.skipif(not LIVE_TOKEN, reason="INEGI_DENUE_TOKEN not set")


@pytest.mark.live
@live
async def test_live_state_jalisco_restaurantes_paging():
    async with make_client() as http:
        client = DenueClient(http, LIVE_TOKEN)
        leads = await collect(client, ActorInput.model_validate({"keyword": "restaurantes", "stateCode": "14",
                                                                  "maxResults": 60}))
    assert len(leads) == 60 and client.requests_made == 2
    assert all(ld.clee and ld.clee.startswith("14") for ld in leads)  # CLEE starts with the state code
    assert all(ld.establishment_id and ld.scraped_at.endswith("-06:00") for ld in leads)


@pytest.mark.live
@live
async def test_live_radius_guadalajara_gasolineras():
    async with make_client() as http:
        client = DenueClient(http, LIVE_TOKEN)
        leads = await collect(client, ActorInput.model_validate({
            "searchMode": "radius", "keyword": "gasolineras", "latitude": 20.6767, "longitude": -103.3475,
            "radiusMeters": 3000, "maxResults": 20}))
    assert leads
    dists = [ld.distance_meters for ld in leads]
    assert dists == sorted(dists) and max(dists) <= 3300


@pytest.mark.live
@live
async def test_live_name_oxxo_with_contact():
    async with make_client() as http:
        client = DenueClient(http, LIVE_TOKEN)
        leads = await collect(client, ActorInput.model_validate({
            "searchMode": "name", "keyword": "OXXO", "stateCode": "14", "onlyWithContact": True, "maxResults": 10}))
    assert leads and all(ld.phone or ld.email or ld.website for ld in leads)


@pytest.mark.live
@live
async def test_live_not_found_and_bad_token():
    async with make_client() as http:
        client = DenueClient(http, LIVE_TOKEN)
        assert await collect(client, ActorInput.model_validate({"keyword": "zzqxwvkjhgf", "stateCode": "14"})) == []
        bad = DenueClient(http, "00000000-0000-0000-0000-000000000000")
        with pytest.raises(DenueAuthError):
            await bad.state_page("restaurantes", "14", 1, 5)
