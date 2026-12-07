#!/usr/bin/env python3
"""Translate bounded batches through Copilot CLI and save validated drafts."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

import translations as workflow


def log(message):
    print(f'[{datetime.now().astimezone():%H:%M:%S}] {message}', flush=True)


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


class ResponseError(workflow.WorkflowError):
    """Model content that can be set aside without retrying the CLI."""


def read_response(path, legacy_text=False):
    text = path.read_text(encoding="utf-8")
    if legacy_text:
        value = workflow.parse_json(text, strict=False)
        log("Recovering legacy text output: removing display line wraps from English.")
    else:
        content = None
        for line in text.splitlines():
            if not line.strip():
                continue
            event = workflow.parse_json(line)
            if not isinstance(event, dict):
                raise workflow.WorkflowError("Expected a Copilot JSONL event object.")
            if event.get("type") == "session.error":
                raise workflow.WorkflowError(f"Copilot reported an error: {event.get('data')}")
            if event.get("type") == "assistant.message" and not event.get("agentId"):
                data = event.get("data", {})
                if not data.get("parentToolCallId") and data.get("content"):
                    content = data["content"]
        if not isinstance(content, str):
            raise workflow.WorkflowError("No final assistant text found in Copilot JSONL output.")
        fenced = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", content.strip(), re.DOTALL | re.IGNORECASE)
        if fenced:
            log("Removing surrounding Markdown code fence from the JSON response.")
            content = fenced[1]
        try:
            value = workflow.parse_json(content)
        except (workflow.WorkflowError, ValueError) as error:
            raise ResponseError(f"Invalid response JSON: {error}") from error
    if isinstance(value, dict) and "translations" not in value and isinstance(value.get("response_template"), dict):
        log("Extracting filled response_template from the returned request envelope.")
        value = value["response_template"]
    if legacy_text and isinstance(value, dict) and isinstance(value.get("translations"), list):
        for unit in value["translations"]:
            if isinstance(unit, dict) and isinstance(unit.get("en"), str):
                unit["en"] = re.sub(r"[ \t]*[\r\n]+[ \t]*", " ", unit["en"])
    return value


def log_usage(path):
    if not path.exists():
        log(f"No CLI usage report was produced; check {path.parent / 'stderr.log'}.")
        return
    usage = workflow.read_json(path)
    nano = usage.get("totalNanoAiu")
    if not isinstance(nano, (int, float)) or nano < 0:
        raise workflow.WorkflowError(f"Invalid or missing totalNanoAiu in {path}.")
    credits = nano / 1_000_000_000
    log(f"Recorded usage: {credits:.6f} AI credits "
        f"(${credits / 100:.6f} USD equivalent; account billing/allowance applies).")
    return credits


def reader_url(value):
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise argparse.ArgumentTypeError("must be an http:// or https:// reader URL")
    return value


def batch_location(db, request, base_url):
    first, last = request["paragraphs"][0], request["paragraphs"][-1]
    chapter = db.execute(
        """SELECT c.id,c.label FROM paragraphs p JOIN chapters c
        ON c.edition=p.edition AND c.id=p.chapter_id WHERE p.edition=? AND p.id=?""",
        (request["edition"], first["id"]),
    ).fetchone()
    numbers = [int(p["id"].rsplit("-p", 1)[1]) for p in request["paragraphs"]]
    paragraph_range = (f'{first["id"]} through {last["id"]}'
                       if numbers == list(range(numbers[0], numbers[-1] + 1))
                       else ", ".join(p["id"] for p in request["paragraphs"]))
    location = f'{chapter["label"]}: {paragraph_range}'
    parts = urlsplit(base_url)
    link = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, chapter["id"]))
    return location, link


def run_copilot(executable, request, model, directory, timeout, max_credits):
    raw = directory / "events.jsonl"
    stderr = directory / "stderr.log"
    usage = directory / "usage.json"
    prompt = (
        "You are translating public-domain French literature, not editing code. "
        "Use only the supplied request. Return ONLY the filled response_template "
        "as a JSON object, without the outer request, Markdown fences, commentary, or tool calls. "
        f"Record method as Copilot CLI, requested model {model}, draft translation. "
        "Never claim independent linguistic review.\n\n"
        + json.dumps(request, ensure_ascii=False)
    )
    command = [
        executable, "--model", model, "--prompt", prompt,
        "--silent", "--stream", "off", "--output-format", "json",
        "--no-ask-user", "--disable-builtin-mcps",
        "--no-custom-instructions", "--no-auto-update", "--no-color",
        "--no-remote", "--usage-output-file", str(usage),
        "--max-ai-credits", str(max_credits),
    ]
    log(f"Model: {model}. Soft credit cap: {max_credits} for this invocation.")
    log(f"Output: {raw}\nCLI diagnostics: {stderr}\nUsage: {usage}")
    started = time.monotonic()
    with raw.open("x", encoding="utf-8") as output, stderr.open("x", encoding="utf-8") as errors:
        with subprocess.Popen(
            command, cwd=directory, stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
        ) as process:
            try:
                while True:
                    remaining = timeout - (time.monotonic() - started)
                    if remaining <= 0:
                        raise workflow.WorkflowError(f"Copilot exceeded the {timeout}s timeout.")
                    try:
                        code = process.wait(timeout=min(15, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        log(f"Still translating: {int(time.monotonic() - started)}s elapsed; "
                            f"{raw.stat().st_size:,} output bytes (not a completion percentage).")
                if code:
                    raise workflow.WorkflowError(f"Copilot exited with code {code}; inspect {stderr}.")
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
    log(f"Model finished in {int(time.monotonic() - started)}s; validating JSON and alignment.")
    return raw


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="Exact model ID from Copilot's /model picker; required for new model calls.")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--chapter", help="Optional filter, for example ch02; otherwise use book order.")
    selection.add_argument("--resume", metavar="BATCH_ID", help="Retry an existing queued batch; may consume credits again.")
    selection.add_argument("--receive-output", type=Path, help="Import saved CLI output without another model call.")
    parser.add_argument("--legacy-text", action="store_true", help="Recover old wrapped text output; only with --receive-output.")
    parser.add_argument("--batches", type=positive_int, help="Maximum batches per launch (default: 3; recovery: 1).")
    parser.add_argument("--paragraphs", type=positive_int, default=30)
    parser.add_argument("--max-chars", type=positive_int, default=15000, help="French source characters per batch, excluding context.")
    parser.add_argument("--timeout", type=positive_int, default=900, help="Seconds per invocation (default: 900).")
    parser.add_argument("--max-ai-credits", type=positive_int, default=30, help="CLI soft cap, minimum 30; not a hard spending limit.")
    parser.add_argument("--publish", action="store_true", help="Also export the reader, explicitly including all current drafts.")
    parser.add_argument("--continue-on-invalid-response", action="store_true",
                        help="Keep rejected responses queued for recovery and continue; execution/storage errors still stop.")
    parser.add_argument("--reader-url", type=reader_url, default="http://127.0.0.1:3000/",
                        help="Reader base URL for chapter links; default: http://127.0.0.1:3000/")
    parser.add_argument("--db", type=Path, default=workflow.DEFAULT_DB)
    args = parser.parse_args(argv)
    if args.max_ai_credits < 30:
        parser.error("--max-ai-credits must be at least 30 (Copilot CLI minimum)")
    if args.legacy_text and not args.receive_output:
        parser.error("--legacy-text requires --receive-output")
    recovery = bool(args.resume or args.receive_output)
    if recovery and args.continue_on_invalid_response:
        parser.error("--continue-on-invalid-response is only for new batches, not recovery")
    batch_limit = args.batches or (1 if recovery else 3)
    if recovery and batch_limit != 1:
        parser.error("--resume and --receive-output process one batch; use --batches 1")
    executable = None
    if not args.receive_output:
        if not args.model:
            parser.error("--model is required for a new model call")
        executable = shutil.which("copilot")
        if executable is None:
            parser.error("Copilot CLI is not installed or not on PATH. Install it and run copilot login.")
    db = None
    batch_id = None
    completed = []
    rejected = []
    credits_total = 0
    unknown_usage = 0
    started = time.monotonic()
    export_command = (f"python3 scripts/translations.py --db {shlex.quote(str(args.db.resolve()))}"
                      " export --include-drafts --chapters-dir public/data")
    try:
        db = workflow.connect(args.db.resolve())
        log(f"Run limit: {batch_limit} batches, each at most {args.paragraphs} paragraphs / "
            f"{args.max_chars:,} French characters; filter: {args.chapter or 'whole book, including preface'}.")
        for index in range(batch_limit):
            batch_id = None
            if args.receive_output:
                raw = args.receive_output.resolve()
                credit = log_usage(raw.parent / "usage.json")
                if credit is None:
                    unknown_usage += 1
                else:
                    credits_total += credit
                response = read_response(raw, legacy_text=args.legacy_text)
                if not isinstance(response, dict) or not isinstance(response.get("batch_id"), str):
                    raise workflow.WorkflowError("A response must be an object with a batch_id.")
                batch_id = response["batch_id"]
                request = json.loads(workflow.queued_batch(db, batch_id)["request_json"])
            else:
                if args.resume:
                    request = json.loads(workflow.queued_batch(db, args.resume)["request_json"])
                else:
                    request = workflow.batch_request(db, args.chapter, args.paragraphs, args.max_chars)
                if request is None:
                    log("No eligible pending paragraphs. Check ledger totals for queued or failed work.")
                    break
                batch_id = request["batch_id"]
                private = args.db.resolve().parent
                request_path = private / "requests" / f"{batch_id}.json"
                workflow.private_path(request_path)
                workflow.write_json(request_path, request)
                directory = private / "runs" / f"{batch_id}-{uuid.uuid4().hex[:8]}"
                workflow.private_path(directory)
                directory.mkdir(parents=True)
                units = sum(len(p["units"]) for p in request["paragraphs"])
                location, _ = batch_location(db, request, args.reader_url)
                log(f"Batch {index + 1}/{batch_limit} {batch_id}: {location}; "
                    f"{len(request['paragraphs'])} paragraphs, {units} units, "
                    f"{request['source_characters']:,} French characters.")
                log(f"Request saved: {request_path}")
                log(f"Recovery: ./translate-batch.sh --model {shlex.quote(args.model)} --resume {batch_id}"
                    f" --db {shlex.quote(str(args.db.resolve()))}")
                raw = directory / "events.jsonl"
                log(f"Reuse saved output without a new call: ./translate-batch.sh "
                    f"--receive-output {shlex.quote(str(raw))} --db {shlex.quote(str(args.db.resolve()))}")
                try:
                    raw = run_copilot(executable, request, args.model, directory, args.timeout, args.max_ai_credits)
                finally:
                    credit = log_usage(directory / "usage.json")
                    if credit is None:
                        unknown_usage += 1
                    else:
                        credits_total += credit
            output = args.db.resolve().parent / "responses" / f"{batch_id}.json"
            workflow.private_path(output)
            location, link = batch_location(db, request, args.reader_url)
            try:
                if not args.receive_output:
                    response = read_response(raw)
                if not isinstance(response, dict) or response.get("batch_id") != batch_id:
                    raise ResponseError("Response batch_id does not match this invocation's reserved batch.")
                try:
                    result = workflow.receive(db, response)
                except workflow.WorkflowError as error:
                    raise ResponseError(str(error)) from error
            except ResponseError as error:
                if not args.continue_on_invalid_response:
                    raise
                command = (f"./translate-batch.sh --receive-output {shlex.quote(str(raw))}"
                           f" --db {shlex.quote(str(args.db.resolve()))}"
                           f"{' --publish' if args.publish else ''}")
                record = {"batch_id": batch_id, "location": location, "error": str(error),
                          "output": str(raw), "request": str(request_path), "receive_command": command}
                recovery_path = directory / "recovery.json"
                workflow.write_json(recovery_path, record)
                rejected.append(record)
                log(f"RECOVERY NEEDED: {batch_id}; {location}; {error}")
                log(f"Raw output retained; batch stays queued. Recovery details: {recovery_path}")
                continue
            record = {"location": location, "link": link, "units": result["drafted"],
                      "paragraphs": len(request["paragraphs"]), "published": False}
            completed.append(record)
            workflow.write_json(output, response)
            log(f"Normalized response saved: {output}")
            log(f"Accepted {result['drafted']} units as drafts; no independent review recorded.")
            if args.publish:
                book = workflow.export_book(db, include_drafts=True)
                workflow.write_json(workflow.PUBLIC / "data/book.json", book, replace=True)
                workflow.export_chapters(book, workflow.PUBLIC / "data")
                record["published"] = True
                log(f"Published: {location}. Reload or open {link}")
            else:
                log(f"Saved, not published: {location}. Reader link after exporting: {link}")
            log(f"Run progress: {len(completed)}/{batch_limit} batches accepted; "
                f"{sum(r['units'] for r in completed)} units; "
                f"{credits_total:.6f} recorded AI credits"
                f"{' (partial: missing usage reports)' if unknown_usage else ''}.")
        else:
            log("Batch limit reached. Stopping for a spot-check; launch again to continue.")
        return 1 if rejected else 0
    except KeyboardInterrupt:
        log("Interrupted. No automatic retry; any unaccepted batch stays queued.")
        return 130
    except (workflow.WorkflowError, OSError, ValueError, sqlite3.Error) as error:
        print(f"Translation run failed: {error}", file=sys.stderr, flush=True)
        if batch_id:
            log(f"Check status for batch {batch_id}. Unaccepted work stays queued; "
                "requests and run logs are retained. Nothing is retried automatically.")
        return 1
    finally:
        if db is not None:
            try:
                counts = workflow.status(db)["units"]
                total = sum(counts.values())
                translated = counts.get("drafted", 0) + counts.get("reviewed", 0)
                log(f"SUMMARY: {len(completed)} batches, {sum(r['paragraphs'] for r in completed)} paragraphs, "
                    f"{sum(r['units'] for r in completed)} units accepted; "
                    f"{int(time.monotonic() - started)}s elapsed.")
                log(f"Recorded usage for processed outputs: {credits_total:.6f} AI credits "
                    f"(${credits_total / 100:.6f} USD equivalent)"
                    f"{f'; {unknown_usage} usage reports unavailable, total is partial' if unknown_usage else ''}.")
                log(f"Book coverage: {translated}/{total} units have draft/reviewed English "
                    f"({translated / total:.1%}). Ledger totals: {json.dumps(counts, sort_keys=True)}")
                if rejected:
                    log(f"RECOVERY SUMMARY: {len(rejected)} rejected batches left queued; "
                        "no automatic retries or repairs. Exit status will be nonzero.")
                    for record in rejected:
                        log(f"{record['batch_id']}: {record['location']}; {record['error']}; "
                            f"output: {record['output']}")
                        log(f"After inspecting/repairing the saved response: {record['receive_command']}")
                for record in completed:
                    log(f"{record['location']} ({record['units']} units): "
                        f"{'published' if record['published'] else 'saved, not published'}; {record['link']}")
                if completed:
                    if not all(record["published"] for record in completed):
                        log(f"To view unpublished results, run: {export_command}")
                    log("Start the reader with ./run-dev.sh if needed, then open the chapter links. "
                        "Links open chapters; paragraph ranges above identify the new work.")
            finally:
                db.close()


if __name__ == "__main__":
    raise SystemExit(main())
