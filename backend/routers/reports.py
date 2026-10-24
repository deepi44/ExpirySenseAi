"""Reports: aggregated JSON + CSV export + date-range filters."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Query, Response
from fastapi.responses import JSONResponse

from ..dependencies import CurrentUser, CurrentUserSettings, DbDep
from ..schemas import ReportOut
from ..services.report_service import build_report, report_to_csv

router = APIRouter(prefix="/api/reports", tags=["reports"])


def _parse(value: str | None):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


@router.get("", response_model=ReportOut)
def get_report(
    user: CurrentUser, db: DbDep, settings_row: CurrentUserSettings,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    category: str | None = Query(default=None),
):
    report = build_report(
        db, user.id, date_from=_parse(date_from), date_to=_parse(date_to),
        category=category, soon_days=settings_row.expiry_soon_days,
    )
    return ReportOut(**report)


@router.get("/csv")
def export_csv(
    user: CurrentUser, db: DbDep, settings_row: CurrentUserSettings,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    category: str | None = Query(default=None),
):
    report = build_report(
        db, user.id, date_from=_parse(date_from), date_to=_parse(date_to),
        category=category, soon_days=settings_row.expiry_soon_days,
    )
    csv_text = report_to_csv(report)
    filename = f"expirysense-report-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.csv"
    return Response(
        content=csv_text, media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/json")
def export_json(
    user: CurrentUser, db: DbDep, settings_row: CurrentUserSettings,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    category: str | None = Query(default=None),
):
    """Download the exact same DB-derived aggregate as JSON."""
    report = build_report(
        db, user.id, date_from=_parse(date_from), date_to=_parse(date_to),
        category=category, soon_days=settings_row.expiry_soon_days,
    )
    filename = f"expirysense-report-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.json"
    return JSONResponse(
        content=json.loads(json.dumps(report, default=str)),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
