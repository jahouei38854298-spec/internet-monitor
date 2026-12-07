#!/usr/bin/env python3

import argparse
import csv
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "internet_usage.db"
TZ = ZoneInfo("Asia/Tehran")


def parse_datetime(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt


def format_bytes(value):
    value = float(value)
    if value >= 1024 ** 3:
        return f"{value / 1024**3:.3f} GiB"
    if value >= 1024 ** 2:
        return f"{value / 1024**2:.3f} MiB"
    if value >= 1024:
        return f"{value / 1024:.2f} KiB"
    return f"{value:.0f} B"


def main():
    parser = argparse.ArgumentParser(
        description="Windows network traffic report"
    )
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--csv")
    args = parser.parse_args()

    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row

    try:
        if args.start:
            start_dt = parse_datetime(args.start)
            start_ts = start_dt.timestamp()
        else:
            row = con.execute(
                "SELECT MIN(start_ts) FROM windows_intervals"
            ).fetchone()
            if row[0] is None:
                raise RuntimeError("No Windows intervals available.")
            start_ts = row[0]
            start_dt = datetime.fromtimestamp(start_ts, TZ)

        if args.end:
            end_dt = parse_datetime(args.end)
            end_ts = end_dt.timestamp()
        else:
            row = con.execute(
                "SELECT MAX(end_ts) FROM windows_intervals"
            ).fetchone()
            if row[0] is None:
                raise RuntimeError("No Windows intervals available.")
            end_ts = row[0]
            end_dt = datetime.fromtimestamp(end_ts, TZ)

        if end_ts <= start_ts:
            raise ValueError("End must be later than start.")

        rows = con.execute("""
            SELECT start_ts, end_ts, duration_seconds,
                   download_bytes, upload_bytes, quality
            FROM windows_intervals
            WHERE start_ts < ? AND end_ts > ?
            ORDER BY start_ts
        """, (end_ts, start_ts)).fetchall()

        download = 0.0
        upload = 0.0
        normal_seconds = 0.0
        long_gap_seconds = 0.0
        interval_count = 0
        long_gap_count = 0

        for row in rows:
            overlap_start = max(start_ts, row["start_ts"])
            overlap_end = min(end_ts, row["end_ts"])
            overlap = max(0.0, overlap_end - overlap_start)

            if overlap <= 0:
                continue

            ratio = overlap / row["duration_seconds"]

            download += row["download_bytes"] * ratio
            upload += row["upload_bytes"] * ratio
            interval_count += 1

            if row["quality"] == "long_gap":
                long_gap_seconds += overlap
                long_gap_count += 1
            else:
                normal_seconds += overlap

        expected = end_ts - start_ts
        observed = normal_seconds + long_gap_seconds
        missing = max(0.0, expected - observed)

        normal_coverage = min(100.0, normal_seconds / expected * 100)
        observed_coverage = min(100.0, observed / expected * 100)

        total = download + upload

        print("\n" + "=" * 58)
        print("WINDOWS INTERNET TRAFFIC REPORT")
        print("=" * 58)
        print("Start:", start_dt.astimezone(TZ).isoformat())
        print("End:", end_dt.astimezone(TZ).isoformat())

        print("\nTRAFFIC")
        print("Download:", format_bytes(download))
        print("Upload:", format_bytes(upload))
        print("Total:", format_bytes(total))

        print("\nTIME COVERAGE")
        print("Expected seconds:", round(expected, 3))
        print("Normal covered seconds:", round(normal_seconds, 3))
        print("Long-gap seconds:", round(long_gap_seconds, 3))
        print("Observed seconds:", round(observed, 3))
        print("Missing seconds:", round(missing, 3))
        print("Normal coverage:", f"{normal_coverage:.3f}%")
        print("Observed coverage:", f"{observed_coverage:.3f}%")

        print("\nDATA QUALITY")
        print("Intervals:", interval_count)
        print("Long-gap intervals:", long_gap_count)

        print("\nNOTE")
        print("Long-gap traffic is included in totals.")
        print("Its exact timing within the gap is unknown.")
        print("Partial-boundary traffic is proportionally estimated.")

        if args.csv:
            output = Path(args.csv)
            output.parent.mkdir(parents=True, exist_ok=True)

            with output.open(
                "w", newline="", encoding="utf-8-sig"
            ) as file:
                writer = csv.writer(file)
                writer.writerow([
                    "start", "end",
                    "download_bytes", "upload_bytes", "total_bytes",
                    "expected_seconds", "normal_covered_seconds",
                    "long_gap_seconds", "observed_seconds",
                    "missing_seconds", "normal_coverage_percent",
                    "observed_coverage_percent",
                    "interval_count", "long_gap_count"
                ])
                writer.writerow([
                    start_dt.astimezone(TZ).isoformat(),
                    end_dt.astimezone(TZ).isoformat(),
                    round(download, 3),
                    round(upload, 3),
                    round(total, 3),
                    round(expected, 3),
                    round(normal_seconds, 3),
                    round(long_gap_seconds, 3),
                    round(observed, 3),
                    round(missing, 3),
                    round(normal_coverage, 3),
                    round(observed_coverage, 3),
                    interval_count,
                    long_gap_count,
                ])

            print("\nCSV:", output.resolve())

    finally:
        con.close()


if __name__ == "__main__":
    main()
