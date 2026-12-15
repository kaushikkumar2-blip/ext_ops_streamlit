"""Normalize ext_delivered_last30d.csv (reporting_date + key)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

DELIVERED_COLUMNS = [
    "supply_chain_type",
    "reporting_date",
    "reporting_date_key",
    "ph_in_count",
    "forward_delivered_count",
    "rto_delivered_count",
]


def reporting_date_key_to_iso(key: int | str) -> str:
    s = str(int(key))
    if len(s) != 8:
        raise ValueError(f"invalid reporting_date_key: {key}")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"


def reporting_date_key_to_date(key: int | str) -> date:
    return date.fromisoformat(reporting_date_key_to_iso(key))


def ensure_delivered_schema(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "reporting_date_key" not in out.columns:
        raise ValueError("CSV missing reporting_date_key")

    if "reporting_date" not in out.columns:
        out["reporting_date"] = out["reporting_date_key"].astype(int).map(reporting_date_key_to_iso)
    else:
        out["reporting_date"] = pd.to_datetime(out["reporting_date"]).dt.strftime("%Y-%m-%d")
        missing = out["reporting_date"].isna()
        if missing.any():
            out.loc[missing, "reporting_date"] = (
                out.loc[missing, "reporting_date_key"].astype(int).map(reporting_date_key_to_iso)
            )

    for col in DELIVERED_COLUMNS:
        if col not in out.columns:
            raise ValueError(f"CSV missing column: {col}")

    return out[DELIVERED_COLUMNS]


def read_delivered_csv(path: Path) -> pd.DataFrame:
    return ensure_delivered_schema(pd.read_csv(path))


def write_delivered_csv(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ensure_delivered_schema(df).to_csv(path, index=False)


def max_reporting_date_from_csv(path: Path) -> date | None:
    if not path.exists():
        return None
    df = pd.read_csv(path)
    if df.empty:
        return None
    df = ensure_delivered_schema(df)
    return pd.to_datetime(df["reporting_date"]).max().date()