"""Publish executable line counts to a shared coverage measurements Sheet.

No third-party Python dependencies. Authentication is supplied by the workflow.
The monthly Sheet view deduplicates append retries and concurrent CI runs.
"""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


LEGACY_HEADERS = [
    "record_key", "month", "program", "project", "repository", "branch",
    "covered_lines", "total_lines", "measured_at", "commit_sha", "run_id",
    "run_url", "published_at", "is_carried_forward", "run_attempt",
]
HEADERS = [*LEGACY_HEADERS, "default_branch"]


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Missing {name}")
    return value


def utc_timestamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_time(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Measurement time must include a timezone")
    return parsed


def validate_record(record):
    if set(record) != set(HEADERS) - {"published_at"}:
        raise ValueError("Unexpected measurement schema")
    for field in ("covered_lines", "total_lines", "run_attempt"):
        if type(record[field]) is not int:
            raise ValueError(f"{field} must be an integer")
    if not 0 <= record["covered_lines"] <= record["total_lines"] or record["total_lines"] <= 0:
        raise ValueError("Coverage requires 0 <= covered_lines <= total_lines and total_lines > 0")
    if record["run_attempt"] < 1 or not str(record["run_id"]).isdigit():
        raise ValueError("Invalid workflow run identity")
    for field in ("program", "project", "branch", "default_branch", "commit_sha", "run_url"):
        if not isinstance(record[field], str) or not record[field].strip():
            raise ValueError(f"Missing {field}")
    if not re.fullmatch(r"[^/\s]+/[^/\s]+", record["repository"]):
        raise ValueError("Repository must be owner/repo")
    if not re.fullmatch(r"\d{4}-\d{2}-01", record["month"]):
        raise ValueError("Month must be YYYY-MM-01")
    datetime.strptime(record["month"], "%Y-%m-%d")
    if record["record_key"] != f'{record["repository"]}|{record["month"]}':
        raise ValueError("Invalid repository/month key")
    parse_time(record["measured_at"])
    if record["is_carried_forward"] is not False:
        raise ValueError("CI measurements cannot be carried forward")
    return record


def line_count(name):
    value = required(name)
    if not re.fullmatch(r"[0-9]+", value):
        raise ValueError(f"{name} must be a nonnegative integer")
    return int(value)


def build_record(covered_lines, total_lines, measured_at):
    measurement = parse_time(measured_at)
    month = measurement.astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-01")
    repository = required("GITHUB_REPOSITORY")
    run_id = required("GITHUB_RUN_ID")
    record = {
        "record_key": f"{repository}|{month}",
        "month": month,
        "program": required("COVERAGE_PROGRAM"),
        "project": required("COVERAGE_PROJECT"),
        "repository": repository,
        "branch": required("GITHUB_REF_NAME"),
        "default_branch": required("COVERAGE_DEFAULT_BRANCH"),
        "covered_lines": covered_lines,
        "total_lines": total_lines,
        "measured_at": utc_timestamp(measurement),
        "commit_sha": required("GITHUB_SHA"),
        "run_id": run_id,
        "run_url": f'{required("GITHUB_SERVER_URL")}/{repository}/actions/runs/{run_id}',
        "is_carried_forward": False,
        "run_attempt": int(required("GITHUB_RUN_ATTEMPT")),
    }
    return validate_record(record)


def request_json(method, url, token, data=None):
    body = None if data is None else json.dumps(data).encode()
    for attempt in range(4):
        request = Request(url, data=body, method=method, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        })
        try:
            with urlopen(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 3:
                # Do not expose authorization headers or response bodies in CI logs.
                raise RuntimeError(f"Sheets API HTTP {error.code}; check Sheet sharing, API, and schema") from None
        except (URLError, TimeoutError):
            if attempt == 3:
                raise RuntimeError("Sheets API unreachable after four attempts") from None
        time.sleep(2 ** attempt)


def publish(record, sheet_id, token):
    validate_record(record)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", sheet_id):
        raise ValueError("Expected a spreadsheet ID, not a URL")
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/"
    header_url = base + quote("'measurements'!A1:P1", safe="")
    header = request_json("GET", header_url, token)
    if header.get("values") == [HEADERS]:
        columns, end = HEADERS, "P"
    elif header.get("values") == [LEGACY_HEADERS]:
        columns, end = LEGACY_HEADERS, "O"
    else:
        raise ValueError("measurements header mismatch; follow .github/coverage-dashboard.md")
    row = {**record, "published_at": utc_timestamp(datetime.now(timezone.utc))}
    url = base + quote(f"'measurements'!A:{end}", safe="") + ":append?valueInputOption=RAW&insertDataOption=INSERT_ROWS"
    result = request_json("POST", url, token, {"values": [[row[key] for key in columns]]})
    if result.get("updates", {}).get("updatedRows") != 1:
        raise RuntimeError("Sheets API did not confirm a single appended measurement")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("output", type=Path)
    upload = commands.add_parser("publish")
    upload.add_argument("record", type=Path)
    args = parser.parse_args()
    if args.command == "build":
        record = build_record(
            line_count("COVERAGE_COVERED_LINES"),
            line_count("COVERAGE_TOTAL_LINES"),
            required("COVERAGE_MEASURED_AT"),
        )
        args.output.write_text(json.dumps(record, indent=2) + "\n")
        print(f'Prepared dashboard line counts: {record["covered_lines"]}/{record["total_lines"]}')
    else:
        record = json.loads(args.record.read_text())
        publish(record, required("COVERAGE_SHEET_ID"), required("GOOGLE_ACCESS_TOKEN"))
        message = f'Published dashboard measurement for {record["repository"]}, month {record["month"]}'
        print(message)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
                summary.write(f"\n{message}.\n")


if __name__ == "__main__":
    main()
