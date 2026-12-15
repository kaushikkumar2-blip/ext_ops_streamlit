#!/usr/bin/env python3
"""
Incremental EXT ops dashboard data pipeline.

1. Date logic: read max reporting_date from data/ext_delivered_last30d.csv; if already at
   yesterday (IST), exit. Otherwise fetch max_date+1 .. D-1.
2. Extract & merge by (supply_chain_type, reporting_date):
   - PH In, Large FWD, Large RTO, NL RTO: FDP QaaS (queries/ext_delivered_date_range.sql)
   - NL FWD: RSPS EOD snapshot (hour 23 by default); config overrides applied in postprocess
   - Pendency: full snapshot (queries/ext_open_pendency_pivot_sep_nov.sql)
3. Merge without duplicates, trim to rolling 30d, postprocess metadata/DoD, optional git push.

Requires: FDP session (Playwright profile or FDP_USERNAME/FDP_PASSWORD), network to FDP + RSPS.
"""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from delivered_data import (  # noqa: E402
    DELIVERED_COLUMNS,
    ensure_delivered_schema,
    max_reporting_date_from_csv,
    write_delivered_csv,
)
from scraper import (  # noqa: E402
    apply_nl_overrides,
    build_api_session,
    download_results,
    extract_cookies,
    get_credentials,
    git_push,
    load_config,
    load_sql,
    poll_status,
    submit_query,
    update_pendency_dod,
    write_metadata_and_archive,
)
sys.path.insert(0, str(ROOT_DIR / "scripts"))
from rsps_delivered_count import count_distinct_delivered  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
log = logging.getLogger("incremental_refresh")

DELIVERED_CSV = ROOT_DIR / "data" / "ext_delivered_last30d.csv"
DELIVERED_RANGE_SQL = ROOT_DIR / "queries" / "ext_delivered_date_range.sql"
GROUP_COLS = ("supply_chain_type", "reporting_date_key")


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s [%(levelname)s] %(message)s")


def yesterday_ist() -> date:
    return (datetime.now(IST) - timedelta(days=1)).date()


def date_to_key(d: date) -> int:
    return int(d.strftime("%Y%m%d"))


def max_reporting_date(csv_path: Path) -> date | None:
    return max_reporting_date_from_csv(csv_path)


def iter_dates_inclusive(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def bind_range_sql(sql_path: Path, start_key: int, end_key: int) -> str:
    raw = load_sql(sql_path)
    if "{start_key}" not in raw or "{end_key}" not in raw:
        raise ValueError(f"SQL missing placeholders: {sql_path}")
    return raw.replace("{start_key}", str(start_key)).replace("{end_key}", str(end_key))


def run_qaas_csv(
    session,
    config: dict,
    sql: str,
    job_name: str,
    dest: Path,
) -> str:
    handle = submit_query(session, config, sql, job_name)
    result = poll_status(session, config, handle, job_name)
    download_results(session, config, handle, result, dest, job_name)
    return handle


def nl_forward_rsps_by_date(
    start: date,
    end: date,
    *,
    hour: int,
    delivery_date_only: bool,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for d in iter_dates_inclusive(start, end):
        day_dt = datetime(d.year, d.month, d.day, tzinfo=IST)
        log.info("RSPS NL forward starting %s (5 zones × ~large gzip; often 5–15 min/day)", d.isoformat())
        try:
            n = count_distinct_delivered(day_dt, hour, delivery_date_only=delivery_date_only)
            counts[d.isoformat()] = n
            log.info("RSPS NL forward %s: %s", d.isoformat(), f"{n:,}")
        except Exception as exc:
            log.error("RSPS failed for %s: %s", d.isoformat(), exc)
            raise
    return counts


def apply_rsps_nl_forward(chunk: pd.DataFrame, rsps: dict[str, int]) -> pd.DataFrame:
    out = ensure_delivered_schema(chunk)
    for dt_str, val in rsps.items():
        mask = (out["supply_chain_type"].astype(str).str.upper() == "NL") & (
            out["reporting_date"] == dt_str
        )
        if mask.any():
            out.loc[mask, "forward_delivered_count"] = int(val)
    return out


def merge_delivered_csv(
    existing_path: Path,
    new_rows: pd.DataFrame,
    *,
    window_start: date,
) -> pd.DataFrame:
    window_key = date_to_key(window_start)
    if existing_path.exists():
        base = ensure_delivered_schema(pd.read_csv(existing_path))
    else:
        base = pd.DataFrame(columns=DELIVERED_COLUMNS)
    new_rows = ensure_delivered_schema(new_rows)

    new_keys = set(new_rows["reporting_date_key"].astype(int).unique())
    if not base.empty:
        base = base[~base["reporting_date_key"].astype(int).isin(new_keys)]
        base = base[base["reporting_date_key"].astype(int) >= window_key]

    combined = pd.concat([base, new_rows], ignore_index=True)
    combined = combined.drop_duplicates(subset=list(GROUP_COLS), keep="last")
    combined = combined[combined["reporting_date_key"].astype(int) >= window_key]
    combined = combined.sort_values(["reporting_date_key", "supply_chain_type"]).reset_index(drop=True)
    return combined


def compute_fetch_range(max_date: date | None, through: date, *, rolling_days: int) -> tuple[date, date] | None:
    if max_date is not None and max_date >= through:
        return None
    window_start = through - timedelta(days=rolling_days - 1)
    if max_date is None:
        return window_start, through
    return max_date + timedelta(days=1), through


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT_DIR / "config.yaml")
    parser.add_argument(
        "--delivered-csv",
        type=Path,
        default=DELIVERED_CSV,
        help="Dashboard delivered fact CSV (default: data/ext_delivered_last30d.csv)",
    )
    parser.add_argument("--rolling-days", type=int, default=30, help="Keep this many calendar days in CSV")
    parser.add_argument("--rsps-hour", type=int, default=23, help="RSPS snapshot hour for NL forward")
    parser.add_argument(
        "--rsps-all-update-dates",
        action="store_true",
        help="Count all rows in EOD snapshot (do not filter ShipmentLastUpdateDateTime to day)",
    )
    parser.add_argument("--skip-rsps", action="store_true", help="Keep NL forward from QaaS hive fact")
    parser.add_argument("--push", action="store_true", help="git add/commit/push after refresh (overrides config)")
    parser.add_argument("--dry-run", action="store_true", help="Only print date range; do not fetch")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    _setup_logging(args.verbose)

    config = load_config(args.config)
    jobs = config["jobs"]
    delivered_csv = args.delivered_csv.resolve()
    pendency_csv = (ROOT_DIR / jobs["pendency"]["output_csv"]).resolve()

    through = yesterday_ist()
    max_date = max_reporting_date(delivered_csv)
    fetch = compute_fetch_range(max_date, through, rolling_days=args.rolling_days)

    log.info("Delivered CSV: %s | max_date=%s | target_through=%s", delivered_csv, max_date, through)
    if fetch is None:
        log.info("Already up to date (max_date >= yesterday IST). Nothing to do.")
        return 0

    start_date, end_date = fetch
    log.info("Will fetch %s through %s (%d day(s))", start_date, end_date, (end_date - start_date).days + 1)

    if args.dry_run:
        return 0

    start_key, end_key = date_to_key(start_date), date_to_key(end_date)
    window_start = through - timedelta(days=args.rolling_days - 1)

    delivered_handle = "manual"
    pendency_handle = "manual"

    try:
        username, password = get_credentials()
        cookies = extract_cookies(config, username, password)
        session = build_api_session(cookies)

        with tempfile.TemporaryDirectory(prefix="ext_incr_") as tmp:
            chunk_path = Path(tmp) / "delivered_chunk.csv"
            pendency_path = Path(tmp) / "pendency.csv"

            deliv_sql = bind_range_sql(DELIVERED_RANGE_SQL, start_key, end_key)
            delivered_handle = run_qaas_csv(session, config, deliv_sql, "delivered_range", chunk_path)

            pend_sql = load_sql(ROOT_DIR / jobs["pendency"]["sql_file"])
            pendency_handle = run_qaas_csv(session, config, pend_sql, "pendency_pivot", pendency_path)

            chunk = pd.read_csv(chunk_path)
            if not args.skip_rsps:
                rsps = nl_forward_rsps_by_date(
                    start_date,
                    end_date,
                    hour=args.rsps_hour,
                    delivery_date_only=not args.rsps_all_update_dates,
                )
                chunk = apply_rsps_nl_forward(chunk, rsps)

            merged = merge_delivered_csv(delivered_csv, chunk, window_start=window_start)
            delivered_csv.parent.mkdir(parents=True, exist_ok=True)
            write_delivered_csv(delivered_csv, merged)
            log.info("Wrote %s (%d rows)", delivered_csv.relative_to(ROOT_DIR), len(merged))

            shutil.move(str(pendency_path), str(pendency_csv))
            log.info("Updated pendency snapshot -> %s", pendency_csv.relative_to(ROOT_DIR))

        overrides = config.get("overrides", {}).get("nl_forward_delivered", {}) or {}
        applied = apply_nl_overrides(delivered_csv, overrides)

        today_ist = datetime.now(IST).strftime("%Y-%m-%d")
        total_pendency, dod_change = update_pendency_dod(
            pendency_csv=pendency_csv,
            dod_csv=ROOT_DIR / config["paths"]["dod_csv"],
            snapshot_date_ist=today_ist,
            source_label=f"qaas:{pendency_handle[:12]}",
        )

        meta_path = write_metadata_and_archive(
            config=config,
            delivered_csv=delivered_csv,
            pendency_csv=pendency_csv,
            delivered_handle=delivered_handle,
            pendency_handle=pendency_handle,
            pendency_all_total=total_pendency,
            dod_change=dod_change,
            applied_overrides=applied,
        )

        dod_csv = ROOT_DIR / config["paths"]["dod_csv"]
        push = args.push or config.get("github", {}).get("enabled", False)
        if push:
            gh = dict(config.get("github", {}))
            gh["enabled"] = True
            config_push = {**config, "github": gh}
            git_push([delivered_csv, pendency_csv, dod_csv, meta_path], config_push)
        else:
            log.info("Git push skipped (pass --push or enable github.enabled in config.yaml)")

    except Exception as exc:
        log.exception("Pipeline failed: %s", exc)
        return 1

    log.info("Incremental refresh complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())