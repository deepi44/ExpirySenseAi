"""Database-driven report aggregation + CSV export."""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Product, Scan
from .category_classifier import LEGACY_CATEGORY_ALIASES, normalize_category
from .expiry_detection import compute_product_status


def _base_filters(date_from: date | None, date_to: date | None, category: str | None):
    clauses = [Product.archived.is_(False)]
    if category:
        canonical = normalize_category(category)
        clauses.append(Product.category.in_([
            name for name, target in LEGACY_CATEGORY_ALIASES.items()
            if target == canonical
        ]))
    if date_from:
        clauses.append(Product.created_at >= _dt(date_from))
    if date_to:
        clauses.append(Product.created_at < _dt(date_to + timedelta(days=1)))
    return clauses


def _dt(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


def build_report(
    db: Session,
    user_id: int,
    date_from: date | None = None,
    date_to: date | None = None,
    category: str | None = None,
    soon_days: int = 30,
    reference_date: date | None = None,
) -> dict:
    """Aggregate every number from live rows. No fabricated historical data."""
    reference_date = reference_date or datetime.now(timezone.utc).date()
    clauses = _base_filters(date_from, date_to, category)

    rows = db.execute(select(Product).where(Product.user_id == user_id, *clauses)).scalars().all()

    status_counts = {"SAFE": 0, "EXPIRING_SOON": 0, "EXPIRED": 0, "VERIFICATION_REQUIRED": 0}
    cat_counts: dict[str, int] = {}
    expired_list, soon_list, verify_list, safe_list = [], [], [], []
    trend_buckets: dict[str, int] = {}

    for p in rows:
        st = compute_product_status(p, reference_date, soon_days)
        status_counts[st] = status_counts.get(st, 0) + 1
        category = normalize_category(p.category)
        cat_counts[category] = cat_counts.get(category, 0) + 1
        info = {"id": p.id, "name": p.name, "category": category,
                "expiry_date": p.expiry_date.isoformat() if p.expiry_date else None,
                "status": st, "trust_score": p.trust_score}
        if st == "EXPIRED":
            expired_list.append(info)
        elif st == "EXPIRING_SOON":
            soon_list.append(info)
        elif st == "VERIFICATION_REQUIRED":
            verify_list.append(info)
        elif st == "SAFE":
            safe_list.append(info)
        if p.expiry_date:
            bucket = p.expiry_date.strftime("%Y-%m")
            trend_buckets[bucket] = trend_buckets.get(bucket, 0) + 1

    scan_clauses = [Scan.user_id == user_id]
    if date_from:
        scan_clauses.append(Scan.created_at >= _dt(date_from))
    if date_to:
        scan_clauses.append(Scan.created_at < _dt(date_to + timedelta(days=1)))
    outcome_rows = db.execute(
        select(Scan.outcome, Scan.status, func.count(Scan.id))
        .where(*scan_clauses)
        .group_by(Scan.outcome, Scan.status)
    ).all()
    scan_outcomes = [{"outcome": o, "status": s, "count": c} for o, s, c in outcome_rows]
    status_rows = db.execute(
        select(Scan.status, func.count(Scan.id)).where(*scan_clauses).group_by(Scan.status)
    ).all()
    scan_stats = [{"status": st, "count": c} for st, c in status_rows]
    total_scans = db.execute(
        select(func.count(Scan.id)).where(*scan_clauses)
    ).scalar_one()
    trust_values = [p.trust_score for p in rows if p.trust_score is not None]
    avg_trust = round(sum(trust_values) / len(trust_values), 1) if trust_values else None

    return {
        "generated_at": datetime.now(timezone.utc),
        "date_from": date_from,
        "date_to": date_to,
        "status_summary": [{"status": k, "count": v} for k, v in status_counts.items()],
        "category_distribution": [{"category": k, "count": v}
                                  for k, v in sorted(cat_counts.items(), key=lambda kv: -kv[1])],
        "expiry_trends": [{"month": k, "count": v} for k, v in sorted(trend_buckets.items())],
        "safe_products": safe_list,
        "expired_products": expired_list,
        "expiring_soon_products": soon_list,
        "verification_required_products": verify_list,
        "scan_outcomes": scan_outcomes,
        "scan_stats": scan_stats,
        "totals": {"products": len(rows),
                   "scans": total_scans,
                   "avg_trust_score": avg_trust,
                   "expired": len(expired_list),
                   "expiring_soon": len(soon_list),
                   "verification_required": len(verify_list),
                   "safe": status_counts.get("SAFE", 0)},
    }


def _sanitize_csv_cell(value: object) -> object:
    if value is None:
        return ""
    s = str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def report_to_csv(report: dict) -> str:
    """Flatten a report into a printable CSV string with formula injection protection."""
    buf = io.StringIO()
    w = csv.writer(buf)
    
    def row(cols: list[object]) -> None:
        w.writerow([_sanitize_csv_cell(c) for c in cols])

    row(["ExpirySense AI Report"])
    row(["Generated", report["generated_at"].isoformat()])
    row(["Date from", report.get("date_from") or ""])
    row(["Date to", report.get("date_to") or ""])
    row([])
    row(["Section", "Key", "Value"])
    for r in report["status_summary"]:
        row(["Status summary", r["status"], r["count"]])
    for r in report["category_distribution"]:
        row(["Category", r["category"], r["count"]])
    for r in report["expiry_trends"]:
        row(["Expiry trend", r["month"], r["count"]])
    for r in report["scan_outcomes"]:
        row(["Scan outcome", f"{r['outcome']}/{r['status']}", r["count"]])
    row([])
    row(["Safe products", "ID", "Name", "Category", "Expiry", "Trust"])
    for p in report.get("safe_products", []):
        row(["Safe", p["id"], p["name"], p["category"], p["expiry_date"], p["trust_score"]])
    row(["Expired products", "ID", "Name", "Category", "Expiry", "Trust"])
    for p in report["expired_products"]:
        row(["Expired", p["id"], p["name"], p["category"], p["expiry_date"], p["trust_score"]])
    row(["Expiring soon products", "ID", "Name", "Category", "Expiry", "Trust"])
    for p in report["expiring_soon_products"]:
        row(["Expiring soon", p["id"], p["name"], p["category"], p["expiry_date"], p["trust_score"]])
    row(["Verification required products", "ID", "Name", "Category", "Expiry", "Trust"])
    for p in report["verification_required_products"]:
        row(["Verification required", p["id"], p["name"], p["category"],
             p["expiry_date"] or "", p["trust_score"]])
    return buf.getvalue()
