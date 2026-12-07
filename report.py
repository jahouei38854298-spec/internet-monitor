import argparse
import calendar
import csv
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

DATABASE = "data/internet_usage.db"
LOCAL_TZ = ZoneInfo("Asia/Tehran")


def parse_local_datetime(value):
    try:
        result = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid date/time: {value}"
        ) from exc

    if result.tzinfo is None:
        result = result.replace(tzinfo=LOCAL_TZ)
    else:
        result = result.astimezone(LOCAL_TZ)

    return result


def floor_period(value, period):
    if period == "hourly":
        return value.replace(minute=0, second=0, microsecond=0)

    if period == "daily":
        return value.replace(hour=0, minute=0, second=0, microsecond=0)

    if period == "weekly":
        day = value.replace(hour=0, minute=0, second=0, microsecond=0)
        return day - timedelta(days=day.weekday())

    if period == "monthly":
        return value.replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )

    raise ValueError(f"Unsupported period: {period}")


def next_period(value, period):
    if period == "hourly":
        return value + timedelta(hours=1)

    if period == "daily":
        return value + timedelta(days=1)

    if period == "weekly":
        return value + timedelta(days=7)

    if period == "monthly":
        year = value.year + (1 if value.month == 12 else 0)
        month = 1 if value.month == 12 else value.month + 1
        return value.replace(year=year, month=month, day=1)

    raise ValueError(f"Unsupported period: {period}")


def make_period_ranges(period, count, now):
    current_start = floor_period(now, period)
    starts = [current_start]

    while len(starts) < count:
        previous = starts[0]

        if period == "hourly":
            previous -= timedelta(hours=1)
        elif period == "daily":
            previous -= timedelta(days=1)
        elif period == "weekly":
            previous -= timedelta(days=7)
        else:
            year = previous.year - (1 if previous.month == 1 else 0)
            month = 12 if previous.month == 1 else previous.month - 1
            previous = previous.replace(year=year, month=month, day=1)

        starts.insert(0, previous)

    ranges = []

    for start in starts:
        end = min(next_period(start, period), now)
        if end > start:
            ranges.append((start, end))

    return ranges


def make_custom_range(start, end):
    if end <= start:
        raise ValueError("End must be later than start")

    if end > datetime.now(LOCAL_TZ):
        raise ValueError("End cannot be in the future")

    return [(start, end)]


def fetch_bucket(database_path, start, end):
    start_ts = int(start.timestamp())
    end_ts = int(end.timestamp())

    with sqlite3.connect(database_path) as db:
        row = db.execute("""
            SELECT
                COUNT(*),
                COALESCE(SUM(download_bytes), 0),
                COALESCE(SUM(upload_bytes), 0),
                COALESCE(SUM(total_bytes), 0)
            FROM intervals
            WHERE start_ts >= ?
              AND end_ts <= ?
        """, (start_ts, end_ts)).fetchone()

    expected = end_ts - start_ts
    covered = row[0]

    return {
        "expected": expected,
        "covered": covered,
        "missing": max(0, expected - covered),
        "coverage": covered / expected * 100 if expected else 0,
        "download": row[1],
        "upload": row[2],
        "total": row[3],
    }


def format_bytes(value):
    mib = value / (1024 ** 2)
    gib = value / (1024 ** 3)
    return f"{mib:10.3f} MiB | {gib:9.5f} GiB"


def export_csv(csv_path, rows, totals, title):
    path = Path(csv_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fields = [
        "row_type",
        "report",
        "timezone",
        "start",
        "end",
        "expected_seconds",
        "covered_seconds",
        "missing_seconds",
        "coverage_percent",
        "download_bytes",
        "upload_bytes",
        "total_bytes",
        "download_mib",
        "upload_mib",
        "total_mib",
        "download_gib",
        "upload_gib",
        "total_gib",
    ]

    def make_row(row_type, start, end, result):
        download = result["download"]
        upload = result["upload"]
        total = result["total"]

        return {
            "row_type": row_type,
            "report": title,
            "timezone": "Asia/Tehran",
            "start": start,
            "end": end,
            "expected_seconds": result["expected"],
            "covered_seconds": result["covered"],
            "missing_seconds": result["missing"],
            "coverage_percent": round(result["coverage"], 4),
            "download_bytes": round(download, 3),
            "upload_bytes": round(upload, 3),
            "total_bytes": round(total, 3),
            "download_mib": round(download / (1024 ** 2), 6),
            "upload_mib": round(upload / (1024 ** 2), 6),
            "total_mib": round(total / (1024 ** 2), 6),
            "download_gib": round(download / (1024 ** 3), 9),
            "upload_gib": round(upload / (1024 ** 3), 9),
            "total_gib": round(total / (1024 ** 3), 9),
        }

    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()

        for start, end, result in rows:
            writer.writerow(make_row(
                "PERIOD",
                start.strftime("%Y-%m-%d %H:%M:%S"),
                end.strftime("%Y-%m-%d %H:%M:%S"),
                result
            ))

        writer.writerow(make_row("TOTAL", "", "", totals))

    print(f"\nCSV exported successfully: {path.resolve()}")


def print_report(ranges, title, csv_path=None):
    print("=" * 112)
    print("INTERNET TRAFFIC REPORT")
    print("Timezone: Asia/Tehran")
    print("Report:", title)
    print("=" * 112)

    totals = {
        "expected": 0,
        "covered": 0,
        "missing": 0,
        "download": 0.0,
        "upload": 0.0,
        "total": 0.0,
    }

    rows = []

    print(
        f"{'START':19} {'END':19} "
        f"{'COVERAGE':>9} {'DOWNLOAD':>24} "
        f"{'UPLOAD':>24} {'TOTAL':>24}"
    )
    print("-" * 112)

    for start, end in ranges:
        result = fetch_bucket(DATABASE, start, end)
        rows.append((start, end, result))

        print(
            f"{start.strftime('%Y-%m-%d %H:%M:%S'):19} "
            f"{end.strftime('%Y-%m-%d %H:%M:%S'):19} "
            f"{result['coverage']:8.2f}% "
            f"{format_bytes(result['download'])} "
            f"{format_bytes(result['upload'])} "
            f"{format_bytes(result['total'])}"
        )

        for key in totals:
            totals[key] += result[key]

    totals["coverage"] = (
        totals["covered"] / totals["expected"] * 100
        if totals["expected"] else 0
    )

    print("-" * 112)
    print("\n========== TOTAL ==========")
    print(f"Download: {format_bytes(totals['download'])}")
    print(f"Upload:   {format_bytes(totals['upload'])}")
    print(f"Total:    {format_bytes(totals['total'])}")

    print("\n========== DATA COVERAGE ==========")
    print(f"Expected: {totals['expected']} seconds")
    print(f"Covered:  {totals['covered']} seconds")
    print(f"Missing:  {totals['missing']} seconds")
    print(f"Coverage: {totals['coverage']:.2f}%")

    if totals["coverage"] < 100:
        print("\nWARNING: Some time periods have missing samples.")
        print("Traffic totals include only intervals with valid samples.")

    if csv_path:
        export_csv(csv_path, rows, totals, title)


def main():
    parser = argparse.ArgumentParser(
        description="Internet traffic reports with CSV export"
    )

    group = parser.add_mutually_exclusive_group()

    group.add_argument(
        "--period",
        choices=["hourly", "daily", "weekly", "monthly"],
        help="Calendar report period"
    )

    group.add_argument(
        "--hours",
        type=float,
        help="Legacy rolling report duration in hours"
    )

    group.add_argument(
        "--start",
        type=parse_local_datetime,
        help="Custom start date/time in Tehran local time"
    )

    parser.add_argument(
        "--end",
        type=parse_local_datetime,
        help="Custom end date/time in Tehran local time"
    )

    parser.add_argument(
        "--count",
        type=int,
        default=24,
        help="Number of periods (default: 24)"
    )

    parser.add_argument(
        "--csv",
        metavar="PATH",
        help="Export report to a CSV file"
    )

    args = parser.parse_args()
    now = datetime.now(LOCAL_TZ)

    if args.count <= 0:
        parser.error("--count must be greater than zero")

    try:
        if args.start is not None:
            if args.end is None:
                parser.error("--end is required with --start")

            ranges = make_custom_range(args.start, args.end)
            title = "Custom date/time range"

        elif args.end is not None:
            parser.error("--end requires --start")

        elif args.hours is not None:
            if args.hours <= 0:
                parser.error("--hours must be greater than zero")

            ranges = [(now - timedelta(hours=args.hours), now)]
            title = f"Last {args.hours:g} hours"

        else:
            period = args.period or "hourly"
            ranges = make_period_ranges(period, args.count, now)
            title = f"{args.count} {period} periods"

        print_report(ranges, title, args.csv)

    except (ValueError, sqlite3.Error, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
