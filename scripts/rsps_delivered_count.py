#!/usr/bin/env python3
"""Count Delivered + Delivery_Update shipments from RunSheet RSPS hourly snapshots."""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import logging
import sys
import urllib.request

# ponytail: RSPS rows can exceed default 128KiB csv field limit
csv.field_size_limit(min(sys.maxsize, 2**31 - 1))
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
log = logging.getLogger("rsps")
BASE_URL = "http://10.24.42.15/RunSheetServiceMigratedRSPS/"
ZONES = ("South", "North", "West", "East", "Central")
DELIVERED_STATUSES = frozenset({"delivered", "delivery_update"})
EXCLUDE_PREFIXES = frozenset({"FMP", "MYS","MYE"})


def rsps_filename(zone: str, day: datetime, hour: int) -> str:
    date_part = day.strftime("%Y-%b-%d")  # e.g. 2026-Dec-10
    return f"RunSheetPickupSheetShipments_{zone}_{date_part}_{hour:02d}.csv.gz"



def row_passes_filter(row: dict[str, str], day_str: str, delivery_date_only: bool) -> bool:
    status = (row.get("LatestShipmentStatus") or "").strip().lower()
    if status not in DELIVERED_STATUSES:
        return False
    tid = (row.get("ShipmentId") or "").strip()
    if len(tid) < 3:
        return False
    if tid[:3].upper() in EXCLUDE_PREFIXES:
        return False
    if delivery_date_only:
        ts = (row.get("ShipmentLastUpdateDateTime") or "").strip()
        if not ts.startswith(day_str):
            return False
    return True


def iter_zone_rows(
    zone: str,
    day: datetime,
    hour: int,
    *,
    delivery_date_only: bool,
) -> Iterator[tuple[list[str], dict[str, str]]]:
    url = BASE_URL + rsps_filename(zone, day, hour)
    day_str = day.strftime("%Y-%m-%d")

    with urllib.request.urlopen(url, timeout=300) as resp:
        raw = resp.read()
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
        text = io.TextIOWrapper(gz, encoding="utf-8", errors="replace", newline="")
        reader = csv.DictReader(text)
        if not reader.fieldnames:
            return
        fieldnames = list(reader.fieldnames)
        for row in reader:
            if row_passes_filter(row, day_str, delivery_date_only):
                out = dict(row)
                out["SnapshotZone"] = zone
                yield fieldnames, out


def ingest_zones(
    day: datetime,
    hour: int,
    *,
    delivery_date_only: bool,
) -> tuple[dict[str, dict[str, str]], list[str] | None]:
    """One pass per zone; dedupe by ShipmentId (first zone in ZONES order wins)."""
    merged: dict[str, dict[str, str]] = {}
    base_fields: list[str] | None = None

    for zone in ZONES:
        log.info("RSPS downloading %s %s hour %02d …", zone, day.date(), hour)
        try:
            for fieldnames, row in iter_zone_rows(zone, day, hour, delivery_date_only=delivery_date_only):
                if base_fields is None:
                    base_fields = fieldnames + ["SnapshotZone"]
                tid = (row.get("ShipmentId") or "").strip()
                if tid and tid not in merged:
                    merged[tid] = row
        except Exception as exc:
            log.error("RSPS %s failed: %s", zone, exc)
        else:
            log.info("RSPS %s done (%d rows so far in union)", zone, len(merged))

    return merged, base_fields


def zone_counts_from_merged(merged: dict[str, dict[str, str]]) -> dict[str, int]:
    counts = {z: 0 for z in ZONES}
    for row in merged.values():
        z = row.get("SnapshotZone") or row.get("HubZone") or ""
        if z in counts:
            counts[z] += 1
    return counts


def count_distinct_delivered(
    day: datetime,
    hour: int = 23,
    *,
    delivery_date_only: bool = True,
) -> int:
    """Distinct ShipmentId (Delivered + Delivery_Update) across zones for one IST calendar day."""
    merged, _ = ingest_zones(day, hour, delivery_date_only=delivery_date_only)
    return len(merged)


def write_merged_csv(path: Path, merged: dict[str, dict[str, str]], base_fields: list[str] | None) -> int:
    if not base_fields:
        path.write_text("", encoding="utf-8")
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=base_fields, extrasaction="ignore")
        writer.writeheader()
        for row in merged.values():
            writer.writerow(row)
    return len(merged)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--date",
        help="Calendar day IST (YYYY-MM-DD). Default: yesterday IST.",
    )
    parser.add_argument("--hour", type=int, default=23, help="Snapshot hour in filename (default 23).")
    parser.add_argument(
        "--all-update-dates",
        action="store_true",
        help="Do not require ShipmentLastUpdateDateTime on --date (EOD snapshot only).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="Write deduped merged CSV (all zones) to this path.",
    )
    args = parser.parse_args()

    if args.date:
        day = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=IST)
    else:
        day = datetime.now(IST) - timedelta(days=1)
        day = day.replace(hour=0, minute=0, second=0, microsecond=0)

    delivery_date_only = not args.all_update_dates

    print(f"RSPS delivered+delivery_update | day={day.date()} hour={args.hour:02d} IST")
    print(f"Exclude ShipmentId prefix: {sorted(EXCLUDE_PREFIXES)}")
    print(f"Filter last-update on day: {delivery_date_only}")
    print("-" * 56)

    merged, base_fields = ingest_zones(day, args.hour, delivery_date_only=delivery_date_only)
    per_zone = zone_counts_from_merged(merged)
    total = sum(per_zone.values())
    for zone in ZONES:
        print(f"{zone:8} {per_zone[zone]:>10,} distinct ShipmentId")

    print("-" * 56)
    print(f"{'Sum zones':8} {total:>10,}  (may overlap across zones)")
    print(f"{'Union':8} {len(merged):>10,}  distinct ShipmentId across all zones")

    if args.out:
        n_written = write_merged_csv(args.out.resolve(), merged, base_fields)
        print(f"\nMerged CSV: {args.out} ({n_written:,} rows, deduped by ShipmentId)")


if __name__ == "__main__":
    main()