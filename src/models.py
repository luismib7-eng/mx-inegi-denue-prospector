"""Pydantic v2 models: Actor input and flat output item (one INEGI DENUE establishment = one business lead)."""

from __future__ import annotations

import re
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class SearchMode(str, Enum):
    RADIUS = "radius"  # DENUE method Buscar: keyword + lat,lon + meters (max 5,000)
    STATE = "state"  # DENUE method BuscarEntidad: keyword + state code (00 = all Mexico), paged
    NAME = "name"  # DENUE method Nombre: business name / razón social + state code, paged


# DENUE "Estrato" (personal ocupado) codes documented by INEGI for BuscarAreaActEstr / Cuantificar.
# Input value -> (code, min, max). The API returns the text "0 a 5 personas", ..., "251 y más personas".
EMPLOYEE_STRATA: dict[str, tuple[int, int, int | None]] = {
    "0-5": (1, 0, 5),
    "6-10": (2, 6, 10),
    "11-30": (3, 11, 30),
    "31-50": (4, 31, 50),
    "51-100": (5, 51, 100),
    "101-250": (6, 101, 250),
    "251+": (7, 251, None),
}

MAX_RADIUS_METERS = 5000  # documented DENUE limit for Buscar


class ActorInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    search_mode: SearchMode = Field(default=SearchMode.STATE, alias="searchMode")
    keyword: str = "todos"
    state_code: str | None = Field(default=None, alias="stateCode")
    latitude: float | None = Field(default=None, ge=14.0, le=33.5)
    longitude: float | None = Field(default=None, ge=-118.6, le=-86.5)
    radius_meters: int = Field(default=1000, alias="radiusMeters", ge=1, le=MAX_RADIUS_METERS)
    employee_size_filter: list[str] = Field(default_factory=list, alias="employeeSizeFilter")
    only_with_contact: bool = Field(default=False, alias="onlyWithContact")
    max_results: int = Field(default=100, alias="maxResults", ge=1, le=10000)
    inegi_token: str | None = Field(default=None, alias="inegiToken", repr=False)

    @field_validator("keyword", mode="before")
    @classmethod
    def _clean_keyword(cls, v: object) -> object:
        if v is None:
            return "todos"
        if isinstance(v, str):
            s = " ".join(v.replace("/", " ").replace("\\", " ").split())
            return s or "todos"
        return v

    @field_validator("state_code", mode="before")
    @classmethod
    def _clean_state(cls, v: object) -> object:
        if v is None:
            return None
        s = str(v).strip()
        if not s:
            return None
        if not s.isdigit() or not 0 <= int(s) <= 32:
            raise ValueError(f"stateCode '{s}' must be an INEGI state code 01-32 (00 = all Mexico)")
        return f"{int(s):02d}"

    @field_validator("employee_size_filter", mode="before")
    @classmethod
    def _clean_strata(cls, v: object) -> object:
        if v is None:
            return []
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, list):
            return v
        out: list[str] = []
        for raw in v:
            text = str(raw).strip()
            nums = re.findall(r"\d+", text)
            if len(nums) == 1 and text.isdigit() and 1 <= int(text) <= 7:  # numeric INEGI estrato code
                key = next(k for k, (code, _, _) in EMPLOYEE_STRATA.items() if code == int(text))
            elif nums and nums[0] == "251":
                key = "251+"
            elif len(nums) == 2:
                key = f"{int(nums[0])}-{int(nums[1])}"
            else:
                key = text
            if key not in EMPLOYEE_STRATA:
                raise ValueError(f"employeeSizeFilter: '{raw}' is not one of {', '.join(EMPLOYEE_STRATA)}")
            if key not in out:
                out.append(key)
        return out

    @field_validator("inegi_token", mode="before")
    @classmethod
    def _clean_token(cls, v: object) -> object:
        if v is None:
            return None
        s = str(v).strip()
        return s or None

    @model_validator(mode="after")
    def _check_mode(self) -> ActorInput:
        if self.search_mode is SearchMode.RADIUS and (self.latitude is None or self.longitude is None):
            raise ValueError("searchMode 'radius' needs 'latitude' and 'longitude' (decimal degrees inside Mexico)")
        if self.search_mode is SearchMode.NAME and self.keyword.lower() == "todos":
            raise ValueError("searchMode 'name' needs 'keyword' = business name or razón social (e.g. 'OXXO')")
        return self


class BusinessLead(BaseModel):
    """One establishment from INEGI's DENUE, flattened for CRMs and AI agents."""

    clee: str | None  # Clave Única de Establecimiento (DENUE)
    establishment_id: str  # DENUE Id (use with the Ficha method)
    business_name: str | None
    legal_name: str | None  # razón social
    scian_activity: str | None  # SCIAN class name (Clase_actividad)
    scian_code: str | None  # 6-digit SCIAN class code (from the CLEE)
    employee_stratum: str | None  # 0-5 | 6-10 | 11-30 | 31-50 | 51-100 | 101-250 | 251+
    address: str | None
    neighborhood: str | None  # colonia
    postal_code: str | None
    city_state: str | None  # "Localidad, Municipio, Entidad" as published by INEGI
    phone: str | None
    email: str | None
    website: str | None
    latitude: float | None
    longitude: float | None
    distance_meters: int | None  # only in radius mode
    scraped_at: str
