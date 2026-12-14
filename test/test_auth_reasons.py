import contextlib
import datetime as dt
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

ENGINE = Path(__file__).parents[1] / "engine"
import sys
sys.path.insert(0, str(ENGINE))
import auth_check
import auth_reasons as ar
import cookie_store
import secret_store
import seller_central_raw as raw

ACCOUNT = "synthetic-account"
SECRET_MARKERS = ("FAKE_SECRET_VALUE", "private@example.test", "FAKE_COOKIE_STRING")

# Pre-1681 compatibility baselines are from seller_central_raw.py@ee0bca5:
# account/config failures and CookieError.code: lines 441 and 453; login: line 445;
# page status mapping: lines 538, 552, 554, 557, 560, 563, and 569.
LEGACY_EXITS = {
    "account_not_configured": 3,
    "account_config_unreadable": 3,
    "credential_ref_missing": 1,
    "saved_credential_absent": 1,
    "credential_store_locked": 69,
    "credential_source_unsupported": 3,
    "login_selector_unsupported": 3,
    "no_browser_session": 3,
    "multiple_sessions": 64,
    "wrong_account": 3,
    "session_expired": 2,
    "challenge_required": 5,
    "unknown_auth": 1,
}


class AuthReasons(unittest.TestCase):
    def invoke_raw(self, argv, account=None, **patches):
        account = account or {"name": ACCOUNT, "loginId": "synthetic-login", "credentialSource": "keychain"}
        stdout, stderr = io.StringIO(), io.StringIO()
        defaults = {"load_pages": Mock(return_value=[]), "load_account": Mock(return_value=account)}
        defaults.update(patches)
        with contextlib.ExitStack() as stack:
            for name, value in defaults.items():
                if "." in name:
                    owner, attr = name.split(".", 1)
                    stack.enter_context(patch.object(getattr(raw, owner), attr, value))
                else:
                    stack.enter_context(patch.object(raw, name, value))
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            rc = raw.main(["--account", ACCOUNT, *argv])
        return rc, stdout.getvalue(), stderr.getvalue()

    def assert_contract(self, reason, rc, stdout, stderr):
        self.assertEqual(rc, LEGACY_EXITS[reason])
        value = json.loads(stderr.splitlines()[-1])
        self.assertEqual(value["auth_reason"], reason)
        self.assertEqual(value["account"], ACCOUNT)
        self.assertTrue(value["next"])
        for marker in SECRET_MARKERS:
            self.assertNotIn(marker, stdout + stderr)

    def test_all_twelve_failure_entry_points_keep_legacy_exits_and_contract(self):
        cases = []
        cases.append(("account_not_configured", self.invoke_raw([], load_account=Mock(side_effect=SystemExit("missing")))))

        cases.append(("account_config_unreadable", self.invoke_raw([], load_account=Mock(side_effect=ValueError("bad json")))))

        for reason, acc, get_secret in (
            ("credential_ref_missing", {"credentialSource": "keychain"}, Mock()),
            ("saved_credential_absent", {"credentialSource": "keychain", "keychainService": "svc", "keychainAccount": "ref"}, Mock(return_value=None)),
            ("credential_store_locked", {"credentialSource": "keychain", "keychainService": "svc", "keychainAccount": "ref"}, Mock(side_effect=secret_store.KeychainTimeout("locked"))),
            ("credential_source_unsupported", {"credentialSource": "typo"}, Mock()),
        ):
            cases.append((reason, self.invoke_raw(["--login"], account=acc,
                                                   **{"secret_store.get_secret": get_secret})))

        selector = {"loginId": "synthetic-login", "credentialSource": "saved_login_selector"}
        cases.append(("login_selector_unsupported", self.invoke_raw(["--login"], account=selector,
                                                                       login=Mock(side_effect=AssertionError("network/keychain called")))))
        for reason, code in (("no_browser_session", 3), ("multiple_sessions", 64), ("wrong_account", 3)):
            error = cookie_store.auth_error("synthetic failure", code, reason)
            cases.append((reason, self.invoke_raw(["--browser-login", "chrome"],
                                                   **{"cookie_store.capture": Mock(side_effect=error)})))

        cases.append(("session_expired", self.status_failure("session_expired_or_captcha")))
        cases.append(("challenge_required", self.status_failure("bot_blocked")))
        cases.append(("unknown_auth", self.invoke_raw(["--login"], login=Mock(return_value="synthetic_failure"))))

        self.assertEqual({reason for reason, _ in cases}, set(LEGACY_EXITS))
        for reason, result in cases:
            with self.subTest(reason=reason):
                self.assert_contract(reason, *result)
                if reason == "session_expired":
                    self.assertIn("可能是验证码", json.loads(result[2].splitlines()[-1])["next"])

    def test_saved_cookie_unavailable_emits_no_browser_session(self):
        self.assert_contract("no_browser_session", *self.status_failure("saved_cookie_unavailable"))

    def test_non_object_account_is_config_unreadable(self):
        for account in ([], "bad", 7, None):
            with self.subTest(account=account):
                self.assert_contract("account_config_unreadable", *self.invoke_raw(
                    [], load_account=Mock(return_value=account)))

    def test_saved_cookie_unavailable_marks_remaining_pages_not_attempted(self):
        pages = [{"key": key, "url": "https://invalid.test"} for key in ("first", "second", "third")]
        summary = {"key": "first", "status": "saved_cookie_unavailable", "records": 0,
                   "replays": 0, "tables": 0, "metrics": {}}
        with tempfile.TemporaryDirectory() as td:
            rc, stdout, _ = self.invoke_raw(["--out", td], load_pages=Mock(return_value=pages),
                run_capture=Mock(return_value={"status": "saved_cookie_unavailable", "records": []}),
                write_page=Mock(return_value=(summary, [])), scan=Mock(return_value=[]))
            manifest = json.loads((Path(td) / "manifest.json").read_text())
        self.assertEqual(rc, 3)
        self.assertEqual([p["status"] for p in manifest["pages"]],
                         ["saved_cookie_unavailable", "not_attempted", "not_attempted"])
        self.assertIn("未尝试", stdout)

    def test_all_interruptions_mark_remaining_pages_not_attempted(self):
        pages = [{"key": key, "url": "https://invalid.test"} for key in ("first", "second", "third")]
        cases = (("session_expired", 2), ("session_expired_or_captcha", 2),
                 ("login_expired", 3), ("saved_cookie_unavailable", 3),
                 ("bot_blocked", 5), ("wrong_account", 3))
        self.assertEqual({status for status, _ in cases}, set(raw.AUTH_INTERRUPTION_EXITS))
        for status, expected_rc in cases:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as td:
                summary = {"key": "first", "status": status, "records": 1,
                           "replays": 0, "tables": 0, "metrics": {}}
                rc, stdout, _ = self.invoke_raw(["--out", td], load_pages=Mock(return_value=pages),
                    run_capture=Mock(return_value={"status": status, "records": [{}]}),
                    write_page=Mock(return_value=(summary, [])), scan=Mock(return_value=[]))
                manifest = json.loads((Path(td) / "manifest.json").read_text())
                self.assertEqual(rc, expected_rc)
                self.assertEqual([p["status"] for p in manifest["pages"]],
                                 [status, "not_attempted", "not_attempted"])
                self.assertEqual(stdout.count("未尝试"), 2)

    def test_resume_retries_manifest_pages_marked_not_attempted(self):
        pages = [{"key": key, "url": "https://invalid.test"} for key in ("first", "second")]
        summaries = [({"key": key, "status": "ok", "records": 1,
                      "replays": 0, "tables": 0, "metrics": {}}, []) for key in ("first", "second")]
        capture = Mock(side_effect=[{"status": "ok", "records": [{}]},
                                    {"status": "ok", "records": [{}]}])
        with tempfile.TemporaryDirectory() as td:
            raw_dir = Path(td, "raw")
            raw_dir.mkdir()
            first_record = {"seq": 0, "text": "existing raw"}
            Path(raw_dir, "first.jsonl").write_text(json.dumps(first_record) + "\n")
            Path(td, "manifest.json").write_text(json.dumps({
                "start": "2026-11-08", "end": "2026-12-07", "pages": [
                    {"key": "first", "status": "ok"},
                    {"key": "second", "status": "not_attempted"}]}))
            rc, _, _ = self.invoke_raw(["--out", td, "--resume", "--start", "2026-11-08",
                                        "--end", "2026-12-07"], load_pages=Mock(return_value=pages),
                run_capture=capture, write_page=Mock(side_effect=summaries), scan=Mock(return_value=[]))
            manifest = json.loads(Path(td, "manifest.json").read_text())
        self.assertEqual(rc, 0)
        self.assertEqual([call.args[0]["key"] for call in capture.call_args_list], ["first", "second"])
        self.assertEqual(capture.call_args_list[0].args[3], [first_record])
        self.assertEqual(capture.call_args_list[1].args[3], [])
        self.assertEqual(next(page for page in manifest["pages"] if page["key"] == "second")["status"], "ok")

    def test_resume_recollects_ok_page_when_raw_is_missing(self):
        page = {"key": "missing", "url": "https://invalid.test"}
        capture = Mock(return_value={"key": "missing", "status": "ok", "records": []})
        with tempfile.TemporaryDirectory() as td:
            Path(td, "manifest.json").write_text(json.dumps({
                "start": "2026-11-08", "end": "2026-12-07",
                "pages": [{"key": "missing", "status": "ok"}]}))
            rc, _, _ = self.invoke_raw(["--out", td, "--resume", "--start", "2026-11-08",
                                        "--end", "2026-12-07"], load_pages=Mock(return_value=[page]),
                                       run_capture=capture, scan=Mock(return_value=[]))
            manifest = json.loads(Path(td, "manifest.json").read_text())
            raw_files = {p.stem for p in Path(td, "raw").glob("*.jsonl")}
            self.assertTrue(Path(td, "raw", "missing.jsonl").is_file())
        self.assertEqual(rc, 0)
        capture.assert_called_once_with(page, unittest.mock.ANY, unittest.mock.ANY, [])
        self.assertEqual({p["key"] for p in manifest["pages"] if p["status"] == "ok"}, raw_files)

    def test_non_resume_partial_rerun_replaces_first_and_retains_second(self):
        pages = [{"key": key, "url": "https://invalid.test"} for key in ("first", "second")]
        old_first = {"key": "first", "status": "ok", "records": 4, "replays": 0,
                     "tables": 0, "metrics": {}}
        old_second = {"key": "second", "status": "incomplete", "records": 2, "replays": 1,
                      "tables": 1, "metrics": {"httpRequests": 2}, "note": "keep exactly"}
        new_first = {"key": "first", "status": "ok", "records": 1, "replays": 0,
                     "tables": 0, "metrics": {}}
        with tempfile.TemporaryDirectory() as td:
            Path(td, "manifest.json").write_text(json.dumps({
                "start": "2026-11-08", "end": "2026-12-07", "pages": [old_first, old_second]}))
            rc, _, _ = self.invoke_raw(["--out", td, "--pages", "first", "--start", "2026-11-08",
                                        "--end", "2026-12-07"], load_pages=Mock(return_value=pages),
                run_capture=Mock(return_value={"status": "ok", "records": [{}]}),
                write_page=Mock(return_value=(new_first, [])), scan=Mock(return_value=[]))
            manifest = json.loads(Path(td, "manifest.json").read_text())
        self.assertEqual(rc, 0)
        self.assertEqual(manifest["pages"], [old_second, new_first])
        self.assertEqual(len({page["key"] for page in manifest["pages"]}), 2)

    def test_non_object_manifest_pages_are_ignored_with_and_without_resume(self):
        page = {"key": "first", "url": "https://invalid.test"}
        retained = {"key": "second", "status": "incomplete", "records": 0, "replays": 0,
                    "tables": 0, "metrics": {}}
        summary = {"key": "first", "status": "ok", "records": 0, "replays": 0,
                   "tables": 0, "metrics": {}}
        for resume in (False, True):
            with self.subTest(resume=resume), tempfile.TemporaryDirectory() as td:
                Path(td, "manifest.json").write_text(json.dumps({
                    "start": "2026-11-08", "end": "2026-12-07",
                    "pages": ["bad", 7, None, {"status": "missing key"}, retained]}))
                args = ["--out", td, "--start", "2026-11-08", "--end", "2026-12-07"]
                if resume:
                    args.append("--resume")
                rc, _, stderr = self.invoke_raw(args, load_pages=Mock(return_value=[page]),
                    run_capture=Mock(return_value={"status": "ok", "records": []}),
                    write_page=Mock(return_value=(summary, [])), scan=Mock(return_value=[]))
                manifest = json.loads(Path(td, "manifest.json").read_text())
                self.assertEqual(rc, 0)
                self.assertNotIn("Traceback", stderr)
                self.assertEqual(manifest["pages"], [retained, summary])

    @patch.object(raw, "dt", wraps=dt)
    def test_malformed_manifest_page_schema_is_dropped_and_rerunnable(self, clock):
        # Compare complete pages even if the two captures cross a second boundary.
        clock.datetime.now.return_value = dt.datetime(2026, 12, 13, tzinfo=dt.timezone.utc)
        page = {"key": "fresh", "url": "https://invalid.test"}
        malformed = [
            {"key": "bad"},
            {"key": "bad", "status": "ok"},
            {"key": "bad", "status": "ok", "records": 0, "replays": 0,
             "tables": 0, "metrics": []},
            {"key": "bad", "status": "ok", "records": "0", "replays": 0,
             "tables": 0},
            {"key": "bad", "status": "ok", "records": 0, "replays": 0,
             "tables": None},
        ]
        capture_result = {"key": "fresh", "status": "ok", "records": []}
        for resume in (False, True):
            with self.subTest(resume=resume), tempfile.TemporaryDirectory() as td:
                args = ["--out", td, "--start", "2026-11-08", "--end", "2026-12-07"]
                if resume:
                    args.append("--resume")
                Path(td, "manifest.json").write_text(json.dumps({
                    "start": "2026-11-08", "end": "2026-12-07", "pages": malformed}))
                first = self.invoke_raw(args, load_pages=Mock(return_value=[page]),
                                        run_capture=Mock(return_value=capture_result),
                                        scan=Mock(return_value=[]))
                first_manifest = json.loads(Path(td, "manifest.json").read_text())
                second = self.invoke_raw(args, load_pages=Mock(return_value=[page]),
                                         run_capture=Mock(return_value=capture_result),
                                         scan=Mock(return_value=[]))
                second_manifest = json.loads(Path(td, "manifest.json").read_text())
                self.assertEqual((first[0], second[0]), (0, 0))
                self.assertNotIn("Traceback", first[2] + second[2])
                self.assertEqual(first[2].splitlines(),
                                 ["ignored 5 invalid manifest page entries"])
                self.assertEqual(first_manifest["pages"], second_manifest["pages"])
                self.assertEqual(first_manifest["pages"][0]["key"], "fresh")
                self.assertEqual(first_manifest["pages"][0]["records"], 0)

    def test_non_resume_different_range_does_not_retain_old_pages(self):
        page = {"key": "fresh", "url": "https://invalid.test"}
        old = {"key": "old", "status": "ok", "records": 4, "replays": 1,
               "tables": 2, "metrics": {}}
        with tempfile.TemporaryDirectory() as td:
            Path(td, "manifest.json").write_text(json.dumps({
                "start": "2000-01-01", "end": "2000-01-02", "pages": [old]}))
            rc, _, stderr = self.invoke_raw(
                ["--out", td, "--start", "2026-11-08", "--end", "2026-12-07"],
                load_pages=Mock(return_value=[page]),
                run_capture=Mock(return_value={"key": "fresh", "status": "ok", "records": []}),
                scan=Mock(return_value=[]))
            manifest = json.loads(Path(td, "manifest.json").read_text())
        self.assertEqual(rc, 0)
        self.assertNotIn("Traceback", stderr)
        self.assertEqual([entry["key"] for entry in manifest["pages"]], ["fresh"])

    def test_failed_recollection_replaces_prior_ok_manifest_entry(self):
        page = {"key": "missing", "url": "https://invalid.test"}
        with tempfile.TemporaryDirectory() as td:
            Path(td, "manifest.json").write_text(json.dumps({
                "start": "2026-11-08", "end": "2026-12-07",
                "pages": [{"key": "missing", "status": "ok"}]}))
            rc, _, _ = self.invoke_raw(["--out", td, "--resume", "--start", "2026-11-08",
                                        "--end", "2026-12-07"], load_pages=Mock(return_value=[page]),
                run_capture=Mock(return_value={"key": "missing", "status": "aside_failed", "records": []}),
                scan=Mock(return_value=[]))
            manifest = json.loads(Path(td, "manifest.json").read_text())
        self.assertNotEqual(rc, 0)
        self.assertEqual([(p["key"], p["status"]) for p in manifest["pages"]],
                         [("missing", "aside_failed")])

    def test_zero_record_ok_page_writes_empty_raw_and_is_reused(self):
        page = {"key": "empty", "url": "https://invalid.test"}
        capture = Mock(return_value={"key": "empty", "status": "ok", "records": []})
        with tempfile.TemporaryDirectory() as td:
            args = ["--out", td, "--resume", "--start", "2026-11-08", "--end", "2026-12-07"]
            first = self.invoke_raw(args, load_pages=Mock(return_value=[page]),
                                    run_capture=capture, scan=Mock(return_value=[]))
            second = self.invoke_raw(args, load_pages=Mock(return_value=[page]),
                                     run_capture=capture, scan=Mock(return_value=[]))
            raw_path = Path(td, "raw", "empty.jsonl")
            self.assertTrue(raw_path.is_file())
            self.assertEqual(raw_path.read_text(), "")
        self.assertEqual((first[0], second[0]), (0, 0))
        self.assertEqual(capture.call_args_list[1].args[3], [])

    def test_bad_or_different_manifest_without_raw_is_ignored(self):
        page = {"key": "fresh", "url": "https://invalid.test"}
        cases = ("{", "[]", json.dumps({"pages": {}}),
                 json.dumps({"start": "2000-01-01", "end": "2000-01-02", "pages": []}))
        for content in cases:
            with self.subTest(content=content), tempfile.TemporaryDirectory() as td:
                Path(td, "manifest.json").write_text(content)
                capture = Mock(return_value={"key": "fresh", "status": "ok", "records": []})
                rc, _, stderr = self.invoke_raw(["--out", td, "--resume", "--start", "2026-11-08",
                                                  "--end", "2026-12-07"], load_pages=Mock(return_value=[page]),
                                                 run_capture=capture, scan=Mock(return_value=[]))
                self.assertEqual(rc, 0)
                self.assertNotIn("Traceback", stderr)
                capture.assert_called_once()

    def test_different_or_invalid_manifest_with_raw_stops_on_one_line(self):
        page = {"key": "cached", "url": "https://invalid.test"}
        cases = ("{", "[]", json.dumps({"pages": {}}),
                 json.dumps({"start": "2000-01-01", "end": "2000-01-02", "pages": []}))
        for content in cases:
            with self.subTest(content=content), tempfile.TemporaryDirectory() as td:
                raw_dir = Path(td, "raw")
                raw_dir.mkdir()
                Path(raw_dir, "cached.jsonl").write_text("")
                Path(td, "manifest.json").write_text(content)
                capture = Mock(side_effect=AssertionError("capture should not run"))
                rc, _, stderr = self.invoke_raw(["--out", td, "--resume", "--start", "2026-11-08",
                                                  "--end", "2026-12-07"], load_pages=Mock(return_value=[page]),
                                                 run_capture=capture, scan=Mock(return_value=[]))
                self.assertNotEqual(rc, 0)
                self.assertEqual(len(stderr.splitlines()), 1)
                self.assertNotIn("Traceback", stderr)
                capture.assert_not_called()

    def test_cookie_reads_ignore_four_unusable_credential_sources(self):
        accounts = (
            {"keychainService": "browser-saved-login:chrome", "keychainAccount": "ref"},
            {"keychainService": "chun-erp:owner", "keychainAccount": "ref"},
            {"keychainService": "vault:item", "keychainAccount": "ref"},
            {"credentialSource": "typographical-error"},
        )
        page = {"key": "synthetic", "url": "https://invalid.test"}
        summary = {"key": "synthetic", "status": "ok", "records": 1, "replays": 0, "tables": 0, "metrics": {}}
        for account in accounts:
            account["loginId"] = "synthetic-login"
            with self.subTest(account=account), tempfile.TemporaryDirectory() as td:
                result = self.invoke_raw(["--out", td], account=account, load_pages=Mock(return_value=[page]),
                    run_capture=Mock(return_value={"status": "ok", "records": [{"cookie": "synthetic"}]}),
                    write_page=Mock(return_value=(summary, [])), scan=Mock(return_value=[]))
                self.assertEqual(result[0], 0)
                self.assertNotIn("auth_reason", result[1] + result[2])

    def test_auth_check_config_failures_empty_and_invalid_account_continue(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "accounts.json"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = auth_check.main(["--config", str(cfg), "--all", "--json"])
            self.assertEqual(rc, 3)
            self.assertEqual(json.loads(out.getvalue())[0]["auth_reason"], "account_config_unreadable")
            for content, reason in (("{", "account_config_unreadable"), ("{}", "account_not_configured")):
                cfg.write_text(content)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    rc = auth_check.main(["--config", str(cfg), "--all", "--json"])
                self.assertEqual(rc, 3)
                self.assertEqual(json.loads(out.getvalue())[0]["auth_reason"], reason)
            cfg.write_text(json.dumps({"bad": [], "good": {"credentialSource": "keychain", "keychainService": "svc", "keychainAccount": "ref"}}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), patch.object(auth_check.secret_store, "get_secret", return_value="synthetic"):
                rc = auth_check.main(["--config", str(cfg), "--all", "--json"])
            rows = json.loads(out.getvalue())
            self.assertEqual(rc, 3)
            self.assertEqual([r["account"] for r in rows], ["bad", "good"])
            self.assertEqual(rows[0]["auth_reason"], "account_config_unreadable")
            self.assertIsNone(rows[1]["auth_reason"])
            cfg.write_text(json.dumps({"typo": {"credentialSource": "typo-source"}}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = auth_check.main(["--config", str(cfg), "--all", "--json"])
            self.assertEqual(rc, 3)
            self.assertEqual(json.loads(out.getvalue())[0]["auth_reason"], "credential_source_unsupported")

    def status_failure(self, status):
        page = {"key": "synthetic", "url": "https://invalid.test"}
        summary = {"key": "synthetic", "status": status, "records": 1, "replays": 0, "tables": 0, "metrics": {}}
        with tempfile.TemporaryDirectory() as td:
            return self.invoke_raw(["--out", td], load_pages=Mock(return_value=[page]),
                                   run_capture=Mock(return_value={"status": status, "records": [{}]}),
                                   write_page=Mock(return_value=(summary, [])), scan=Mock(return_value=[]))

    def test_browser_session_browser_login_is_not_blocked_and_success_is_silent(self):
        account = {"loginId": "synthetic-login", "credentialSource": "browser_session"}
        capture = Mock(return_value={"cookies": [], "source": {}})
        rc, stdout, stderr = self.invoke_raw(["--browser-login", "chrome"], account=account,
                                             **{"cookie_store.capture": capture, "cookie_store.summary": Mock(return_value={})})
        self.assertEqual(rc, 0)
        capture.assert_called_once()
        self.assertNotIn("auth_reason", stdout + stderr)

    def test_sign_in_keychain_timeout_is_store_locked(self):
        account = {"loginId": "synthetic-login", "credentialSource": "keychain",
                   "keychainService": "svc", "keychainAccount": "ref"}
        result = self.invoke_raw(["--browser-login", "chrome", "--sign-in"], account=account,
            **{"cookie_store.capture": Mock(side_effect=secret_store.KeychainTimeout("synthetic timeout"))})
        self.assert_contract("credential_store_locked", *result)

    def test_saved_selector_and_legacy_reference_do_not_touch_keychain_or_network(self):
        for account in (
            {"loginId": "synthetic-login", "credentialSource": "saved_login_selector"},
            {"loginId": "synthetic-login", "keychainService": "browser-saved-login:chrome", "keychainAccount": "ref"},
        ):
            called = Mock(side_effect=AssertionError("keychain/network called"))
            rc, stdout, stderr = self.invoke_raw(["--login"], account=account, login=called)
            self.assert_contract("login_selector_unsupported", rc, stdout, stderr)
            called.assert_not_called()

    def test_successful_login_and_page_emit_no_auth_reason(self):
        login_result = self.invoke_raw(["--login"], login=Mock(return_value="signed_in"))
        self.assertEqual(login_result[0], 0)
        self.assertNotIn("auth_reason", login_result[1] + login_result[2])
        page = {"key": "synthetic", "url": "https://invalid.test"}
        summary = {"key": "synthetic", "status": "ok", "records": 1, "replays": 0, "tables": 0, "metrics": {}}
        with tempfile.TemporaryDirectory() as td:
            result = self.invoke_raw(["--out", td], load_pages=Mock(return_value=[page]),
                                     run_capture=Mock(return_value={"status": "ok", "records": [{}]}),
                                     write_page=Mock(return_value=(summary, [])), scan=Mock(return_value=[]))
        self.assertEqual(result[0], 0)
        self.assertNotIn("auth_reason", result[1] + result[2])
