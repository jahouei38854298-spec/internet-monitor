#!/usr/bin/env python3

import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from calendar_utils import jalali_month_start, jalali_date_string

BASE = Path(__file__).resolve().parent
DB = BASE / "data" / "internet_usage.db"
REPORTS = BASE / "reports"
HTML = BASE / "dashboard.html"
TZ = ZoneInfo("Asia/Tehran")
HOST = "127.0.0.1"
PORT = 8765


def local_start(kind, now):
    current = now.astimezone(TZ)

    if kind == "today":
        start = current.replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    elif kind == "week":
        day = current.replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        days_since_saturday = (day.weekday() - 5) % 7
        start = day - timedelta(days=days_since_saturday)
    else:
        month_start = jalali_month_start(current.date())
        start = current.replace(
            year=month_start.year,
            month=month_start.month,
            day=month_start.day,
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )

    return start.timestamp()


def connection_state(service, sample_age):
    if service != "active":
        return "stopped", "سرویس دریافت اطلاعات Windows فعال نیست"

    if sample_age is None:
        return "waiting", "در انتظار دریافت اولین نمونه از Windows"

    if sample_age <= 5:
        return "connected", "دریافت اطلاعات از Windows برقرار است"

    if sample_age <= 30:
        return "recovering", "دریافت اطلاعات با تأخیر مواجه شده است"

    return "disconnected", "ارتباط با منبع اطلاعات Windows قطع شده است"


def allocate_interval(row, start, end):
    interval_start = row["start_ts"]
    interval_end = row["end_ts"]
    duration = row["duration_seconds"]

    overlap_start = max(interval_start, start)
    overlap_end = min(interval_end, end)
    overlap = max(0.0, overlap_end - overlap_start)

    if overlap <= 0 or duration <= 0:
        return 0.0, 0.0, 0.0

    ratio = overlap / duration

    return (
        row["download_bytes"] * ratio,
        row["upload_bytes"] * ratio,
        overlap,
    )


def get_data():
    now = datetime.now(TZ)
    now_ts = now.timestamp()
    since = now_ts - 24 * 3600

    with sqlite3.connect(
        f"file:{DB}?mode=ro", uri=True, timeout=5
    ) as con:
        con.row_factory = sqlite3.Row

        latest = con.execute("""
            SELECT timestamp_utc
            FROM windows_samples
            ORDER BY timestamp_utc DESC
            LIMIT 1
        """).fetchone()

        latest_interval = con.execute("""
            SELECT end_ts, duration_seconds,
                   download_bytes, upload_bytes
            FROM windows_intervals
            ORDER BY end_ts DESC
            LIMIT 1
        """).fetchone()

        summary_starts = {
            "today": local_start("today", now),
            "week": local_start("week", now),
            "month": local_start("month", now),
        }

        summary_totals = {
            name: {
                "download": 0.0,
                "upload": 0.0,
                "intervals": 0,
            }
            for name in summary_starts
        }

        summary_rows = con.execute("""
            SELECT start_ts, end_ts, duration_seconds,
                   download_bytes, upload_bytes
            FROM windows_intervals
            WHERE start_ts < ?
              AND end_ts > ?
            ORDER BY start_ts
        """, (now_ts, min(summary_starts.values()))).fetchall()

        for row in summary_rows:
            for name, start in summary_starts.items():
                down, up, overlap = allocate_interval(
                    row, start, now_ts
                )

                if overlap > 0:
                    summary_totals[name]["download"] += down
                    summary_totals[name]["upload"] += up
                    summary_totals[name]["intervals"] += 1

        summaries = {
            name: {
                "download": values["download"],
                "upload": values["upload"],
                "total": values["download"] + values["upload"],
                "intervals": values["intervals"],
            }
            for name, values in summary_totals.items()
        }

        rows = con.execute("""
            SELECT start_ts, end_ts, duration_seconds,
                   download_bytes, upload_bytes
            FROM windows_intervals
            WHERE start_ts < ?
              AND end_ts > ?
            ORDER BY start_ts
        """, (now_ts, since)).fetchall()

        buckets = {}

        for row in rows:
            cursor = max(row["start_ts"], since)
            interval_end = min(row["end_ts"], now_ts)
            duration = row["duration_seconds"]

            if duration <= 0:
                continue

            while cursor < interval_end:
                bucket_dt = datetime.fromtimestamp(
                    cursor, TZ
                ).replace(minute=0, second=0, microsecond=0)

                bucket_start = bucket_dt.timestamp()
                bucket_end = (bucket_dt + timedelta(hours=1)).timestamp()
                segment_end = min(interval_end, bucket_end)
                segment_duration = segment_end - cursor

                if segment_duration <= 0:
                    break

                key = int(bucket_start)

                bucket = buckets.setdefault(key, {
                    "time": bucket_dt.strftime("%H:%M"),
                    "download": 0.0,
                    "upload": 0.0,
                })

                ratio = segment_duration / duration

                bucket["download"] += (
                    row["download_bytes"] * ratio
                )
                bucket["upload"] += (
                    row["upload_bytes"] * ratio
                )

                cursor = segment_end

    age = None
    latest_time = None

    if latest:
        sample_dt = datetime.fromisoformat(
            latest["timestamp_utc"].replace("Z", "+00:00")
        ).astimezone(TZ)

        age = max(
            0.0,
            (now - sample_dt).total_seconds()
        )
        latest_time = sample_dt.isoformat()

    speed = {"download": 0.0, "upload": 0.0}

    if latest_interval and latest_interval["duration_seconds"] > 0:
        duration = latest_interval["duration_seconds"]

        speed = {
            "download": (
                latest_interval["download_bytes"] * 8
                / duration / 1_000_000
            ),
            "upload": (
                latest_interval["upload_bytes"] * 8
                / duration / 1_000_000
            ),
        }

    try:
        service_result = subprocess.run(
            [
                "systemctl",
                "is-active",
                "windows-internet-monitor-receiver.service",
            ],
            capture_output=True,
            text=True,
            timeout=3,
        )
        service = service_result.stdout.strip() or "unknown"
    except Exception:
        service = "unknown"

    connection_status, connection_message = connection_state(
        service, age
    )

    report_files = []

    for path in sorted(
        REPORTS.glob("*.csv"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    ):
        report_files.append({
            "name": path.name,
            "size": path.stat().st_size,
            "modified": (
                jalali_date_string(
                    datetime.fromtimestamp(path.stat().st_mtime, TZ).date()
                )
                + datetime.fromtimestamp(
                    path.stat().st_mtime, TZ
                ).strftime(" %H:%M")
            ),
        })

    return {
        "updated": now.isoformat(),
        "service": service,
        "connection_status": connection_status,
        "connection_message": connection_message,
        "sample_age": age,
        "latest_sample": latest_time,
        "speed_mbps": speed,
        "summaries": summaries,
        "history": [
            buckets[key] for key in sorted(buckets)
        ],
        "reports": report_files,
    }


class Handler(BaseHTTPRequestHandler):
    def send_bytes(self, data, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = unquote(self.path.split("?", 1)[0])

        if path == "/":
            if not HTML.exists():
                return self.send_bytes(
                    b"dashboard.html not found",
                    "text/plain",
                    404,
                )

            return self.send_bytes(
                HTML.read_bytes(),
                "text/html; charset=utf-8",
            )

        if path == "/api/data":
            try:
                payload = json.dumps(
                    get_data(),
                    ensure_ascii=False,
                ).encode("utf-8")

                return self.send_bytes(
                    payload,
                    "application/json; charset=utf-8",
                )
            except Exception as exc:
                payload = json.dumps({
                    "error": str(exc)
                }).encode("utf-8")

                return self.send_bytes(
                    payload,
                    "application/json",
                    500,
                )

        if path.startswith("/reports/"):
            name = Path(path[len("/reports/"):]).name
            target = REPORTS / name

            if not name.endswith(".csv") or not target.is_file():
                return self.send_bytes(
                    b"Not found",
                    "text/plain",
                    404,
                )

            data = target.read_bytes()

            self.send_response(200)
            self.send_header(
                "Content-Type",
                "text/csv; charset=utf-8",
            )
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{name}"',
            )
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        self.send_bytes(b"Not found", "text/plain", 404)

    def log_message(self, fmt, *args):
        print(
            "%s - %s" % (self.address_string(), fmt % args),
            flush=True,
        )


if __name__ == "__main__":
    if not DB.exists():
        raise SystemExit(f"Database not found: {DB}")

    if not HTML.exists():
        raise SystemExit(f"Dashboard HTML not found: {HTML}")

    print(
        f"Dashboard: http://{HOST}:{PORT}",
        flush=True,
    )

    ThreadingHTTPServer(
        (HOST, PORT), Handler
    ).serve_forever()
