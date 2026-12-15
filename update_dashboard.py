#!/usr/bin/env python3
"""
Single entrypoint to refresh the EXT ops Streamlit dashboard.

Sources (default run):
  • FDP QaaS — NL/Large PH-in, NL RTO (FM dispatched_to_seller), Large FWD/RTO
  • RSPS — NL forward delivered (EOD hour 23)
  • FDP QaaS — open pendency pivot (always refreshed)
  • config.yaml — NL forward manual overrides
  • data/ext_pendency_dod_daily.csv + data/metadata.json

Usage:
  python update_dashboard.py           # incremental delivered gap + pendency + metadata
  python update_dashboard.py --push    # also git commit & push (or set github.enabled in config)
  python update_dashboard.py --full    # full 30d via scraper.py (no RSPS; hive NL forward)
  python update_dashboard.py --dry-run # print date range only

Needs FDP login (Playwright profile under .chrome_profile or FDP_USERNAME/FDP_PASSWORD)
and network to fdp.fkinternal.com + RSPS (10.24.42.15).
"""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from delivered_data import write_delivered_csv  # noqa: E402
from scraper import (  # noqa: E402
    IST,
    apply_nl_overrides,
    build_api_session,
    download_results,
    extract_cookies,
    get_credentials,
    git_push,
    load_config,
    load_sql,
    poll_status,
    run_pipeline,
    submit_query,
    update_pendency_dod,
    write_metadata_and_archive,
)
import incremental_dashboard_refresh as idr  # noqa: E402

log = logging.getLogger("update_dashboard")


def _finish(
    config: dict,
    delivered_csv: Path,
    pendency_csv: Path,
    delivered_handle: str,
    pendency_handle: str,
    *,
    push: bool,
) -> int:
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

    if push:
        gh = {**config.get("github", {}), "enabled": True}
        git_push(
            [delivered_csv, pendency_csv, ROOT_DIR / config["paths"]["dod_csv"], meta_path],
            {**config, "github": gh},
        )
    else:
        log.info("Git push skipped (pass --push or enable github.enabled in config.yaml)")

    log.info("Dashboard data updated. PENDENCY_ALL_TOTAL = %s", f"{total_pendency:,}")
    return 0


def _fetch_delivered(
    session,
    config: dict,
    jobs: dict,
    chunk_path: Path,
    start_key: int,
    end_key: int,
) -> tuple[str, pd.DataFrame]:
    """QaaS delivered rows for [start_key, end_key]; falls back to full rolling-30d SQL."""
    deliv_sql = idr.bind_range_sql(idr.DELIVERED_RANGE_SQL, start_key, end_key)
    try:
        handle = idr.run_qaas_csv(session, config, deliv_sql, "delivered_range", chunk_path)
        return handle, pd.read_csv(chunk_path)
    except RuntimeError as exc:
        log.warning("Range delivered query failed (%s). Falling back to ext_delivered_last30d.sql.", exc)

    full_sql = load_sql(ROOT_DIR / jobs["delivered"]["sql_file"])
    handle = idr.run_qaas_csv(session, config, full_sql, "delivered_30d", chunk_path)
    chunk = pd.read_csv(chunk_path)
    log.info("Full 30d delivered pull: %d rows (RSPS/overrides still apply on missing days)", len(chunk))
    return handle, chunk


def run_default(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    jobs = config["jobs"]
    delivered_csv = args.delivered_csv.resolve()
    pendency_csv = (ROOT_DIR / jobs["pendency"]["output_csv"]).resolve()

    through = idr.yesterday_ist()
    max_date = idr.max_reporting_date(delivered_csv)
    fetch = idr.compute_fetch_range(max_date, through, rolling_days=args.rolling_days)

    log.info(
        "Delivered: %s | max=%s | through=%s | fetch=%s",
        delivered_csv.name,
        max_date,
        through,
        f"{fetch[0]}..{fetch[1]}" if fetch else "(none — pendency + overrides only)",
    )
    if args.dry_run:
        return 0

    delivered_handle = "manual"
    pendency_handle = "manual"
    window_start = through - timedelta(days=args.rolling_days - 1)

    try:
        username, password = get_credentials()
        cookies = extract_cookies(config, username, password)
        session = build_api_session(cookies)

        with tempfile.TemporaryDirectory(prefix="ext_upd_") as tmp:
            tmp_path = Path(tmp)
            pendency_dl = tmp_path / "pendency.csv"
            pend_sql = load_sql(ROOT_DIR / jobs["pendency"]["sql_file"])
            pendency_handle = idr.run_qaas_csv(session, config, pend_sql, "pendency_pivot", pendency_dl)
            shutil.move(str(pendency_dl), str(pendency_csv))
            log.info("Pendency snapshot -> %s", pendency_csv.relative_to(ROOT_DIR))

            if fetch:
                start_date, end_date = fetch
                start_key, end_key = idr.date_to_key(start_date), idr.date_to_key(end_date)
                chunk_path = tmp_path / "delivered_chunk.csv"
                delivered_handle, chunk = _fetch_delivered(
                    session, config, jobs, chunk_path, start_key, end_key
                )
                if not args.skip_rsps:
                    log.info(
                        "Fetching NL forward from RSPS for %s..%s (%d days) — slow, no hang",
                        start_date,
                        end_date,
                        (end_date - start_date).days + 1,
                    )
                    rsps = idr.nl_forward_rsps_by_date(
                        start_date,
                        end_date,
                        hour=args.rsps_hour,
                        delivery_date_only=not args.rsps_all_update_dates,
                    )
                    chunk = idr.apply_rsps_nl_forward(chunk, rsps)
                merged = idr.merge_delivered_csv(delivered_csv, chunk, window_start=window_start)
                delivered_csv.parent.mkdir(parents=True, exist_ok=True)
                write_delivered_csv(delivered_csv, merged)
                log.info("Delivered CSV -> %s (%d rows)", delivered_csv.relative_to(ROOT_DIR), len(merged))

        push = args.push or config.get("github", {}).get("enabled", False)
        return _finish(
            config,
            delivered_csv,
            pendency_csv,
            delivered_handle,
            pendency_handle,
            push=push,
        )
    except Exception:
        log.exception("Update failed")
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Refresh EXT ops dashboard data from FDP QaaS, RSPS, and config overrides.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--config", type=Path, default=ROOT_DIR / "config.yaml")
    parser.add_argument("--delivered-csv", type=Path, default=idr.DELIVERED_CSV)
    parser.add_argument("--rolling-days", type=int, default=30)
    parser.add_argument("--rsps-hour", type=int, default=23)
    parser.add_argument("--rsps-all-update-dates", action="store_true")
    parser.add_argument("--skip-rsps", action="store_true", help="NL forward from QaaS hive, not RSPS")
    parser.add_argument(
        "--full",
        action="store_true",
        help="Full 30d QaaS pull via scraper.py (no RSPS for NL forward)",
    )
    parser.add_argument("--push", action="store_true", help="Git add, commit, and push after refresh")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    if args.full:
        if args.dry_run:
            log.info("--full would run scraper.py (entire 30d delivered + pendency)")
            return 0
        try:
            run_pipeline(postprocess_only=False)
            if args.push:
                config = load_config(args.config)
                gh = {**config.get("github", {}), "enabled": True}
                delivered_csv = (ROOT_DIR / config["jobs"]["delivered"]["output_csv"]).resolve()
                pendency_csv = (ROOT_DIR / config["jobs"]["pendency"]["output_csv"]).resolve()
                meta = ROOT_DIR / config["paths"]["metadata_json"]
                git_push(
                    [delivered_csv, pendency_csv, ROOT_DIR / config["paths"]["dod_csv"], meta],
                    {**config, "github": gh},
                )
        except Exception:
            log.exception("Full refresh failed")
            return 1
        return 0

    return run_default(args)


if __name__ == "__main__":
    sys.exit(main())