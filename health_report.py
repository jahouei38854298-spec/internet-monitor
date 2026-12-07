#!/usr/bin/env python3

import argparse
import csv
import json
import re
import sqlite3
import subprocess
import sys

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


PROJECT = Path(__file__).resolve().parent
LOCAL_TZ = ZoneInfo("Asia/Tehran")
GAP_PATTERN = re.compile(
    r"start=(\d+);end=(\d+);missing_seconds=(\d+)"
)


def parse_datetime(value):
    parsed = datetime.fromisoformat(value)

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=LOCAL_TZ)

    return int(parsed.timestamp())


def display_time(timestamp):
    if timestamp is None:
        return "No data"

    return datetime.fromtimestamp(
        timestamp, LOCAL_TZ
    ).strftime("%Y-%m-%d %H:%M:%S")


def get_service_status():
    try:
        result = subprocess.run(
            ["systemctl", "is-active", "internet-monitor.service"],
            capture_output=True,
            text=True,
            timeout=5
        )
        return result.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def calculate_missing_ranges(intervals, start_ts, end_ts):
    """
    Build uncovered time ranges from stored one-second intervals.
    Intervals are clipped to the requested reporting range.
    """
    covered = []

    for start, end in intervals:
        left = max(start, start_ts)
        right = min(end, end_ts)

        if right > left:
            covered.append((left, right))

    covered.sort()

    merged = []

    for left, right in covered:
        if not merged or left > merged[-1][1]:
            merged.append([left, right])
        else:
            merged[-1][1] = max(merged[-1][1], right)

    missing = []
    cursor = start_ts

    for left, right in merged:
        if left > cursor:
            missing.append((cursor, left))

        cursor = max(cursor, right)

    if cursor < end_ts:
        missing.append((cursor, end_ts))

    return missing, merged


def load_health(database_path, start_ts, end_ts, poll_interval):
    if end_ts <= start_ts:
        raise ValueError("End time must be after start time")

    now = int(datetime.now(timezone.utc).timestamp())
    stale_limit = max(30, poll_interval * 3)

    # در گزارش زنده، انتهای بازه را تا پایان مهلت دریافت نمونه
    # در وضعیت انتظار نگه می‌داریم، نه قطعی.
    pending_seconds = 0
    if end_ts >= now - stale_limit:
        pending_seconds = min(stale_limit, end_ts - start_ts)

    assessment_end = end_ts - pending_seconds

    con = sqlite3.connect(database_path)
    con.row_factory = sqlite3.Row

    try:
        integrity = con.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]

        sample_stats = con.execute("""
            SELECT COUNT(*) AS count,
                   MIN(timestamp) AS first_ts,
                   MAX(timestamp) AS last_ts
            FROM samples
            WHERE timestamp >= ? AND timestamp < ?
        """, (start_ts, assessment_end)).fetchone()

        latest_sample = con.execute("""
            SELECT MAX(timestamp) FROM samples
        """).fetchone()[0]

        interval_rows = con.execute("""
            SELECT start_ts, end_ts,
                   download_bytes, upload_bytes, total_bytes
            FROM intervals
            WHERE end_ts > ? AND start_ts < ?
            ORDER BY start_ts
        """, (start_ts, assessment_end)).fetchall()

        intervals = [
            (row["start_ts"], row["end_ts"])
            for row in interval_rows
        ]

        missing_ranges, merged_ranges = calculate_missing_ranges(
            intervals, start_ts, assessment_end
        )

        covered_seconds = sum(
            right - left for left, right in merged_ranges
        )

        expected_seconds = assessment_end - start_ts
        missing_seconds = expected_seconds - covered_seconds

        download_bytes = sum(
            row["download_bytes"] for row in interval_rows
        )
        upload_bytes = sum(
            row["upload_bytes"] for row in interval_rows
        )

        gap_rows = con.execute("""
            SELECT previous_ts,
                   timestamp AS next_ts,
                   fetched_at AS next_fetched_at
            FROM (
                SELECT timestamp,
                       fetched_at,
                       LAG(timestamp) OVER (ORDER BY timestamp)
                           AS previous_ts
                FROM samples
                WHERE timestamp <= ?
            )
            WHERE previous_ts IS NOT NULL
              AND timestamp - previous_ts > 1
              AND previous_ts < ?
              AND timestamp > ?
            ORDER BY previous_ts
        """, (assessment_end, assessment_end, start_ts)).fetchall()

        first_collector_start_row = con.execute("""
            SELECT MIN(event_ts)
            FROM collector_events
            WHERE event_type = 'collector_started'
        """).fetchone()

        first_collector_start = first_collector_start_row[0]

        actual_gaps = []
        for row in gap_rows:
            gap_start = max(row["previous_ts"] + 1, start_ts)
            gap_end = min(row["next_ts"], assessment_end)
            if gap_end > gap_start:
                actual_gaps.append({
                    "start": gap_start,
                    "end": gap_end,
                    "missing_seconds": gap_end - gap_start,
                    "previous_sample": row["previous_ts"],
                    "next_sample": row["next_ts"],
                    "next_sample_fetched_at": row["next_fetched_at"]
                })

        events = con.execute("""
            SELECT event_ts, event_type, details
            FROM collector_events
            ORDER BY event_ts, id
        """).fetchall()

        relevant_events = []
        sample_gaps = []

        for event in events:
            details = event["details"] or ""

            if event["event_type"] == "sample_gap":
                match = GAP_PATTERN.search(details)

                if not match:
                    continue

                gap_start, gap_end, gap_missing = map(
                    int, match.groups()
                )

                if gap_start < assessment_end and gap_end > start_ts:
                    sample_gaps.append({
                        "start": max(gap_start, start_ts),
                        "end": min(gap_end, assessment_end),
                        "missing_seconds": (
                            min(gap_end, assessment_end)
                            - max(gap_start, start_ts)
                        ),
                        "event_ts": event["event_ts"],
                        "details": details
                    })

            elif start_ts <= event["event_ts"] < assessment_end:
                relevant_events.append({
                    "timestamp": event["event_ts"],
                    "type": event["event_type"],
                    "details": details
                })

        recorded_gap_pairs = set()
        for gap in sample_gaps:
            match = GAP_PATTERN.search(gap["details"])
            if match:
                gap_start, gap_end, _ = map(int, match.groups())
                recorded_gap_pairs.add((gap_start, gap_end))

        for gap in actual_gaps:
            gap["recorded_event"] = (
                gap["previous_sample"],
                gap["next_sample"]
            ) in recorded_gap_pairs

            fetched_at = gap["next_sample_fetched_at"]

            if gap["recorded_event"]:
                gap["status"] = "RECORDED"
            elif first_collector_start is None:
                gap["status"] = "UNKNOWN_NO_START_EVENT"
            elif fetched_at < first_collector_start:
                gap["status"] = "BEFORE_COLLECTOR_START"
            else:
                gap["status"] = "UNRECORDED_DURING_COLLECTION"

        pre_collector_gaps = [
            gap for gap in actual_gaps
            if gap["status"] == "BEFORE_COLLECTOR_START"
        ]

        unrecorded_gaps = [
            gap for gap in actual_gaps
            if gap["status"] == "UNRECORDED_DURING_COLLECTION"
        ]

        if latest_sample is None:
            sample_age = None
            sample_status = "NO_DATA"
        else:
            sample_age = max(0, now - latest_sample)
            sample_status = (
                "FRESH" if sample_age <= stale_limit else "STALE"
            )

        service_status = get_service_status()

        return {
            "integrity": integrity,
            "start": start_ts,
            "end": end_ts,
            "assessment_end": assessment_end,
            "pending_seconds": pending_seconds,
            "expected_seconds": expected_seconds,
            "covered_seconds": covered_seconds,
            "missing_seconds": missing_seconds,
            "coverage_percent": (
                covered_seconds / expected_seconds * 100
            ),
            "sample_count": sample_stats["count"],
            "first_sample": sample_stats["first_ts"],
            "last_sample_in_range": sample_stats["last_ts"],
            "latest_sample": latest_sample,
            "sample_age": sample_age,
            "sample_status": sample_status,
            "service_status": service_status,
            "download_bytes": download_bytes,
            "upload_bytes": upload_bytes,
            "total_bytes": download_bytes + upload_bytes,
            "missing_ranges": missing_ranges,
            "sample_gaps": sample_gaps,
            "actual_gaps": actual_gaps,
            "pre_collector_gaps": pre_collector_gaps,
            "unrecorded_gaps": unrecorded_gaps,
            "unrecorded_gap_count": len(unrecorded_gaps),
            "pre_collector_gap_count": len(pre_collector_gaps),
            "first_collector_start": first_collector_start,
            "events": relevant_events
        }

    finally:
        con.close()


def write_csv(path, report):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fields = [
        "record_type",
        "start",
        "end",
        "assessment_end",
        "pending_seconds",
        "expected_seconds",
        "covered_seconds",
        "missing_seconds",
        "coverage_percent",
        "sample_count",
        "latest_sample",
        "sample_age_seconds",
        "sample_status",
        "service_status",
        "actual_gap_count",
        "recorded_gap_event_count",
        "pre_collector_gap_count",
        "unrecorded_gap_count",
        "download_bytes",
        "upload_bytes",
        "total_bytes",
        "event_type",
        "details"
    ]

    with path.open(
        "w", encoding="utf-8-sig", newline=""
    ) as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()

        writer.writerow({
            "record_type": "SUMMARY",
            "start": display_time(report["start"]),
            "end": display_time(report["end"]),
            "assessment_end": display_time(report["assessment_end"]),
            "pending_seconds": report["pending_seconds"],
            "expected_seconds": report["expected_seconds"],
            "covered_seconds": report["covered_seconds"],
            "missing_seconds": report["missing_seconds"],
            "coverage_percent": round(
                report["coverage_percent"], 3
            ),
            "sample_count": report["sample_count"],
            "latest_sample": display_time(
                report["latest_sample"]
            ),
            "sample_age_seconds": report["sample_age"],
            "sample_status": report["sample_status"],
            "service_status": report["service_status"],
            "actual_gap_count": len(report["actual_gaps"]),
            "recorded_gap_event_count": len(report["sample_gaps"]),
            "pre_collector_gap_count": report["pre_collector_gap_count"],
            "unrecorded_gap_count": report["unrecorded_gap_count"],
            "download_bytes": round(report["download_bytes"], 2),
            "upload_bytes": round(report["upload_bytes"], 2),
            "total_bytes": round(report["total_bytes"], 2)
        })

        for start, end in report["missing_ranges"]:
            writer.writerow({
                "record_type": "MISSING_RANGE",
                "start": display_time(start),
                "end": display_time(end),
                "missing_seconds": end - start,
                "details": "Uncovered interval derived from database"
            })

        for gap in report["actual_gaps"]:
            writer.writerow({
                "record_type": "ACTUAL_SAMPLE_GAP",
                "start": display_time(gap["start"]),
                "end": display_time(gap["end"]),
                "missing_seconds": gap["missing_seconds"],
                "event_type": gap["status"],
                "details": (
                    f'previous_sample={gap["previous_sample"]};'
                    f'next_sample={gap["next_sample"]}'
                )
            })

        for gap in report["sample_gaps"]:
            writer.writerow({
                "record_type": "SAMPLE_GAP_EVENT",
                "start": display_time(gap["start"]),
                "end": display_time(gap["end"]),
                "missing_seconds": gap["missing_seconds"],
                "event_type": "sample_gap",
                "details": gap["details"]
            })

        for event in report["events"]:
            writer.writerow({
                "record_type": "EVENT",
                "start": display_time(event["timestamp"]),
                "event_type": event["type"],
                "details": event["details"]
            })


def print_report(report):
    print("\n========== INTERNET MONITOR HEALTH ==========")
    print("Database integrity:", report["integrity"])
    print("Collector service:", report["service_status"])

    print("\n========== REPORT RANGE ==========")
    print("Start:", display_time(report["start"]))
    print("End:", display_time(report["end"]))
    print("Assessment end:", display_time(report["assessment_end"]))
    print("Pending tail:", report["pending_seconds"], "seconds")

    print("\n========== DATA QUALITY ==========")
    print("Samples:", report["sample_count"])
    print("Expected seconds:", report["expected_seconds"])
    print("Covered seconds:", report["covered_seconds"])
    print("Missing seconds:", report["missing_seconds"])
    print("Coverage: {:.3f}%".format(
        report["coverage_percent"]
    ))
    print("Uncovered ranges:", len(report["missing_ranges"]))
    print("Actual gaps between samples:", len(report["actual_gaps"]))
    print("Recorded sample_gap events:", len(report["sample_gaps"]))
    print("Gaps before collector start:", report["pre_collector_gap_count"])
    print("Unrecorded gaps during collection:", report["unrecorded_gap_count"])

    print("\\n========== ACTUAL SAMPLE GAPS ==========")
    if not report["actual_gaps"]:
        print("No gaps between samples.")
    else:
        for gap in report["actual_gaps"]:
            print(
                display_time(gap["start"]), "->",
                display_time(gap["end"]),
                "|", gap["missing_seconds"], "seconds",
                "|", gap["status"]
            )

    print("\n========== LATEST SAMPLE ==========")
    print("Latest sample:", display_time(report["latest_sample"]))
    print("Sample age:", report["sample_age"], "seconds")
    print("Sample status:", report["sample_status"])

    print("\n========== TRAFFIC ==========")
    print("Download MiB: {:.4f}".format(
        report["download_bytes"] / 1024**2
    ))
    print("Upload MiB: {:.4f}".format(
        report["upload_bytes"] / 1024**2
    ))
    print("Total MiB: {:.4f}".format(
        report["total_bytes"] / 1024**2
    ))

    print("\n========== MISSING RANGES ==========")
    if not report["missing_ranges"]:
        print("No missing ranges.")
    else:
        for start, end in report["missing_ranges"]:
            print(
                display_time(start), "->",
                display_time(end),
                "|", end - start, "seconds"
            )

    print("\n========== SAMPLE GAP EVENTS ==========")
    if not report["sample_gaps"]:
        print("No sample_gap events in this range.")
    else:
        for gap in report["sample_gaps"]:
            print(
                display_time(gap["start"]), "->",
                display_time(gap["end"]),
                "|", gap["missing_seconds"], "seconds"
            )

    print("\n========== COLLECTION EVENTS ==========")
    if not report["events"]:
        print("No collection events in this range.")
    else:
        for event in report["events"]:
            print(
                display_time(event["timestamp"]),
                "|", event["type"],
                "|", event["details"]
            )


def main():
    parser = argparse.ArgumentParser(
        description="Internet monitor data quality and health report"
    )

    parser.add_argument(
        "--hours",
        type=float,
        default=24,
        help="Rolling range in hours (default: 24)"
    )
    parser.add_argument("--start", help="Local start datetime")
    parser.add_argument("--end", help="Local end datetime")
    parser.add_argument("--csv", help="Optional CSV output path")

    args = parser.parse_args()

    if args.hours <= 0:
        parser.error("--hours must be greater than zero")

    if bool(args.start) != bool(args.end):
        parser.error("--start and --end must be provided together")

    config_path = PROJECT / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))

    database_path = PROJECT / config["database"]
    poll_interval = int(config["poll_interval_seconds"])

    if args.start:
        start_ts = parse_datetime(args.start)
        end_ts = parse_datetime(args.end)
    else:
        end_ts = int(datetime.now(timezone.utc).timestamp())
        start_ts = end_ts - int(args.hours * 3600)

    report = load_health(
        database_path,
        start_ts,
        end_ts,
        poll_interval
    )

    print_report(report)

    if args.csv:
        write_csv(args.csv, report)
        print("\nCSV saved:", args.csv)

    if report["integrity"] != "ok":
        return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
