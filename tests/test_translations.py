import copy
import hashlib
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import translations as workflow
import translate_batch as runner


ROOT = Path(__file__).resolve().parents[1]


def fixture(changed=False):
    paragraphs = [
        {"id": "ch01-p001", "fr": "Bonjour. Il arrive.", "sentences": [
            {"id": "ch01-p001-s01", "fr": "Bonjour.", "en": None},
            {"id": "ch01-p001-s02", "fr": "Il arrive.", "en": None},
        ]},
        {"id": "ch01-p002", "fr": "Il repart." if changed else "Il attend.", "sentences": [
            {"id": "ch01-p002-s01", "fr": "Il repart." if changed else "Il attend.", "en": "He waits."},
        ]},
    ]
    for paragraph in paragraphs:
        paragraph["fingerprint"] = workflow.digest([[u["id"], u["fr"]] for u in paragraph["sentences"]])
    return [{
        "id": "ch01", "label": "Chapitre I", "title": "Le départ", "paragraphs": paragraphs,
    }]


def snapshot(changed=False):
    chapters = fixture(changed)
    metadata = {
        "source_hash": workflow.digest("changed" if changed else "original"),
        "extractor_version": workflow.EXTRACTOR_VERSION,
        "segmentation_version": workflow.SEGMENTATION_VERSION,
        "snapshot_hash": workflow.digest(chapters),
    }
    return workflow.digest(metadata), metadata, chapters


class SourceTests(unittest.TestCase):
    def test_complete_source_matches_verified_browser_text_and_ids(self):
        chapters = workflow.extract_source((ROOT / "public/les_trois_mousquetaires.html").read_text())
        canonical = [[c["id"], c["label"], c["title"], [[p["id"], p["fr"]] for p in c["paragraphs"]]] for c in chapters]
        actual = hashlib.sha256(json.dumps(canonical, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(actual, "94929f4ef5ca90eba5ed013fa7959b2a51a63559eb32df3cf028e1abd900c844")
        self.assertIn("Sa généreuse Éminence", chapters[-1]["paragraphs"][-1]["fr"])

    def test_segmentation_preserves_abbreviations_dialogue_and_all_source_text(self):
        text = "— M. de Tréville ! demanda-t-il. Il arrive. « Vraiment ? » Oui."
        self.assertEqual(workflow.segment(text), [
            "— M. de Tréville ! demanda-t-il.", "Il arrive.", "« Vraiment ? »", "Oui.",
        ])
        self.assertEqual(" ".join(workflow.segment(text)), text)
        self.assertEqual(workflow.segment("Il voit Mme. Bonacieux. Elle attend."), [
            "Il voit Mme. Bonacieux.", "Elle attend.",
        ])
        self.assertEqual(workflow.segment("« Il arrive. Il attend. »"), [
            "« Il arrive.", "Il attend. »",
        ])

    def test_seed_ids_and_prose_are_frozen(self):
        seed = json.loads((ROOT / "public/data/demo.json").read_text())
        _, _, chapters = workflow.prepare_source(ROOT / "public/les_trois_mousquetaires.html", seed)
        actual = {p["id"]: p["sentences"] for c in chapters for p in c["paragraphs"]}
        for paragraph in seed["paragraphs"]:
            self.assertEqual(actual[paragraph["id"]], paragraph["sentences"])
        broken = copy.deepcopy(seed)
        broken["paragraphs"][0]["sentences"][0]["fr"] = "Different French."
        with self.assertRaisesRegex(workflow.WorkflowError, "mismatch"):
            workflow.prepare_source(ROOT / "public/les_trois_mousquetaires.html", broken)

    def test_changed_neighbor_context_invalidates_translation_fingerprint(self):
        source = ROOT / "public/les_trois_mousquetaires.html"
        seed = json.loads((ROOT / "public/data/demo.json").read_text())
        original = workflow.prepare_source(source, seed)[2]
        raw = source.read_text()
        changed = raw.replace("Paris, vous vous en repentiriez tout de suite", "Paris, vous vous en souviendriez tout de suite", 1)
        self.assertNotEqual(changed, raw)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "changed.html"
            path.write_text(changed)
            updated = workflow.prepare_source(path, seed)[2]
        old = next(p for p in original[1]["paragraphs"] if p["id"] == "ch01-p045")
        new = next(p for p in updated[1]["paragraphs"] if p["id"] == old["id"])
        self.assertEqual(old["sentences"], new["sentences"])
        self.assertNotEqual(old["fingerprint"], new["fingerprint"])


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "ledger.sqlite3"
        self.db = workflow.connect(self.path, create=True)
        self.patcher = patch.object(workflow, "prepare_source", return_value=snapshot())
        self.prepare = self.patcher.start()
        workflow.initialize(self.db, Path("unused"), {})

    def tearDown(self):
        self.patcher.stop()
        self.db.close()
        self.directory.cleanup()

    def response(self, request):
        result = copy.deepcopy(request["response_template"])
        result["method"] = "test translator"
        for unit in result["translations"]:
            unit["en"] = f'English for {unit["id"]}.'
        return result

    def test_idempotent_init_and_interruption_resume_do_not_duplicate_work(self):
        request = workflow.batch_request(self.db, limit=1)
        self.db.close()
        self.db = workflow.connect(self.path)
        result = workflow.initialize(self.db, Path("unused"), {})
        self.assertTrue(result["unchanged"])
        restored = json.loads(workflow.queued_batch(self.db, request["batch_id"])["request_json"])
        self.assertEqual(restored, request)
        self.assertIsNone(workflow.batch_request(self.db))
        workflow.receive(self.db, self.response(restored))
        self.assertEqual(workflow.status(self.db)["units"], {"drafted": 3})
        with self.assertRaisesRegex(workflow.WorkflowError, "completed"):
            workflow.receive(self.db, self.response(restored))

    def test_reservations_are_visible_to_another_connection(self):
        workflow.batch_request(self.db, limit=1)
        other = workflow.connect(self.path)
        try:
            self.assertIsNone(workflow.batch_request(other))
        finally:
            other.close()

    def test_batch_character_limit_is_exact_and_failed_work_needs_explicit_retry(self):
        with self.assertRaisesRegex(workflow.WorkflowError, "increase --max-chars"):
            workflow.batch_request(self.db, max_chars=5)
        self.assertFalse(workflow.status(self.db)["open_or_failed_batches"])
        request = workflow.batch_request(self.db, max_chars=len("Bonjour. Il arrive."))
        self.assertEqual(request["source_characters"], len("Bonjour. Il arrive."))
        workflow.fail_batch(self.db, request["batch_id"], "Translator interrupted.")
        self.assertIsNone(workflow.batch_request(self.db))
        retry = workflow.batch_request(self.db, retry_failed=True)
        self.assertNotEqual(retry["batch_id"], request["batch_id"])
        self.assertEqual(retry["paragraphs"], request["paragraphs"])

    def test_invalid_responses_are_rejected_atomically(self):
        request = workflow.batch_request(self.db)
        original = self.response(request)
        malformed = []
        missing = copy.deepcopy(original)
        missing["translations"].pop()
        malformed.append(missing)
        duplicate = copy.deepcopy(original)
        duplicate["translations"][1] = duplicate["translations"][0]
        malformed.append(duplicate)
        reordered = copy.deepcopy(original)
        reordered["translations"].reverse()
        malformed.append(reordered)
        empty = copy.deepcopy(original)
        empty["translations"][1]["en"] = "  "
        malformed.append(empty)
        wrong_hash = copy.deepcopy(original)
        wrong_hash["translations"][1]["source_hash"] = "stale"
        malformed.append(wrong_hash)
        wrong_request = copy.deepcopy(original)
        wrong_request["request_hash"] = "stale"
        malformed.append(wrong_request)
        for response in malformed:
            with self.subTest(response=response):
                with self.assertRaises(workflow.WorkflowError):
                    workflow.receive(self.db, response)
                self.assertEqual(workflow.status(self.db)["units"], {"drafted": 1, "queued": 2})
                self.assertEqual(self.db.execute("SELECT count(*) FROM attempts").fetchone()[0], 1)

    def test_reviewed_only_export_and_explicit_revision_keep_attempt_history(self):
        request = workflow.batch_request(self.db)
        workflow.receive(self.db, self.response(request))
        draft = workflow.export_book(self.db, include_drafts=True)
        self.assertTrue(all(u["en"] for p in draft["chapters"][0]["paragraphs"] for u in p["sentences"]))
        reviewed = workflow.export_book(self.db)
        self.assertTrue(all(u["en"] is None for p in reviewed["chapters"][0]["paragraphs"] for u in p["sentences"]))
        workflow.review(self.db, request["batch_id"], "Checked against French context.")
        workflow.review(self.db, "seed", "Accepted sample.")
        with self.assertRaisesRegex(workflow.WorkflowError, "allow-reviewed"):
            workflow.revise(self.db, "ch01-p001", "Improve wording.")
        workflow.revise(self.db, "ch01-p001", "Improve wording.", allow_reviewed=True)
        exported = workflow.export_book(self.db)
        self.assertIsNone(exported["chapters"][0]["paragraphs"][0]["sentences"][0]["en"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM attempts").fetchone()[0], 3)
        self.assertEqual(self.db.execute("SELECT reason FROM events").fetchone()[0], "Improve wording.")

    def test_new_source_version_carries_only_unchanged_context_and_rejects_stale_batches(self):
        request = workflow.batch_request(self.db)
        self.prepare.return_value = snapshot(True)
        with self.assertRaisesRegex(workflow.WorkflowError, "new-version"):
            workflow.initialize(self.db, Path("unused"), {})
        result = workflow.initialize(self.db, Path("unused"), {}, new_version=True)
        self.assertEqual(result["seeded"], 0)
        self.assertEqual(workflow.status(self.db)["units"], {"pending": 3})
        with self.assertRaisesRegex(workflow.WorkflowError, "inactive"):
            workflow.receive(self.db, self.response(request))
        self.assertFalse(workflow.export_book(self.db)["legacy_bookmarks_compatible"])

    def test_unchanged_reviewed_work_survives_new_edition(self):
        workflow.review(self.db, "seed", "Accepted.")
        edition, metadata, chapters = snapshot()
        metadata["extractor_version"] = "new-extractor"
        self.prepare.return_value = workflow.digest(metadata), metadata, chapters
        result = workflow.initialize(self.db, Path("unused"), {}, new_version=True)
        self.assertEqual(result["carried"], 1)
        unit = workflow.export_book(self.db)["chapters"][0]["paragraphs"][1]["sentences"][0]
        self.assertEqual(unit["en"], "He waits.")

    def test_atomic_file_output_preserves_existing_request(self):
        output = Path(self.directory.name) / "request.json"
        workflow.write_json(output, {"request": 1})
        workflow.write_json(output, {"request": 1})
        with self.assertRaisesRegex(workflow.WorkflowError, "overwrite"):
            workflow.write_json(output, {"request": 2})
        self.assertEqual(json.loads(output.read_text()), {"request": 1})
        workflow.write_json(output, {"request": 2}, replace=True)
        self.assertEqual(json.loads(output.read_text()), {"request": 2})

    def test_request_can_be_recovered_after_file_write_failure(self):
        output = Path(self.directory.name) / "recovered.json"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with patch.object(workflow, "write_json", side_effect=OSError("disk unavailable")):
                code = workflow.main(["--db", str(self.path), "batch", "--out", str(output)])
            self.assertEqual(code, 1)
            batches = workflow.status(self.db)["open_or_failed_batches"]
            self.assertEqual(len(batches), 1)
            code = workflow.main(["--db", str(self.path), "batch", "--resume", batches[0]["id"], "--out", str(output)])
            self.assertEqual(code, 0)
        recovered = json.loads(output.read_text())
        self.assertEqual(recovered["batch_id"], batches[0]["id"])
        self.assertEqual(len(workflow.status(self.db)["open_or_failed_batches"]), 1)

    def test_unrelated_database_and_duplicate_json_keys_are_rejected(self):
        path = Path(self.directory.name) / "unrelated.sqlite3"
        other = sqlite3.connect(path)
        other.execute("CREATE TABLE unrelated (id INTEGER)")
        other.close()
        with self.assertRaisesRegex(workflow.WorkflowError, "unrelated"):
            workflow.connect(path, create=True)
        response = Path(self.directory.name) / "duplicate.json"
        response.write_text('{"en":"one","en":"two"}')
        with self.assertRaisesRegex(workflow.WorkflowError, "Duplicate JSON"):
            workflow.read_json(response)


class CopilotBatchTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.db_path = self.root / "ledger.sqlite3"
        with patch.object(workflow, "prepare_source", return_value=snapshot()):
            db = workflow.connect(self.db_path, create=True)
            workflow.initialize(db, Path("unused"), {})
            db.close()
        self.fake = self.root / "copilot"
        self.fake.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            "assert '--deny-tool' not in args\n"
            "assert not any(arg.startswith('--available-tools') for arg in args)\n"
            "assert '--disable-mcp-server' not in args\n"
            "assert not {'--allow-all', '--allow-all-tools', '--yolo'} & set(args)\n"
            "assert args[args.index('--output-format') + 1] == 'json'\n"
            "mode = os.environ.get('FAKE_COPILOT_MODE', 'valid')\n"
            "if mode == 'fail':\n"
            "    print('Model unavailable', file=sys.stderr)\n"
            "    sys.exit(7)\n"
            "request = json.loads(args[args.index('--prompt') + 1].split('\\n\\n', 1)[1])\n"
            "if request['paragraphs'][0]['id'] == os.environ.get('FAKE_FAIL_PARAGRAPH'):\n"
            "    print('Second batch failed', file=sys.stderr)\n"
            "    sys.exit(7)\n"
            "response = request['response_template']\n"
            "response['method'] = 'fake Copilot for tests'\n"
            "for unit in response['translations']: unit['en'] = 'English test sentence.'\n"
            "if mode == 'invalid': response['translations'].pop()\n"
            "print(json.dumps({'type': 'assistant.message_delta', 'data': {'deltaContent': 'ignored'}}))\n"
            "content = json.dumps(response)\n"
            "if request['paragraphs'][0]['id'] == os.environ.get('FAKE_INVALID_PARAGRAPH'):\n"
            "    if mode == 'bad-quote': content = content.replace('English test sentence.', 'An unescaped \"quote\".')\n"
            "    elif mode == 'wrong-batch':\n"
            "        response['batch_id'] = 'wrong-batch-id'\n"
            "        content = json.dumps(response)\n"
            "    elif mode == 'session-error':\n"
            "        print(json.dumps({'type': 'session.error', 'data': {'message': 'Service failed'}}))\n"
            "    elif mode == 'extra-unit':\n"
            "        response['translations'].insert(2, dict(response['translations'][1]))\n"
            "        content = json.dumps(response)\n"
            "    else:\n"
            "        response['translations'].pop()\n"
            "        content = json.dumps(response)\n"
            "if mode == 'fenced': content = '```json\\n' + content + '\\n```'\n"
            "print(json.dumps({'type': 'assistant.message', 'data': {'content': content}}))\n"
            "with open(args[args.index('--usage-output-file') + 1], 'w') as file:\n"
            "    json.dump({'totalNanoAiu': 658122500}, file)\n",
            encoding="utf-8",
        )
        self.fake.chmod(0o755)

    def tearDown(self):
        self.directory.cleanup()

    def run_batch(self, *args, mode="valid"):
        with patch.object(runner.shutil, "which", return_value=str(self.fake)):
            with patch.dict(os.environ, {"FAKE_COPILOT_MODE": mode}):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    return runner.main(["--db", str(self.db_path), "--model", "test-model", *args])

    def ledger_status(self):
        db = workflow.connect(self.db_path)
        try:
            return workflow.status(db)
        finally:
            db.close()

    def test_batch_imports_drafts_and_keeps_run_output_without_publishing(self):
        with patch.object(workflow, "export_book") as export:
            self.assertEqual(self.run_batch("--chapter", "ch01"), 0)
        export.assert_not_called()
        self.assertEqual(self.ledger_status()["units"], {"drafted": 3})
        outputs = list((self.root / "runs").glob("*/events.jsonl"))
        self.assertEqual(len(outputs), 1)
        self.assertTrue(outputs[0].with_name("stderr.log").exists())
        responses = list((self.root / "responses").glob("*.json"))
        self.assertEqual(len(responses), 1)
        self.assertEqual(len(workflow.read_json(responses[0])["translations"]), 2)

    def test_invalid_output_stays_queued_and_resume_can_publish_without_duplicate_reservation(self):
        self.assertEqual(self.run_batch("--chapter", "ch01", mode="invalid"), 1)
        state = self.ledger_status()
        self.assertEqual(state["units"], {"drafted": 1, "queued": 2})
        batch_id = state["open_or_failed_batches"][0]["id"]
        public = self.root / "public"
        with patch.object(workflow, "PUBLIC", public):
            self.assertEqual(self.run_batch("--resume", batch_id, "--publish"), 0)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 3})
        self.assertEqual(len(list((self.root / "requests").glob("*.json"))), 1)
        self.assertEqual(len(list((self.root / "runs").glob("*/events.jsonl"))), 2)
        exported = workflow.read_json(public / "data/book.json")
        self.assertEqual(exported["translation_policy"], "drafts-included")

    def test_cli_failure_and_timeout_do_not_import_or_retry(self):
        self.assertEqual(self.run_batch("--chapter", "ch01", mode="fail"), 1)
        batch_id = self.ledger_status()["open_or_failed_batches"][0]["id"]
        errors = next((self.root / "runs").glob("*/stderr.log")).read_text()
        self.assertIn("Model unavailable", errors)
        with patch.object(runner.time, "monotonic", side_effect=[0, 0, 2, 3]):
            self.assertEqual(self.run_batch("--resume", batch_id, "--timeout", "1"), 1)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 1, "queued": 2})
        self.assertEqual(len(list((self.root / "runs").glob("*/events.jsonl"))), 2)

    def initialize_two_chapters(self):
        self.db_path = self.root / "multi.sqlite3"
        chapters = fixture()
        chapters.append({
            "id": "ch02", "label": "Chapitre II", "title": "La suite", "paragraphs": [{
                "id": "ch02-p001", "fr": "Il continue.",
                "sentences": [{"id": "ch02-p001-s01", "fr": "Il continue.", "en": None}],
                "fingerprint": workflow.digest([["ch02-p001-s01", "Il continue."]]),
            }],
        })
        metadata = snapshot()[1]
        metadata["snapshot_hash"] = workflow.digest(chapters)
        with patch.object(workflow, "prepare_source", return_value=(workflow.digest(metadata), metadata, chapters)):
            db = workflow.connect(self.db_path, create=True)
            workflow.initialize(db, Path("unused"), {})
            db.close()

    def test_automatic_run_advances_chapters_stops_when_done_and_summarizes_locations(self):
        self.initialize_two_chapters()
        output = io.StringIO()
        public = self.root / "public"
        with patch.object(runner.shutil, "which", return_value=str(self.fake)):
            with patch.object(workflow, "PUBLIC", public), redirect_stdout(output):
                code = runner.main(["--db", str(self.db_path), "--model", "test-model",
                                    "--batches", "10", "--publish", "--reader-url", "http://127.0.0.1:3187/"])
        self.assertEqual(code, 0)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 4})
        self.assertEqual(len(list((self.root / "requests").glob("*.json"))), 2)
        text = output.getvalue()
        self.assertIn("No eligible pending paragraphs", text)
        self.assertIn("SUMMARY: 2 batches, 2 paragraphs, 3 units accepted", text)
        self.assertIn("1.316245 AI credits", text)
        self.assertIn("ch01-p001 through ch01-p001", text)
        self.assertIn("ch02-p001 through ch02-p001", text)
        self.assertIn("http://127.0.0.1:3187/#ch02", text)
        self.assertIn("4/4 units", text)
        exported = workflow.read_json(public / "data/book.json")
        self.assertEqual(exported["chapters"][1]["paragraphs"][0]["sentences"][0]["en"], "English test sentence.")

    def test_batch_limit_checkpoints_and_next_launch_skips_completed_work(self):
        self.initialize_two_chapters()
        self.assertEqual(self.run_batch("--batches", "1"), 0)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 3, "pending": 1})
        self.assertEqual(self.run_batch("--batches", "1"), 0)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 4})
        self.assertEqual(len(list((self.root / "requests").glob("*.json"))), 2)

    def test_later_failure_stops_run_preserving_previous_batch_and_reports_partial_usage(self):
        self.initialize_two_chapters()
        output = io.StringIO()
        public = self.root / "public"
        with patch.object(runner.shutil, "which", return_value=str(self.fake)):
            with patch.dict(os.environ, {"FAKE_FAIL_PARAGRAPH": "ch02-p001"}):
                with patch.object(workflow, "PUBLIC", public), redirect_stdout(output), redirect_stderr(io.StringIO()):
                    code = runner.main(["--db", str(self.db_path), "--model", "test-model",
                                        "--batches", "10", "--publish"])
        self.assertEqual(code, 1)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 3, "queued": 1})
        self.assertEqual(len(list((self.root / "requests").glob("*.json"))), 2)
        self.assertIn("SUMMARY: 1 batches, 1 paragraphs, 2 units accepted", output.getvalue())
        self.assertIn("total is partial", output.getvalue())
        exported = workflow.read_json(public / "data/book.json")
        self.assertTrue(exported["chapters"][0]["paragraphs"][0]["sentences"][0]["en"])
        self.assertIsNone(exported["chapters"][1]["paragraphs"][0]["sentences"][0]["en"])

    def test_location_summary_lists_gaps_instead_of_claiming_a_complete_range(self):
        db = workflow.connect(self.db_path)
        try:
            request = {"edition": workflow.active_edition(db),
                       "paragraphs": [{"id": "ch01-p001"}, {"id": "ch01-p003"}]}
            location, link = runner.batch_location(db, request, "http://127.0.0.1:3187/")
        finally:
            db.close()
        self.assertEqual(location, "Chapitre I: ch01-p001, ch01-p003")
        self.assertEqual(link, "http://127.0.0.1:3187/#ch01")

    def test_unattended_run_retains_rejected_batch_and_publishes_later_work(self):
        for mode in ("bad-quote", "wrong-batch", "bad-alignment", "extra-unit"):
            with self.subTest(mode=mode):
                self.initialize_two_chapters()
                output = io.StringIO()
                public = self.root / "public"
                with patch.object(runner.shutil, "which", return_value=str(self.fake)):
                    with patch.dict(os.environ, {"FAKE_INVALID_PARAGRAPH": "ch01-p001",
                                                 "FAKE_COPILOT_MODE": mode}):
                        with patch.object(workflow, "PUBLIC", public), redirect_stdout(output):
                            code = runner.main(["--db", str(self.db_path), "--model", "test-model",
                                                "--batches", "10", "--publish",
                                                "--continue-on-invalid-response"])
                self.assertEqual(code, 1)
                self.assertEqual(self.ledger_status()["units"], {"drafted": 2, "queued": 2})
                batch_id = self.ledger_status()["open_or_failed_batches"][0]["id"]
                reports = list((self.root / "runs").glob(f"{batch_id}-*/recovery.json"))
                self.assertEqual(len(reports), 1)
                report = workflow.read_json(reports[0])
                self.assertEqual(report["batch_id"], batch_id)
                self.assertIn("ch01-p001", report["location"])
                self.assertTrue(Path(report["output"]).exists())
                self.assertIn("--publish", report["receive_command"])
                self.assertIn("RECOVERY SUMMARY: 1", output.getvalue())
                self.assertIn("1.316245 AI credits", output.getvalue())
                exported = workflow.read_json(public / "data/book.json")
                self.assertIsNone(exported["chapters"][0]["paragraphs"][0]["sentences"][0]["en"])
                self.assertTrue(exported["chapters"][1]["paragraphs"][0]["sentences"][0]["en"])
                # Start the next case with a fresh ledger; retained run files have unique IDs.
                self.db_path.unlink()

    def test_unattended_mode_still_stops_on_execution_or_session_error(self):
        self.initialize_two_chapters()
        with patch.dict(os.environ, {"FAKE_INVALID_PARAGRAPH": "ch01-p001"}):
            self.assertEqual(self.run_batch("--batches", "10", "--continue-on-invalid-response",
                                            mode="session-error"), 1)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 1, "queued": 2, "pending": 1})
        self.assertEqual(len(list((self.root / "runs").glob("*/events.jsonl"))), 1)
        self.assertEqual(self.run_batch("--batches", "10", "--continue-on-invalid-response",
                                        mode="fail"), 1)
        self.assertEqual(len(list((self.root / "runs").glob("*/events.jsonl"))), 2)
        self.assertEqual(list((self.root / "runs").glob("*/recovery.json")), [])

    def test_rejected_batch_counts_toward_unattended_run_limit(self):
        self.initialize_two_chapters()
        self.assertEqual(self.run_batch("--batches", "1", "--continue-on-invalid-response",
                                        mode="invalid"), 1)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 1, "queued": 2, "pending": 1})
        self.assertEqual(len(list((self.root / "runs").glob("*/events.jsonl"))), 1)

    def test_unattended_mode_stops_on_publication_failure_after_saving_drafts(self):
        self.initialize_two_chapters()
        with patch.object(workflow, "export_book", side_effect=OSError("Export unavailable")):
            self.assertEqual(self.run_batch("--batches", "10", "--publish",
                                            "--continue-on-invalid-response"), 1)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 3, "pending": 1})
        self.assertEqual(len(list((self.root / "runs").glob("*/events.jsonl"))), 1)
        self.assertEqual(list((self.root / "runs").glob("*/recovery.json")), [])

    def test_recovery_rejects_multiple_batches_before_reserving_work(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            runner.main(["--model", "test-model", "--resume", "unused", "--batches", "2"])
        self.assertEqual(error.exception.code, 2)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 1, "pending": 2})

    def test_saved_wrapped_envelope_is_recovered_without_calling_copilot(self):
        db = workflow.connect(self.db_path)
        request = workflow.batch_request(db)
        db.close()
        response = copy.deepcopy(request["response_template"])
        response["method"] = "existing saved Copilot output"
        for unit in response["translations"]:
            unit["en"] = "Hello,\nworld."
        raw = self.root / "response.json"
        raw.write_text(json.dumps({"response_template": response}).replace("\\n", "\n"))
        with patch.object(runner.shutil, "which") as which, patch.object(runner, "run_copilot") as call:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = runner.main(["--db", str(self.db_path), "--receive-output", str(raw), "--legacy-text"])
        self.assertEqual(code, 0)
        which.assert_not_called()
        call.assert_not_called()
        saved = workflow.read_json(self.root / "responses" / f'{request["batch_id"]}.json')
        self.assertEqual(saved["translations"][0]["en"], "Hello, world.")
        self.assertEqual(self.ledger_status()["units"], {"drafted": 3})
        self.assertIn("\nworld.", raw.read_text())

    def test_fenced_cli_response_imports_and_publishes(self):
        public = self.root / "public"
        with patch.object(workflow, "PUBLIC", public):
            self.assertEqual(self.run_batch("--chapter", "ch01", "--publish", mode="fenced"), 0)
        self.assertEqual(self.ledger_status()["units"], {"drafted": 3})
        exported = workflow.read_json(public / "data/book.json")
        self.assertEqual(exported["chapters"][0]["paragraphs"][0]["sentences"][0]["en"], "English test sentence.")

    def test_fences_preserve_json_and_do_not_hide_invalid_content(self):
        path = self.root / "events.jsonl"
        expected = {"translations": [{"en": 'Literal ``` marks, a "quote", and a newline.\nNext.'}]}
        for fence in ["```json\n", "```\n", "```JSON\r\n"]:
            with self.subTest(fence=fence):
                content = " \n" + fence + json.dumps(expected) + "\n```\n "
                path.write_text(json.dumps({"type": "assistant.message", "data": {"content": content}}))
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(runner.read_response(path), expected)
        for content in ['```json\n{"en":"one","en":"two"}\n```',
                        '```json\n{"translations": []}',
                        'Here is the result:\n```json\n{}\n```',
                        '```json\n{}\n```\nExtra commentary']:
            with self.subTest(content=content):
                path.write_text(json.dumps({"type": "assistant.message", "data": {"content": content}}))
                with redirect_stdout(io.StringIO()), self.assertRaises((workflow.WorkflowError, ValueError)):
                    runner.read_response(path)

    def test_jsonl_preserves_escapes_and_rejects_duplicate_keys_errors_and_missing_final_text(self):
        path = self.root / "events.jsonl"
        expected = {"translations": [{"en": 'A "quote".\nAnother line.\\'}]}
        wrapped = {"response_template": expected}
        path.write_text(json.dumps({"type": "assistant.message", "data": {"content": json.dumps(wrapped)}}))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(runner.read_response(path), expected)
        for content in ['{"en":"one","en":"two"}', 'Not a JSON response']:
            path.write_text(json.dumps({"type": "assistant.message", "data": {"content": content}}))
            with self.assertRaises((workflow.WorkflowError, ValueError)):
                runner.read_response(path)
        for event in [{"type": "session.error", "data": {"message": "Model failed"}},
                      {"type": "assistant.message_delta", "data": {"deltaContent": "{}"}}]:
            path.write_text(json.dumps(event))
            with self.assertRaises(workflow.WorkflowError):
                runner.read_response(path)

    def test_usage_log_converts_nano_units_to_credits(self):
        path = self.root / "usage.json"
        path.write_text('{"totalNanoAiu":658122500}')
        output = io.StringIO()
        with redirect_stdout(output):
            runner.log_usage(path)
        self.assertIn("0.658123 AI credits", output.getvalue())
        self.assertIn("$0.006581 USD equivalent", output.getvalue())

    def test_waiting_logs_a_heartbeat_without_claiming_translation_progress(self):
        request = {"response_template": {}, "paragraphs": []}
        output = io.StringIO()
        with patch.object(runner.subprocess, "Popen") as popen:
            process = popen.return_value.__enter__.return_value
            process.wait.side_effect = [runner.subprocess.TimeoutExpired("copilot", 15), 0]
            process.poll.return_value = 0
            with patch.object(runner.time, "monotonic", side_effect=[0, 0, 15, 15, 16]):
                with redirect_stdout(output):
                    runner.run_copilot("copilot", request, "test-model", self.root, 900, 30)
        self.assertIn("Still translating: 15s elapsed", output.getvalue())
        self.assertIn("not a completion percentage", output.getvalue())
        process.terminate.assert_not_called()


class CommandLineTests(unittest.TestCase):
    def test_chapter_export_keeps_old_release_and_publishes_manifest_last(self):
        book = workflow.read_json(ROOT / "public/data/book.json")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = workflow.export_chapters(book, root)
            for expected, metadata in zip(book["chapters"], first["chapters"]):
                payload = workflow.read_json(root / metadata["url"])
                self.assertEqual(payload["chapter"], expected)
            changed = copy.deepcopy(book)
            changed["chapters"][0]["paragraphs"][0]["sentences"][0]["en"] = "Revised English."
            original_write = workflow.write_json

            def fail_chapter(path, *args, **kwargs):
                if path.name == "ch01.json":
                    raise OSError("Storage unavailable")
                return original_write(path, *args, **kwargs)

            with patch.object(workflow, "write_json", side_effect=fail_chapter):
                with self.assertRaises(OSError):
                    workflow.export_chapters(changed, root)
            self.assertEqual(workflow.read_json(root / "manifest.json"), first)
            second = workflow.export_chapters(changed, root)
            self.assertNotEqual(first["release"], second["release"])
            for metadata in first["chapters"]:
                self.assertTrue((root / metadata["url"]).exists())

    def test_real_source_file_batch_receive_review_and_export(self):
        sample = json.loads((ROOT / "public/data/demo.json").read_text())
        sentence = sample["paragraphs"][0]["sentences"][0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "ledger.sqlite3"

            def command(*args):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                    result = workflow.main(["--db", str(db), *args])
                self.assertEqual(result, 0, errors.getvalue())

            command("init")
            command("revise", "ch01-p045", "--reason", "Verify the file-based workflow.")
            request_path = root / "request.json"
            command("batch", "--paragraph", "ch01-p045", "--out", str(request_path))
            request = json.loads(request_path.read_text())
            command("batch", "--resume", request["batch_id"], "--out", str(root / "recovered.json"))
            self.assertEqual(request_path.read_bytes(), (root / "recovered.json").read_bytes())
            response = request["response_template"]
            response["method"] = "existing demo, workflow integration check"
            response["translations"][0]["en"] = sentence["en"]
            response_path = root / "response.json"
            workflow.write_json(response_path, response)
            command("receive", str(response_path))
            command("review", request["batch_id"], "--note", "Compared with the original demo.")
            export_path = root / "book.json"
            command("export", "--out", str(export_path))
            exported = json.loads(export_path.read_text())
            translated = [s for c in exported["chapters"] for p in c["paragraphs"] for s in p["sentences"] if s["en"]]
            self.assertEqual(translated, [sentence])
            self.assertNotIn("response_json", export_path.read_text())
            self.assertNotIn("method", exported)


if __name__ == "__main__":
    unittest.main()
