"""全站搜索: names first (instant), then the places in the texts."""
from __future__ import annotations

from fastapi import APIRouter

from .. import api as core
from .. import search

router = APIRouter()


@router.get("/api/search")
def search_names(q: str = ""):
    return search.names(core.con, q)


@router.get("/api/search/text")
def search_text(q: str = ""):
    return search.text(core.con, q)
