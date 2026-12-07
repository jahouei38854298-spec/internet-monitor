#!/usr/bin/env python3

import argparse
import subprocess
from datetime import datetime, timedelta, time
from pathlib import Path
from zoneinfo import ZoneInfo

from calendar_utils import (
    jalali_month_start,
    previous_jalali_month_start,
    jalali_month_string,
)

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "windows_report.py"
REPORTS = ROOT / "reports"
TZ = ZoneInfo("Asia/Tehran")


def previous_period(period):
    now = datetime.now(TZ)

    if period == "daily":
        end = now.replace(hour=0, minute=0, second=0, microsecond=0)
        start = end - timedelta(days=1)
        filename = f"windows_daily_{start:%Y-%m-%d}.csv"

    elif period == "weekly":
        end = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Python weekday: Monday=0 ... Saturday=5 ... Sunday=6
        days_since_saturday = (end.weekday() - 5) % 7
        end -= timedelta(days=days_since_saturday)

        start = end - timedelta(days=7)

        filename = (
            f"windows_weekly_{start:%Y-%m-%d}_to_{end:%Y-%m-%d}.csv"
        )

    elif period == "monthly":
        current_month_start = jalali_month_start(now.date())
        previous_month_start = previous_jalali_month_start(now.date())

        end = datetime.combine(
            current_month_start, time.min, tzinfo=TZ
        )
        start = datetime.combine(
            previous_month_start, time.min, tzinfo=TZ
        )

        filename = (
            f"windows_monthly_{jalali_month_string(previous_month_start)}.csv"
        )

    else:
        raise ValueError(f"Unknown period: {period}")

    return start, end, filename


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "period",
        choices=["daily", "weekly", "monthly"]
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    start, end, filename = previous_period(args.period)
    output = REPORTS / filename

    print("Period:", args.period)
    print("Start:", start.isoformat())
    print("End:", end.isoformat())
    print("Output:", output)

    if args.period == "monthly" and output.exists():
        print("Monthly report already exists; skipping duplicate generation.")
        return

    if args.dry_run:
        print("DRY RUN: No report created.")
        return

    REPORTS.mkdir(parents=True, exist_ok=True)

    subprocess.run([
        "/usr/bin/python3",
        str(SCRIPT),
        "--start", start.isoformat(),
        "--end", end.isoformat(),
        "--csv", str(output),
    ], cwd=ROOT, check=True)

    print("Windows scheduled report completed.")


if __name__ == "__main__":
    main()
