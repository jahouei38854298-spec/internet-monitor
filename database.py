import math
import sqlite3
import time
from pathlib import Path


def connect(database_path):
    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=30000")
    return db


def initialize(database_path):
    with connect(database_path) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS samples (
                timestamp INTEGER PRIMARY KEY,
                received_kbit REAL NOT NULL,
                sent_kbit REAL NOT NULL,
                fetched_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS intervals (
                start_ts INTEGER NOT NULL,
                end_ts INTEGER NOT NULL,
                download_bytes REAL NOT NULL,
                upload_bytes REAL NOT NULL,
                total_bytes REAL NOT NULL,
                PRIMARY KEY (start_ts, end_ts),
                CHECK (end_ts > start_ts)
            );

            CREATE TABLE IF NOT EXISTS collector_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_ts INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                details TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_intervals_start
            ON intervals(start_ts);

            CREATE INDEX IF NOT EXISTS idx_events_time
            ON collector_events(event_ts);

            DROP INDEX IF EXISTS idx_events_unique;

            CREATE UNIQUE INDEX IF NOT EXISTS idx_sample_gap_unique
            ON collector_events(event_type, details)
            WHERE event_type = 'sample_gap';
        """)


def record_event(database_path, event_type, details=None):
    with connect(database_path) as db:
        db.execute("""
            INSERT OR IGNORE INTO collector_events
            (event_ts, event_type, details)
            VALUES (?, ?, ?)
        """, (int(time.time()), event_type, details))


def record_samples(database_path, rows):
    now = int(time.time())
    inserted = 0
    intervals_inserted = 0

    clean_rows = {}

    for row in rows:
        if len(row) < 3:
            continue

        try:
            timestamp = int(row[0])
            received = float(row[1])
            sent = abs(float(row[2]))
        except (TypeError, ValueError, OverflowError):
            continue

        if not math.isfinite(received) or not math.isfinite(sent):
            continue

        if received < 0 or sent < 0:
            continue

        clean_rows[timestamp] = (received, sent)

    with connect(database_path) as db:
        for timestamp, (received, sent) in sorted(clean_rows.items()):
            cursor = db.execute("""
                INSERT OR IGNORE INTO samples
                (timestamp, received_kbit, sent_kbit, fetched_at)
                VALUES (?, ?, ?, ?)
            """, (timestamp, received, sent, now))

            inserted += cursor.rowcount

        candidate_starts = set()

        for timestamp in clean_rows:
            candidate_starts.add(timestamp)
            candidate_starts.add(timestamp - 1)

        for start_ts in sorted(candidate_starts):
            pair = db.execute("""
                SELECT
                    a.timestamp,
                    a.received_kbit,
                    a.sent_kbit,
                    b.timestamp,
                    b.received_kbit,
                    b.sent_kbit
                FROM samples AS a
                JOIN samples AS b
                    ON b.timestamp = a.timestamp + 1
                WHERE a.timestamp = ?
            """, (start_ts,)).fetchone()

            if pair is None:
                continue

            start_ts, recv_a, sent_a, end_ts, recv_b, sent_b = pair

            download_bytes = ((recv_a + recv_b) / 2) * 1000 / 8
            upload_bytes = ((sent_a + sent_b) / 2) * 1000 / 8

            cursor = db.execute("""
                INSERT OR IGNORE INTO intervals
                (start_ts, end_ts, download_bytes,
                 upload_bytes, total_bytes)
                VALUES (?, ?, ?, ?, ?)
            """, (
                start_ts,
                end_ts,
                download_bytes,
                upload_bytes,
                download_bytes + upload_bytes
            ))

            intervals_inserted += cursor.rowcount

        # ثبت شکاف‌های زمانی نزدیک نمونه‌های تازه دریافت‌شده
        for timestamp in clean_rows:
            previous = db.execute("""
                SELECT timestamp FROM samples
                WHERE timestamp < ?
                ORDER BY timestamp DESC LIMIT 1
            """, (timestamp,)).fetchone()

            following = db.execute("""
                SELECT timestamp FROM samples
                WHERE timestamp > ?
                ORDER BY timestamp ASC LIMIT 1
            """, (timestamp,)).fetchone()

            if previous and timestamp - previous[0] > 1:
                start = previous[0]
                end = timestamp
                db.execute("""
                    INSERT OR IGNORE INTO collector_events
                    (event_ts, event_type, details)
                    VALUES (?, 'sample_gap', ?)
                """, (
                    now,
                    f"start={start};end={end};missing_seconds={end-start-1}"
                ))

            if following and following[0] - timestamp > 1:
                start = timestamp
                end = following[0]
                db.execute("""
                    INSERT OR IGNORE INTO collector_events
                    (event_ts, event_type, details)
                    VALUES (?, 'sample_gap', ?)
                """, (
                    now,
                    f"start={start};end={end};missing_seconds={end-start-1}"
                ))

    return inserted, intervals_inserted


def get_coverage(database_path, start_ts, end_ts):
    if end_ts <= start_ts:
        raise ValueError("end_ts must be greater than start_ts")

    with connect(database_path) as db:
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

    covered_seconds = row[0]
    expected_seconds = end_ts - start_ts

    return {
        "expected_seconds": expected_seconds,
        "covered_seconds": covered_seconds,
        "missing_seconds": expected_seconds - covered_seconds,
        "coverage_percent": (
            covered_seconds / expected_seconds * 100
        ),
        "download_bytes": row[1],
        "upload_bytes": row[2],
        "total_bytes": row[3],
    }
