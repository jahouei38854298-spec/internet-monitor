import argparse
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT = Path(__file__).resolve().parent
REPORT_SCRIPT = PROJECT / "report.py"
REPORT_DIR = PROJECT / "reports"
TIMEZONE = ZoneInfo("Asia/Tehran")


def previous_period(period):
    now = datetime.now(TIMEZONE)

    if period == "daily":
        end = now.replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start = end - timedelta(days=1)
        filename = f"daily_{start:%Y-%m-%d}.csv"

    elif period == "weekly":
        end = now.replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        end -= timedelta(days=end.weekday())
        start = end - timedelta(days=7)
        filename = (
            f"weekly_{start:%Y-%m-%d}_to_{end:%Y-%m-%d}.csv"
        )

    elif period == "monthly":
        end = now.replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )

        if end.month == 1:
            start = end.replace(year=end.year - 1, month=12)
        else:
            start = end.replace(month=end.month - 1)

        filename = f"monthly_{start:%Y-%m}.csv"

    else:
        raise ValueError(f"Unknown period: {period}")

    return start, end, filename


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "period",
        choices=["daily", "weekly", "monthly"]
    )
    parser.add_argument(
        "--dry-run",
        action="store_true"
    )
    args = parser.parse_args()

    start, end, filename = previous_period(args.period)
    output = REPORT_DIR / filename

    print("=" * 60)
    print("AUTOMATIC INTERNET TRAFFIC REPORT")
    print("Period:", args.period)
    print("Start:", start.isoformat())
    print("End:", end.isoformat())
    print("Output:", output)
    print("=" * 60)

    if args.dry_run:
        print("DRY RUN: No file was created.")
        return

    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    command = [
        "/usr/bin/python3",
        str(REPORT_SCRIPT),
        "--start", start.isoformat(),
        "--end", end.isoformat(),
        "--csv", str(output),
    ]

    subprocess.run(
        command,
        cwd=PROJECT,
        check=True,
    )

    print("Scheduled report completed successfully.")


if __name__ == "__main__":
    main()
