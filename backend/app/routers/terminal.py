"""Read-only terminal contract surface.

T0 exposes only the frozen synthetic fixture pack. That is enough to put the
canonical objects in the OpenAPI document — and therefore in the generated
browser types — without turning contracts into a premature market-data API.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter

from app.schemas_terminal import TerminalFixturePack

router = APIRouter(tags=["terminal"])

FIXTURE_PATH = (
    Path(__file__).resolve().parents[3] / "fixtures" / "terminal" / "t0-contracts.json"
)


@router.get("/api/terminal/contracts/t0-fixture", response_model=TerminalFixturePack)
def read_t0_fixture() -> TerminalFixturePack:
    """The synthetic public-CI fixture pack, exactly as committed."""
    return TerminalFixturePack.model_validate(json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))
