import argparse
import json
import logging
import time
import urllib.parse
import urllib.request
from pathlib import Path

from database import (
    initialize,
    record_samples,
    record_event,
)

PROJECT = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT / "config.json"


def load_config():
    with CONFIG_PATH.open(encoding="utf-8") as file:
        return json.load(file)


def setup_logging(log_path):
    path = PROJECT / log_path
    path.parent.mkdir(parents=True, exist_ok=True)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s UTC | %(levelname)s | %(message)s",
        handlers=[
            logging.FileHandler(path, encoding="utf-8"),
            logging.StreamHandler()
        ]
    )


def fetch_samples(config):
    base = config["netdata_url"].rstrip("/")
    guid = config["windows_guid"]
    chart = config["chart_id"]

    params = {
        "chart": chart,
        "after": f"-{int(config['lookback_seconds'])}",
        "before": "0",
        "points": str(int(config["lookback_seconds"]) + 1),
        "format": "json",
        "options": "unaligned,jsonwrap"
    }

    url = (
        f"{base}/host/{guid}/api/v1/data?"
        + urllib.parse.urlencode(params)
    )

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "InternetMonitor/1.1"}
    )

    with urllib.request.urlopen(request, timeout=20) as response:
        document = json.load(response)

    payload = document.get("result", {})
    labels = payload.get("labels", [])
    rows = payload.get("data", [])

    if not labels or not all(
        name in labels for name in ("time", "received", "sent")
    ):
        raise ValueError(f"Unexpected chart dimensions: {labels}")

    time_index = labels.index("time")
    received_index = labels.index("received")
    sent_index = labels.index("sent")

    result = []

    for row in rows:
        if len(row) <= max(time_index, received_index, sent_index):
            continue

        if any(
            row[index] is None
            for index in (time_index, received_index, sent_index)
        ):
            continue

        result.append((
            row[time_index],
            row[received_index],
            row[sent_index]
        ))

    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--once",
        action="store_true",
        help="Collect once and exit"
    )
    args = parser.parse_args()

    config = load_config()
    setup_logging(config["log_file"])

    database_path = PROJECT / config["database"]
    initialize(database_path)

    logging.info("Internet Monitor started")
    logging.info("Windows GUID: %s", config["windows_guid"])
    logging.info("Chart: %s", config["chart_id"])

    last_status = None
    last_error_log = 0.0

    while True:
        started = time.monotonic()

        try:
            rows = fetch_samples(config)

            if not rows:
                raise ValueError("No valid samples received")

            inserted, intervals = record_samples(database_path, rows)

            if last_status is False:
                record_event(
                    database_path,
                    "collection_recovered",
                    "Netdata data collection recovered"
                )
                logging.info("Data collection recovered")

            if last_status is None:
                record_event(
                    database_path,
                    "collector_started",
                    "Collector started successfully"
                )

            last_status = True

            logging.info(
                "Received=%d | New samples=%d | New intervals=%d",
                len(rows), inserted, intervals
            )

        except Exception as error:
            current_monotonic = time.monotonic()

            # Log the first failure and then at most once per 60 seconds.
            if (
                last_status is not False
                or current_monotonic - last_error_log >= 60
            ):
                logging.exception("Collection failed")
                last_error_log = current_monotonic

            if last_status is not False:
                record_event(
                    database_path,
                    "collection_failure",
                    f"{type(error).__name__}: {error}"
                )

            last_status = False

        if args.once:
            break

        elapsed = time.monotonic() - started
        delay = max(
            1,
            float(config["poll_interval_seconds"]) - elapsed
        )
        time.sleep(delay)


if __name__ == "__main__":
    main()
