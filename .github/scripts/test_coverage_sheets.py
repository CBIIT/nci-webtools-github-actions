import copy
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import coverage_sheets as publisher


ENV = {
    "COVERAGE_PROGRAM": "DCCPS", "COVERAGE_PROJECT": "JPSurv",
    "GITHUB_REPOSITORY": "CBIIT/nci-webtools-dccps-seer",
    "COVERAGE_DEFAULT_BRANCH": "master",
    "GITHUB_REF_NAME": "master", "GITHUB_SHA": "abc123",
    "GITHUB_RUN_ID": "123456", "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_SERVER_URL": "https://github.com",
}


@patch.dict(os.environ, ENV, clear=True)
class PublisherTests(unittest.TestCase):
    def record(self):
        return publisher.build_record(80, 100, "2026-03-01T02:30:00.000000Z")

    def test_eastern_month_and_line_counts(self):
        record = self.record()
        self.assertEqual(record["month"], "2026-02-01")
        self.assertEqual(record["record_key"], "CBIIT/nci-webtools-dccps-seer|2026-02-01")
        self.assertEqual((record["covered_lines"], record["total_lines"]), (80, 100))
        self.assertEqual(record["measured_at"], "2026-03-01T02:30:00.000000Z")

    def test_normalizes_caller_timestamp_to_utc_for_sheet_sorting(self):
        record = publisher.build_record(80, 100, "2026-02-28T21:30:00-05:00")
        self.assertEqual(record["measured_at"], "2026-03-01T02:30:00.000000Z")
        self.assertEqual(record["month"], "2026-02-01")

    def test_line_count_input_requires_digits(self):
        for value in ("", "-1", "1.5", "1e3"):
            with self.subTest(value=value), patch.dict(os.environ, {"LINE_COUNT": value}):
                with self.assertRaises(ValueError):
                    publisher.line_count("LINE_COUNT")
        with patch.dict(os.environ, {"LINE_COUNT": "0"}):
            self.assertEqual(publisher.line_count("LINE_COUNT"), 0)

    def test_rejects_invalid_counts(self):
        for covered, total in [(1, 0), (0, 0), (-1, 10), (11, 10), (1.5, 10), (True, 10), (1, "10")]:
            with self.subTest(covered=covered, total=total), self.assertRaises(ValueError):
                publisher.build_record(covered, total, "2026-03-01T02:30:00Z")

    def test_zero_coverage_is_valid(self):
        record = publisher.build_record(0, 10, "2026-03-01T02:30:00Z")
        self.assertEqual(record["covered_lines"], 0)

    def test_rejects_naive_timestamp_and_missing_metadata(self):
        with self.assertRaises(ValueError):
            publisher.parse_time("2026-01-01T00:00:00")
        with patch.dict(os.environ, {"COVERAGE_PROJECT": ""}), self.assertRaises(ValueError):
            self.record()

    def test_rejects_tampered_record(self):
        for field, value in [("record_key", "wrong"), ("is_carried_forward", True),
                             ("month", "2026-13-01"), ("repository", "repo-only")]:
            record = self.record()
            record[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                publisher.validate_record(record)

    @patch.object(publisher, "request_json")
    def test_publish_appends_raw_counts_without_rewriting_other_repos(self, request):
        request.side_effect = [{"values": [publisher.HEADERS]}, {"updates": {"updatedRows": 1}}]
        record = self.record()
        original = copy.deepcopy(record)
        publisher.publish(record, "sheet-id", "secret-token")
        self.assertEqual(record, original)
        method, url, token, body = request.call_args.args
        self.assertEqual(method, "POST")
        self.assertIn(":append?valueInputOption=RAW&insertDataOption=INSERT_ROWS", url)
        row = dict(zip(publisher.HEADERS, body["values"][0]))
        self.assertEqual(row["measured_at"], original["measured_at"])
        self.assertEqual(row["covered_lines"], 80)
        self.assertIn("published_at", row)
        self.assertEqual(row["default_branch"], "master")

    @patch.object(publisher, "request_json")
    def test_manual_dev_keeps_default_branch_and_supports_legacy_sheet(self, request):
        with patch.dict(os.environ, {"GITHUB_REF_NAME": "dev"}):
            record = self.record()
        self.assertEqual((record["branch"], record["default_branch"]), ("dev", "master"))
        for headers, last_column in [(publisher.LEGACY_HEADERS, "O"), (publisher.HEADERS, "P")]:
            with self.subTest(last_column=last_column):
                request.side_effect = [{"values": [headers]}, {"updates": {"updatedRows": 1}}]
                publisher.publish(record, "sheet-id", "token")
                _, url, _, body = request.call_args.args
                self.assertIn(f"A%3A{last_column}:append", url)
                values = body["values"][0]
                self.assertEqual(len(values), len(headers))
                self.assertEqual(values[5], "dev")
                if last_column == "P":
                    self.assertEqual(values[-1], "master")

    @patch.object(publisher, "request_json", return_value={"values": [["wrong"]]})
    def test_wrong_header_never_writes(self, request):
        with self.assertRaisesRegex(ValueError, "header mismatch"):
            publisher.publish(self.record(), "sheet-id", "token")
        self.assertEqual(request.call_count, 1)

    @patch.object(publisher, "request_json")
    def test_url_instead_of_sheet_id_is_rejected_before_network(self, request):
        with self.assertRaises(ValueError):
            publisher.publish(self.record(), "https://docs.google.com/sheet", "token")
        request.assert_not_called()

    @patch.object(publisher.time, "sleep")
    @patch.object(publisher, "urlopen")
    def test_retry_transient_errors(self, urlopen, sleep):
        urlopen.side_effect = [
            HTTPError("https://example.com", 429, "quota", {}, None),
            URLError("network"),
            urlopen.return_value,
        ]
        response = urlopen.return_value.__enter__.return_value
        response.read.return_value = json.dumps({"updates": {"updatedRows": 1}})
        result = publisher.request_json("POST", "https://example.com", "token", {"values": [[1]]})
        self.assertEqual(result["updates"]["updatedRows"], 1)
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    @patch.object(publisher, "urlopen")
    def test_permission_error_fails_without_leaking_token(self, urlopen):
        urlopen.side_effect = HTTPError("https://example.com", 403, "secret-token", {}, None)
        with self.assertRaisesRegex(RuntimeError, "HTTP 403") as error:
            publisher.request_json("GET", "https://example.com", "secret-token")
        self.assertNotIn("secret-token", str(error.exception))
        self.assertEqual(urlopen.call_count, 1)


if __name__ == "__main__":
    unittest.main()
