# Internet Monitor

A Windows-to-Ubuntu network usage monitoring system.

## Architecture

1. Windows Agent reads cumulative network counters.
2. Agent appends samples to a local JSONL file.
3. Windows Uploader sends batches to Ubuntu using HMAC-SHA256.
4. Ubuntu Receiver validates requests and stores samples in SQLite.
5. Interval Builder converts samples into usage intervals.
6. Report Generator creates daily, weekly and monthly reports.
7. Dashboard provides a local web interface.

## Main Components

| File | Purpose |
|---|---|
| windows/agent.ps1 | Windows network data collection |
| windows/uploader.ps1 | Secure sample upload |
| windows_receiver.py | Sample receiver and validation |
| windows_interval_builder.py | Interval generation |
| windows_report.py | Usage report generation |
| generate_windows_reports.py | Scheduled reports |
| dashboard.py | Dashboard API |
| dashboard.html | Dashboard interface |
| collector.py | Legacy Netdata collector |
| database.py | Database operations |
| report.py | Legacy reports |
| health_report.py | System health report |
| calendar_utils.py | Calendar utilities |

## Requirements

- Windows 11
- Ubuntu 22.04 or newer
- Python 3.10 or newer
- PowerShell 5.1 or newer
- SQLite
- Netdata for legacy collection
- Private network connectivity

Python code uses the standard library and has no third-party package dependencies.

## Configuration

Copy the example configuration:

    cp config.example.json config.json

Replace the Windows adapter GUID and Netdata chart ID with your environment values.

The real config.json file is local and must not be committed.

## Security

- Never commit HMAC keys or credentials.
- Keep receiver keys outside the Git repository.
- The receiver should listen only on the required private interface.
- Do not expose the receiver port to the public internet.
- Keep the dashboard bound to 127.0.0.1.
- HMAC provides authenticity and integrity, not encryption.
- Use TLS or a secure tunnel if transport confidentiality is required.

## Measurement Limitations

- Measurements represent traffic counted by the selected Windows network adapter.
- Local network traffic may also be included.
- Traffic before the first Windows sample is not captured.
- Results may differ from ISP or modem usage statistics.

## Excluded Local Data

Git ignore rules exclude databases, logs, reports, backups, JSONL samples, credentials, private keys and local configuration.
