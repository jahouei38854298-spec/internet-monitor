#!/usr/bin/env python3

import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "internet_usage.db"

LONG_GAP_SECONDS = 3.0


def connect():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    return con


def epoch(value):
    return datetime.fromisoformat(value).timestamp()


def main():
    con = connect()

    try:
        con.execute("BEGIN IMMEDIATE")

        con.executescript("""
            CREATE TABLE IF NOT EXISTS windows_intervals (
                end_sample_id TEXT PRIMARY KEY,
                boot_time_utc TEXT NOT NULL,
                start_ts REAL NOT NULL,
                end_ts REAL NOT NULL,
                duration_seconds REAL NOT NULL,
                download_bytes INTEGER NOT NULL,
                upload_bytes INTEGER NOT NULL,
                total_bytes INTEGER NOT NULL,
                quality TEXT NOT NULL
                    CHECK (quality IN ('normal', 'long_gap')),
                CHECK (end_ts > start_ts),
                CHECK (download_bytes >= 0),
                CHECK (upload_bytes >= 0)
            );

            CREATE INDEX IF NOT EXISTS idx_windows_intervals_time
            ON windows_intervals(start_ts, end_ts);

            CREATE INDEX IF NOT EXISTS idx_windows_intervals_boot
            ON windows_intervals(boot_time_utc);

            CREATE TABLE IF NOT EXISTS windows_interval_state (
                boot_time_utc TEXT PRIMARY KEY,
                last_sample_id TEXT NOT NULL,
                last_timestamp_utc TEXT NOT NULL
            );
        """)

        boots = con.execute("""
            SELECT DISTINCT boot_time_utc
            FROM windows_samples
            ORDER BY boot_time_utc
        """).fetchall()

        inserted = 0
        processed = 0
        long_gaps = 0

        for boot in boots:
            boot_time = boot["boot_time_utc"]

            state = con.execute("""
                SELECT last_sample_id
                FROM windows_interval_state
                WHERE boot_time_utc = ?
            """, (boot_time,)).fetchone()

            previous = None

            if state:
                previous = con.execute("""
                    SELECT *
                    FROM windows_samples
                    WHERE sample_id = ?
                """, (state["last_sample_id"],)).fetchone()

                if previous is None:
                    raise RuntimeError(
                        "Interval state references a missing sample."
                    )

                rows = con.execute("""
                    SELECT *
                    FROM windows_samples
                    WHERE boot_time_utc = ?
                      AND timestamp_utc > ?
                    ORDER BY timestamp_utc, sample_id
                """, (boot_time, previous["timestamp_utc"])).fetchall()

            else:
                rows = con.execute("""
                    SELECT *
                    FROM windows_samples
                    WHERE boot_time_utc = ?
                    ORDER BY timestamp_utc, sample_id
                """, (boot_time,)).fetchall()

            for current in rows:
                processed += 1

                if previous is not None and current["sample_status"] == "ok":
                    start_ts = epoch(previous["timestamp_utc"])
                    end_ts = epoch(current["timestamp_utc"])
                    duration = end_ts - start_ts

                    if duration <= 0:
                        raise RuntimeError(
                            "Non-increasing sample timestamps detected."
                        )

                    download = current["delta_received_bytes"]
                    upload = current["delta_sent_bytes"]

                    if download is None or upload is None:
                        raise RuntimeError(
                            "An OK sample has missing traffic deltas."
                        )

                    quality = (
                        "long_gap"
                        if duration > LONG_GAP_SECONDS
                        else "normal"
                    )

                    cursor = con.execute("""
                        INSERT OR IGNORE INTO windows_intervals (
                            end_sample_id,
                            boot_time_utc,
                            start_ts,
                            end_ts,
                            duration_seconds,
                            download_bytes,
                            upload_bytes,
                            total_bytes,
                            quality
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        current["sample_id"],
                        boot_time,
                        start_ts,
                        end_ts,
                        duration,
                        download,
                        upload,
                        download + upload,
                        quality,
                    ))

                    if cursor.rowcount:
                        inserted += 1

                    if quality == "long_gap":
                        long_gaps += 1

                previous = current

            if previous is not None:
                con.execute("""
                    INSERT INTO windows_interval_state (
                        boot_time_utc,
                        last_sample_id,
                        last_timestamp_utc
                    )
                    VALUES (?, ?, ?)
                    ON CONFLICT(boot_time_utc)
                    DO UPDATE SET
                        last_sample_id = excluded.last_sample_id,
                        last_timestamp_utc = excluded.last_timestamp_utc
                """, (
                    boot_time,
                    previous["sample_id"],
                    previous["timestamp_utc"],
                ))

        con.commit()

        print("Processed new samples:", processed)
        print("Inserted intervals:", inserted)
        print("Long gaps encountered:", long_gaps)

        total = con.execute("""
            SELECT COUNT(*),
                   COALESCE(SUM(download_bytes), 0),
                   COALESCE(SUM(upload_bytes), 0),
                   SUM(CASE WHEN quality = 'long_gap' THEN 1 ELSE 0 END)
            FROM windows_intervals
        """).fetchone()

        print("\n========== TOTAL WINDOWS INTERVALS ==========")
        print("Intervals:", total[0])
        print("Download bytes:", total[1])
        print("Upload bytes:", total[2])
        print("Long-gap intervals:", total[3])

    except Exception:
        con.rollback()
        raise

    finally:
        con.close()


if __name__ == "__main__":
    main()
