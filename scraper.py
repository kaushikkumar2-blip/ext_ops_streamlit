"""
EXT Operations Dashboard — FDP / QaaS Multi-Query Scraper & Pipeline Agent

Automates the full daily refresh checklist from EXT_ops_dashboard_playbook.md:
  1. Extracts FDP auth cookies once via persistent Chrome profile (Playwright + 2FA fallback).
  2. Executes both canonical BigQuery SQL files on QaaS (core-logistics-t / BIGQUERY):
       - queries/ext_delivered_last30d.sql
       - queries/ext_open_pendency_pivot_sep_nov.sql
  3. Polls until SUCCESSFUL and downloads CSV results directly via QaaS REST API.
  4. Applies configured NL forward_delivered_count overrides (e.g., 2026-12-02..2026-12-06).
  5. Appends / updates run-over-run cohort total in data/ext_pendency_dod_daily.csv (IST).
  6. Writes data/metadata.json (DATA_BUILD, LAST_REFRESHED, PENDENCY_ALL_TOTAL, QaaS handles)
     and archives dated CSV snapshots. Optionally commits & pushes to Git.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests as http_requests
import yaml

from delivered_data import ensure_delivered_schema, write_delivered_csv

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

IST = ZoneInfo("Asia/Kolkata")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("ext_scraper")

ROOT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = ROOT_DIR / "config.yaml"

FDP_API_HEADERS = {
    "fdp-lens-api-key": "ce5234ac-a24b-4fe4-8679-2ebac0ec941c",
    "fdp-lens-app-name": "FlipQuery",
    "x-requested-with": "XMLHttpRequest",
    "cache-control": "no-cache",
}


def load_config(config_path: Path = CONFIG_PATH) -> dict:
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def get_credentials() -> tuple[str, str]:
    username = os.environ.get("FDP_USERNAME", "").strip()
    password = os.environ.get("FDP_PASSWORD", "").strip()
    if not username or not password:
        log.warning(
            "FDP_USERNAME / FDP_PASSWORD env vars not set. "
            "Relying on existing Chrome profile session (or manual login in browser)."
        )
    return username, password


def load_sql(sql_path: Path) -> str:
    if not sql_path.exists():
        raise FileNotFoundError(f"SQL file not found: {sql_path}")
    text = sql_path.read_text(encoding="utf-8").strip()
    lines = [line for line in text.splitlines() if not line.strip().startswith("--")]
    cleaned = "\n".join(lines).strip()

    yesterday_ist = (datetime.now(IST) - timedelta(days=1)).strftime("%Y%m%d")
    if "{end_date}" in cleaned:
        cleaned = cleaned.replace("{end_date}", yesterday_ist)
        log.info("Dynamic {end_date} set to %s (yesterday IST)", yesterday_ist)

    log.info("Loaded SQL from %s (%d chars)", sql_path.name, len(cleaned))
    return cleaned


def _file_size(path: Path) -> str:
    size = float(path.stat().st_size)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


# ── Step 1: Extract cookies via Playwright ────────────────────────────────────

def _test_api_cookies(cookies: dict[str, str], config: dict) -> bool:
    api_cfg = config.get("api", {})
    base = api_cfg.get("base_url", "http://fdp.fkinternal.com/p/fdp/lens/lensapi/queryapi")
    test_url = f"{base}/queries"
    try:
        resp = http_requests.get(
            test_url,
            cookies=cookies,
            headers=FDP_API_HEADERS,
            timeout=15,
            allow_redirects=False,
        )
        log.info("API cookie check: HTTP %d", resp.status_code)
        return resp.status_code not in (401, 403)
    except Exception as exc:
        log.warning("API cookie test failed: %s", exc)
        return False


def _do_login(page, login_cfg: dict, username: str, password: str) -> None:
    if not username or not password:
        log.info("No credentials in env; please sign in manually in the opened Chrome window.")
        return
    try:
        page.wait_for_selector(login_cfg["username_selector"], timeout=15_000)
    except Exception:
        log.warning("Login form selector not found at %s; waiting for manual login.", page.url)
        return

    page.fill(login_cfg["username_selector"], username)
    page.fill(login_cfg["password_selector"], password)

    try:
        idp_sel = login_cfg.get("idp_dropdown_selector", "select")
        if page.locator(idp_sel).count() > 0:
            page.select_option(idp_sel, label=login_cfg.get("idp_value", "Flipkart LDAP"))
    except Exception:
        pass

    page.click(login_cfg["submit_selector"])


def _wait_for_fdp(page, max_wait_ms: int) -> None:
    max_seconds = max_wait_ms // 1000
    for elapsed in range(0, max_seconds, 3):
        time.sleep(3)
        try:
            if "fdp.fkinternal.com" in page.url and "login" not in page.url.lower():
                log.info("Authenticated on FDP after ~%ds", elapsed + 3)
                return
        except Exception:
            continue
    raise TimeoutError("Timed out waiting for FDP authentication / 2FA.")


def extract_cookies(config: dict, username: str, password: str) -> dict[str, str]:
    from playwright.sync_api import sync_playwright

    browser_cfg = config.get("browser", {})
    profile_dir = ROOT_DIR / browser_cfg.get("profile_dir", ".chrome_profile")
    profile_dir.mkdir(parents=True, exist_ok=True)
    login_cfg = config.get("login", {})

    log.info("Extracting FDP auth cookies from Chrome profile (%s)...", profile_dir.name)
    cookies: dict[str, str] = {}

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            channel="chrome",
            headless=browser_cfg.get("headless", False),
            viewport={"width": 1280, "height": 720},
            args=["--disable-blink-features=AutomationControlled"],
        )

        page = context.pages[0] if context.pages else context.new_page()
        timeout = browser_cfg.get("timeout_ms", 60_000)
        post_login_wait = login_cfg.get("post_login_timeout_ms", 180_000)

        try:
            page.goto(config["site"]["base_url"], timeout=timeout)
            time.sleep(3)
            current_url = page.url

            if "fdp.fkinternal.com" in current_url and "login" not in current_url.lower():
                log.info("Session active on FDP domain.")
            elif "2ndFactor" in current_url:
                log.info("2FA required — please complete 2FA in the Chrome window...")
                _wait_for_fdp(page, post_login_wait)
            else:
                log.info("Login required at: %s", current_url)
                _do_login(page, login_cfg, username, password)
                time.sleep(3)
                if "2ndFactor" in page.url or "fdp.fkinternal.com" not in page.url:
                    log.info("Waiting for login / 2FA completion...")
                    _wait_for_fdp(page, post_login_wait)

            log.info("Visiting query workspace to refresh Lens API cookies...")
            page.goto(config["site"]["query_url"], timeout=timeout)
            time.sleep(3)

            for c in context.cookies("http://fdp.fkinternal.com"):
                cookies[c["name"]] = c["value"]
            log.info("Extracted %d cookies", len(cookies))

            if cookies and not _test_api_cookies(cookies, config):
                log.warning("Cookies are stale — forcing fresh login...")
                page.goto(config["site"]["base_url"] + "/s/fdp/login", timeout=timeout)
                time.sleep(2)
                if "fdp.fkinternal.com/query" not in page.url:
                    if "2ndFactor" not in page.url:
                        _do_login(page, login_cfg, username, password)
                        time.sleep(3)
                    _wait_for_fdp(page, post_login_wait)

                page.goto(config["site"]["query_url"], timeout=timeout)
                time.sleep(3)
                cookies.clear()
                for c in context.cookies("http://fdp.fkinternal.com"):
                    cookies[c["name"]] = c["value"]
                log.info("Re-extracted %d fresh cookies", len(cookies))
        finally:
            try:
                context.close()
            except Exception:
                pass

    if not cookies:
        raise RuntimeError("No cookies extracted from FDP session.")
    return cookies


def build_api_session(cookies: dict[str, str]) -> http_requests.Session:
    session = http_requests.Session()
    for name, value in cookies.items():
        session.cookies.set(name, value, domain="fdp.fkinternal.com")
    session.headers.update(FDP_API_HEADERS)
    session.headers["accept"] = "application/json; q=1.0, text/*; q=0.8, */*; q=0.1"
    return session


# ── Step 2: Submit, Poll & Download via QaaS API ──────────────────────────────

def submit_query(session: http_requests.Session, config: dict, sql: str, job_name: str) -> str:
    api_cfg = config.get("api", {})
    base = api_cfg.get("base_url", "http://fdp.fkinternal.com/p/fdp/lens/lensapi/queryapi")
    submit_url = f"{base}/queries"

    form_fields = {
        "sessionid": (None, "undefined"),
        "query": (None, sql),
        "operation": (None, "execute"),
        "appendEOF": (None, "true"),
        "sourceName": (None, api_cfg.get("source_name", "BIGQUERY")),
        "queue": (None, api_cfg.get("queue_name", "fulfillment_adhoc")),
        "rhNodeId": (None, api_cfg.get("team_name", "core-logistics-t")),
    }

    log.info("[%s] Submitting query to %s (Source=%s, Queue=%s, Team=%s)",
             job_name, submit_url,
             form_fields["sourceName"][1], form_fields["queue"][1], form_fields["rhNodeId"][1])

    submit_timeout = int(api_cfg.get("submit_timeout_seconds", 300))
    max_attempts = int(api_cfg.get("submit_max_attempts", 4))
    retryable = {400, 408, 429, 500, 502, 503, 504}
    resp = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = session.post(submit_url, files=form_fields, timeout=submit_timeout)
        except http_requests.RequestException as exc:
            if attempt >= max_attempts:
                raise RuntimeError(f"[{job_name}] Query submission failed: {exc}") from exc
            wait_s = min(30, 5 * attempt)
            log.warning("[%s] Submit attempt %d/%d error: %s; retry in %ds", job_name, attempt, max_attempts, exc, wait_s)
            time.sleep(wait_s)
            continue

        if resp.status_code in (200, 201, 202):
            break

        body_snip = resp.text[:800]
        timed_out = "timed out" in body_snip.lower() or "timeout" in body_snip.lower()
        if resp.status_code in retryable and timed_out and attempt < max_attempts:
            wait_s = min(45, 10 * attempt)
            log.warning(
                "[%s] Submit attempt %d/%d HTTP %s (retryable); retry in %ds — %s",
                job_name,
                attempt,
                max_attempts,
                resp.status_code,
                wait_s,
                body_snip[:200],
            )
            time.sleep(wait_s)
            continue

        raise RuntimeError(f"[{job_name}] Query submission failed ({resp.status_code}): {body_snip}")

    if resp is None or resp.status_code not in (200, 201, 202):
        raise RuntimeError(f"[{job_name}] Query submission failed after {max_attempts} attempts")

    try:
        data = resp.json()
        handle_id = (
            data.get("data", {}).get("handleId")
            or data.get("queryHandle", {}).get("handleId")
            or data.get("handleId")
        )
        if handle_id:
            log.info("[%s] Submitted — handleId: %s", job_name, handle_id)
            return handle_id
    except Exception:
        pass

    handle_match = re.search(r"<handleId>([^<]+)</handleId>", resp.text)
    if handle_match:
        handle_id = handle_match.group(1)
        log.info("[%s] Submitted — handleId: %s", job_name, handle_id)
        return handle_id

    raise RuntimeError(f"[{job_name}] Could not parse handleId from: {resp.text[:500]}")


def poll_status(session: http_requests.Session, config: dict, handle_id: str, job_name: str) -> dict:
    api_cfg = config.get("api", {})
    base = api_cfg.get("base_url", "http://fdp.fkinternal.com/p/fdp/lens/lensapi/queryapi")
    status_url = f"{base}/queries/{handle_id}"
    max_wait = int(api_cfg.get("max_wait_seconds", 900))
    poll_interval = int(api_cfg.get("poll_interval_seconds", 15))

    log.info("[%s] Polling %s (max %ds)...", job_name, status_url, max_wait)
    elapsed = 0
    while elapsed < max_wait:
        time.sleep(poll_interval)
        elapsed += poll_interval

        try:
            resp = session.get(status_url, timeout=30)
        except Exception as exc:
            log.warning("[%s] Poll request error: %s", job_name, exc)
            continue

        if resp.status_code != 200:
            log.warning("[%s] Poll HTTP %d: %s", job_name, resp.status_code, resp.text[:250])
            continue

        try:
            data = resp.json()
        except Exception:
            continue

        raw_status = data.get("status", {})
        if isinstance(raw_status, dict):
            status = str(raw_status.get("status", "")).lower()
            result_available = raw_status.get("isResultSetAvailable", False)
        else:
            status = str(raw_status).lower()
            result_available = data.get("isResultSetAvailable", False)

        log.info("[%s] [%ds/%ds] status=%s | resultAvailable=%s",
                 job_name, elapsed, max_wait, status, result_available)

        if status in ("completed", "succeeded", "success", "successful", "done", "finished"):
            return data

        if status in ("failed", "error", "cancelled", "killed"):
            raise RuntimeError(f"[{job_name}] Query {status}: {json.dumps(data)[:600]}")

    raise TimeoutError(f"[{job_name}] Query {handle_id} timed out after {max_wait}s")


def download_results(
    session: http_requests.Session,
    config: dict,
    handle_id: str,
    result_data: dict,
    dest_path: Path,
    job_name: str,
) -> Path:
    api_cfg = config.get("api", {})
    base = api_cfg.get("base_url", "http://fdp.fkinternal.com/p/fdp/lens/lensapi/queryapi")

    signed_url = result_data.get("signedUrl")
    result_set_path = result_data.get("resultSetPath")
    download_url = (
        result_data.get("downloadUrl")
        or result_data.get("resultUrl")
        or signed_url
    )

    if not download_url:
        candidates = [
            f"{base}/queries/{handle_id}/results/download",
            f"{base}/queries/{handle_id}/download",
            f"{base}/query/{handle_id}/results/download",
            f"{base}/savedqueries/{handle_id}/results/download",
            f"{base}/queries/{handle_id}/results",
            f"http://fdp.fkinternal.com/p/fdp/lens/lensapi/queryapi/results/{handle_id}/download",
        ]
        if result_set_path:
            candidates.insert(0, f"{base}/results/download?path={result_set_path}")
            candidates.insert(0, str(result_set_path))

        for url in candidates:
            try:
                resp = session.get(url, timeout=60, stream=True, allow_redirects=True)
                ct = resp.headers.get("Content-Type", "")
                cl = int(resp.headers.get("Content-Length", "0") or "0")
                if resp.status_code == 200 and (
                    "csv" in ct or "octet" in ct or "text/plain" in ct or cl > 100
                ):
                    download_url = url
                    break
            except Exception:
                continue

    if not download_url:
        raise RuntimeError(
            f"[{job_name}] Could not discover CSV download URL for handle {handle_id}. "
            f"Check http://fdp.fkinternal.com/query/result/{handle_id}"
        )

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    log.info("[%s] Downloading CSV from %s -> %s", job_name, download_url, dest_path)
    resp = session.get(download_url, timeout=300, stream=True)
    resp.raise_for_status()

    with open(dest_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            f.write(chunk)

    log.info("[%s] Saved %s (%s)", job_name, dest_path.name, _file_size(dest_path))
    return dest_path


# ── Step 3: Playbook Post-Processing (NL Overrides, DoD Log, Metadata) ────────

def apply_nl_overrides(delivered_csv: Path, overrides: dict[str, int]) -> list[str]:
    """
    Playbook Section 4.3: Replace NL forward_delivered_count on configured dates
    with combined (Delivered + Delivery_Update) ops counts.
    """
    if not overrides:
        return []

    df = ensure_delivered_schema(pd.read_csv(delivered_csv))

    applied_dates: list[str] = []
    for dt_str, combined_val in overrides.items():
        mask = (df["supply_chain_type"].astype(str).str.upper() == "NL") & (
            df["reporting_date"] == str(dt_str)
        )
        if mask.any():
            old_val = int(df.loc[mask, "forward_delivered_count"].iloc[0])
            df.loc[mask, "forward_delivered_count"] = int(combined_val)
            applied_dates.append(str(dt_str))
            log.info("Applied NL forward override on %s: %d -> %d", dt_str, old_val, int(combined_val))

    write_delivered_csv(delivered_csv, df)
    return applied_dates


def update_pendency_dod(
    pendency_csv: Path,
    dod_csv: Path,
    snapshot_date_ist: str,
    source_label: str = "qaas_api",
) -> tuple[int, int | None]:
    """
    Playbook Section 4.4: Read Final_Status == 'All', column 'All' from pendency pivot,
    compute dod_change vs previous stored run, and append/update ext_pendency_dod_daily.csv.
    """
    piv_df = pd.read_csv(pendency_csv)
    all_row = piv_df[piv_df["Final_Status"].astype(str).str.strip() == "All"]
    if all_row.empty:
        total_pendency = int(piv_df["All"].sum())
    else:
        total_pendency = int(all_row["All"].iloc[0])

    dod_csv.parent.mkdir(parents=True, exist_ok=True)
    if dod_csv.exists():
        dod_df = pd.read_csv(dod_csv)
    else:
        dod_df = pd.DataFrame(columns=["snapshot_date", "total_pendency", "dod_change", "source"])

    # Remove existing entry for today if re-running on the same IST day (idempotent daily run)
    prior_rows = dod_df[dod_df["snapshot_date"].astype(str) != snapshot_date_ist].copy()

    if prior_rows.empty:
        dod_change = None
    else:
        prev_total = int(prior_rows["total_pendency"].iloc[-1])
        dod_change = total_pendency - prev_total

    new_row = pd.DataFrame(
        [
            {
                "snapshot_date": snapshot_date_ist,
                "total_pendency": total_pendency,
                "dod_change": "" if dod_change is None else int(dod_change),
                "source": source_label,
            }
        ]
    )
    updated_df = pd.concat([prior_rows, new_row], ignore_index=True)
    updated_df.to_csv(dod_csv, index=False)
    log.info(
        "Updated DoD log (%s): snapshot=%s | total_pendency=%s | dod_change=%s",
        dod_csv.name,
        snapshot_date_ist,
        f"{total_pendency:,}",
        "N/A" if dod_change is None else f"{dod_change:+,}",
    )
    return total_pendency, dod_change


def write_metadata_and_archive(
    config: dict,
    delivered_csv: Path,
    pendency_csv: Path,
    delivered_handle: str,
    pendency_handle: str,
    pendency_all_total: int,
    dod_change: int | None,
    applied_overrides: list[str],
) -> Path:
    now_ist = datetime.now(IST)
    data_build = now_ist.strftime("%Y%m%d-%H%M")
    last_refreshed = now_ist.strftime("%d %b %Y · %H:%M IST")
    date_tag = now_ist.strftime("%Y%m%d")

    deliv_df = ensure_delivered_schema(pd.read_csv(delivered_csv))
    delivered_through = str(pd.to_datetime(deliv_df["reporting_date"]).max().strftime("%Y-%m-%d"))

    archive_dir = ROOT_DIR / config.get("paths", {}).get("archive_dir", "data/archive")
    archive_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(delivered_csv, archive_dir / f"ext_delivered_last30d_{date_tag}.csv")
    shutil.copy2(pendency_csv, archive_dir / f"ext_open_pendency_pivot_{date_tag}.csv")

    base_result_url = "http://fdp.fkinternal.com/query/result"
    metadata = {
        "data_build": data_build,
        "last_refreshed": last_refreshed,
        "refresh_date_title": now_ist.strftime("%d %b %Y"),
        "delivered_through": delivered_through,
        "pendency_all_total": pendency_all_total,
        "pendency_dod_change": dod_change,
        "qaas_delivered_handle": delivered_handle,
        "qaas_delivered_url": f"{base_result_url}/{delivered_handle}",
        "qaas_pendency_handle": pendency_handle,
        "qaas_pendency_url": f"{base_result_url}/{pendency_handle}",
        "applied_nl_override_dates": applied_overrides,
    }

    meta_path = ROOT_DIR / config.get("paths", {}).get("metadata_json", "data/metadata.json")
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    log.info("Wrote metadata -> %s (DATA_BUILD=%s)", meta_path.relative_to(ROOT_DIR), data_build)
    return meta_path


def git_push(files: list[Path], config: dict) -> None:
    gh_cfg = config.get("github", {})
    if not gh_cfg.get("enabled", False):
        log.info("GitHub auto-push disabled in config.yaml")
        return

    now_ist_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")
    message = gh_cfg.get("commit_message", "chore: refresh EXT ops data ({date})").replace(
        "{date}", now_ist_str
    )
    branch = gh_cfg.get("branch", "main")
    remote = gh_cfg.get("remote", "origin")
    repo_path = Path(gh_cfg.get("repo_path", "."))
    if not repo_path.is_absolute():
        repo_path = ROOT_DIR / repo_path

    rel_paths = [str(p.resolve().relative_to(repo_path.resolve())) for p in files if p.exists()]
    commands = [
        ["git", "add", *rel_paths],
        ["git", "commit", "-m", message],
        ["git", "push", remote, branch],
    ]
    for cmd in commands:
        result = subprocess.run(cmd, cwd=str(repo_path), capture_output=True, text=True)
        if result.returncode != 0:
            combined = result.stdout + result.stderr
            if "nothing to commit" in combined.lower():
                log.info("Git: no new changes to commit.")
                return
            raise RuntimeError(f"Git command failed ({' '.join(cmd)}):\n{combined}")

    log.info("Git: pushed %d refreshed files to %s/%s", len(rel_paths), remote, branch)


# ── CLI Entrypoint ────────────────────────────────────────────────────────────

def run_pipeline(postprocess_only: bool = False, delivered_handle: str = "manual", pendency_handle: str = "manual") -> None:
    log.info("=" * 62)
    log.info("  EXT Operations FDP / QaaS Data Refresh Pipeline")
    log.info("=" * 62)

    config = load_config()
    jobs_cfg = config["jobs"]
    delivered_csv = ROOT_DIR / jobs_cfg["delivered"]["output_csv"]
    pendency_csv = ROOT_DIR / jobs_cfg["pendency"]["output_csv"]
    dod_csv = ROOT_DIR / config["paths"]["dod_csv"]

    if not postprocess_only:
        username, password = get_credentials()
        cookies = extract_cookies(config, username, password)
        session = build_api_session(cookies)

        # Job 1: Delivered Last 30d (NL + Large)
        deliv_sql = load_sql(ROOT_DIR / jobs_cfg["delivered"]["sql_file"])
        delivered_handle = submit_query(session, config, deliv_sql, "delivered_30d")
        deliv_res = poll_status(session, config, delivered_handle, "delivered_30d")
        download_results(session, config, delivered_handle, deliv_res, delivered_csv, "delivered_30d")

        # Job 2: Open Pendency Pivot (Sep-Dec + All)
        pend_sql = load_sql(ROOT_DIR / jobs_cfg["pendency"]["sql_file"])
        pendency_handle = submit_query(session, config, pend_sql, "pendency_pivot")
        pend_res = poll_status(session, config, pendency_handle, "pendency_pivot")
        download_results(session, config, pendency_handle, pend_res, pendency_csv, "pendency_pivot")
    else:
        log.info("Running in --postprocess-only mode using existing CSVs in data/...")

    # Apply NL forward overrides (Playbook Section 4.3)
    overrides = config.get("overrides", {}).get("nl_forward_delivered", {}) or {}
    applied = apply_nl_overrides(delivered_csv, overrides)

    # Update DoD log (Playbook Section 4.4)
    today_ist = datetime.now(IST).strftime("%Y-%m-%d")
    source_tag = "manual_postprocess" if postprocess_only else f"qaas:{pendency_handle[:12]}"
    total_pendency, dod_change = update_pendency_dod(
        pendency_csv=pendency_csv,
        dod_csv=dod_csv,
        snapshot_date_ist=today_ist,
        source_label=source_tag,
    )

    # Update metadata.json & dated archives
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

    # Optional Git push
    git_push([delivered_csv, pendency_csv, dod_csv, meta_path], config)

    log.info("=" * 62)
    log.info("  Refresh Complete! PENDENCY_ALL_TOTAL = %s", f"{total_pendency:,}")
    log.info("=" * 62)


def main() -> None:
    parser = argparse.ArgumentParser(description="EXT Ops FDP / QaaS Data Puller")
    parser.add_argument(
        "--postprocess-only",
        action="store_true",
        help="Skip FDP API pull; apply NL overrides, update DoD log, and rebuild metadata from existing CSVs.",
    )
    args = parser.parse_args()
    try:
        run_pipeline(postprocess_only=args.postprocess_only)
    except Exception as exc:
        log.error("Pipeline failed: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
