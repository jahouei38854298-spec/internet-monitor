import hashlib
import hmac
import ipaddress
import json
import re
import sqlite3
import time
import uuid

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))

DATABASE = ROOT / CONFIG["database"]
KEY_FILE = Path.home() / ".config/internet-monitor/windows_receiver.key"

BIND_HOST = "192.168.80.128"
PORT = 8766
ALLOWED_SOURCE = "192.168.80.1"

MAX_BODY = 1024 * 1024
MAX_SAMPLES = 500
MAX_CLOCK_SKEW = 300

EXPECTED_GUID = "BDA4340B-AA4D-490B-87C0-1912DE2A0E6E"
EXPECTED_MAC = "60-CF-84-AC-25-FB"

HEX_SIGNATURE = re.compile(r"^[0-9a-f]{64}$")


def load_key():
    raw = KEY_FILE.read_text(encoding="ascii").strip()
    key = bytes.fromhex(raw)

    if len(key) != 32:
        raise RuntimeError("Receiver key must contain exactly 32 random bytes.")

    return key


KEY = load_key()


def connect():
    db = sqlite3.connect(DATABASE, timeout=30)
    db.execute("PRAGMA busy_timeout=30000")
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize():
    with connect() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS windows_samples (
                sample_id TEXT PRIMARY KEY,
                timestamp_utc TEXT NOT NULL,
                boot_time_utc TEXT NOT NULL,
                adapter_guid TEXT NOT NULL,
                mac_address TEXT NOT NULL,
                received_bytes INTEGER NOT NULL,
                sent_bytes INTEGER NOT NULL,
                delta_received_bytes INTEGER,
                delta_sent_bytes INTEGER,
                sample_status TEXT NOT NULL,
                received_at INTEGER NOT NULL,
                source_ip TEXT NOT NULL,
                CHECK (received_bytes >= 0),
                CHECK (sent_bytes >= 0),
                CHECK (
                    sample_status IN (
                        'baseline', 'ok', 'counter_reset'
                    )
                )
            );

            CREATE INDEX IF NOT EXISTS idx_windows_samples_time
            ON windows_samples(timestamp_utc);

            CREATE INDEX IF NOT EXISTS idx_windows_samples_boot
            ON windows_samples(boot_time_utc);

            CREATE TABLE IF NOT EXISTS windows_receiver_nonces (
                nonce TEXT PRIMARY KEY,
                created_at INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_windows_nonce_time
            ON windows_receiver_nonces(created_at);
        """)


def parse_timestamp(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("Invalid timestamp.")

    # Python supports at most 6 fractional-second digits.
    value = re.sub(
        r"(\.\d{6})\d+(?=(?:[+-]\d{2}:\d{2}|Z)$)",
        r"\1",
        value,
    )

    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if parsed.tzinfo is None:
        raise ValueError("Timestamp must include a timezone.")

    return parsed.astimezone(timezone.utc)


def integer(value, field):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer.")

    if value < 0 or value > 9223372036854775807:
        raise ValueError(f"{field} is out of range.")

    return value


def validate_samples(payload):
    if not isinstance(payload, dict):
        raise ValueError("JSON root must be an object.")

    samples = payload.get("samples")

    if not isinstance(samples, list) or not samples:
        raise ValueError("samples must be a non-empty array.")

    if len(samples) > MAX_SAMPLES:
        raise ValueError("Too many samples in one request.")

    clean = []
    seen = set()

    for item in samples:
        if not isinstance(item, dict):
            raise ValueError("Every sample must be an object.")

        sample_id = str(uuid.UUID(item["sample_id"]))

        if sample_id in seen:
            raise ValueError("Duplicate sample_id inside request.")

        seen.add(sample_id)

        timestamp = parse_timestamp(item["timestamp_utc"])
        boot_time = parse_timestamp(item["boot_time_utc"])

        if boot_time > timestamp:
            raise ValueError("Boot time cannot be later than sample time.")

        guid = str(item["adapter_guid"]).strip("{}").upper()
        mac = str(item["mac_address"]).upper()

        if guid != EXPECTED_GUID or mac != EXPECTED_MAC:
            raise ValueError("Unexpected network adapter identity.")

        received = integer(item["received_bytes"], "received_bytes")
        sent = integer(item["sent_bytes"], "sent_bytes")

        status = item.get("sample_status")

        if status not in ("baseline", "ok", "counter_reset"):
            raise ValueError("Invalid sample_status.")

        delta_received = item.get("delta_received_bytes")
        delta_sent = item.get("delta_sent_bytes")

        if status == "ok":
            delta_received = integer(
                delta_received, "delta_received_bytes"
            )
            delta_sent = integer(
                delta_sent, "delta_sent_bytes"
            )
        else:
            if delta_received is not None or delta_sent is not None:
                raise ValueError(
                    "Baseline/reset samples must not contain deltas."
                )

        clean.append((
            sample_id,
            timestamp.isoformat(),
            boot_time.isoformat(),
            guid,
            mac,
            received,
            sent,
            delta_received,
            delta_sent,
            status,
        ))

    return clean


class Handler(BaseHTTPRequestHandler):

    server_version = "InternetMonitorReceiver/1.0"

    def send_json(self, status, payload):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/health":
            self.send_json(404, {"error": "not_found"})
            return

        if self.client_address[0] not in ("127.0.0.1", "::1", BIND_HOST):
            self.send_json(403, {"error": "local_access_only"})
            return

        self.send_json(200, {
            "status": "ok",
            "receiver": "windows",
            "port": PORT,
        })

    def do_POST(self):
        if self.path != "/v1/samples":
            self.send_json(404, {"error": "not_found"})
            return

        if self.client_address[0] != ALLOWED_SOURCE:
            self.send_json(403, {"error": "source_not_allowed"})
            return

        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            self.send_json(400, {"error": "invalid_content_length"})
            return

        if length <= 0 or length > MAX_BODY:
            self.send_json(413, {"error": "invalid_body_size"})
            return

        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            self.send_json(415, {"error": "application_json_required"})
            return

        body = self.rfile.read(length)

        timestamp = self.headers.get("X-IM-Timestamp", "")
        nonce = self.headers.get("X-IM-Nonce", "")
        signature = self.headers.get("X-IM-Signature", "")

        if (
            not timestamp.isdigit()
            or len(timestamp) > 12
            or not re.fullmatch(r"[0-9a-f]{32}", nonce)
            or not HEX_SIGNATURE.fullmatch(signature)
        ):
            self.send_json(401, {"error": "invalid_auth_headers"})
            return

        now = int(time.time())

        if abs(now - int(timestamp)) > MAX_CLOCK_SKEW:
            self.send_json(401, {"error": "request_expired"})
            return

        signed = timestamp.encode() + b"\n" + nonce.encode() + b"\n" + body
        expected = hmac.new(KEY, signed, hashlib.sha256).hexdigest()

        if not hmac.compare_digest(expected, signature):
            self.send_json(401, {"error": "authentication_failed"})
            return

        try:
            payload = json.loads(body.decode("utf-8"))
            samples = validate_samples(payload)
        except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
            self.send_json(400, {"error": str(exc)})
            return

        inserted = 0
        duplicates = 0

        try:
            with connect() as db:
                db.execute("BEGIN IMMEDIATE")

                db.execute("""
                    DELETE FROM windows_receiver_nonces
                    WHERE created_at < ?
                """, (now - 600,))

                db.execute("""
                    INSERT INTO windows_receiver_nonces
                    (nonce, created_at)
                    VALUES (?, ?)
                """, (nonce, now))

                for sample in samples:
                    cursor = db.execute("""
                        INSERT OR IGNORE INTO windows_samples (
                            sample_id,
                            timestamp_utc,
                            boot_time_utc,
                            adapter_guid,
                            mac_address,
                            received_bytes,
                            sent_bytes,
                            delta_received_bytes,
                            delta_sent_bytes,
                            sample_status,
                            received_at,
                            source_ip
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, sample + (now, self.client_address[0]))

                    if cursor.rowcount == 1:
                        inserted += 1
                    else:
                        duplicates += 1

        except sqlite3.IntegrityError:
            self.send_json(409, {"error": "replayed_request_or_constraint"})
            return
        except Exception:
            self.log_error("Database transaction failed")
            self.send_json(500, {"error": "database_error"})
            return

        self.send_json(200, {
            "status": "accepted",
            "received": len(samples),
            "inserted": inserted,
            "duplicates": duplicates,
            "acknowledged_sample_ids": [
                sample[0] for sample in samples
            ],
        })

    def log_message(self, fmt, *args):
        print(
            "%s - %s" % (
                self.client_address[0],
                fmt % args
            ),
            flush=True,
        )


def main():
    initialize()

    server = ThreadingHTTPServer((BIND_HOST, PORT), Handler)
    server.daemon_threads = True

    print(
        f"Windows receiver listening on {BIND_HOST}:{PORT}",
        flush=True,
    )

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Receiver stopping.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
