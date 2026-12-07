#!/usr/bin/env python3
"""Local, provider-independent preparation of aligned French/English content."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "public"
DEFAULT_DB = ROOT / "translation-work" / "ledger.sqlite3"
EXTRACTOR_VERSION = "wikisource-1849-v1"
SEGMENTATION_VERSION = "fr-conservative-v2"
SCHEMA_VERSION = 1
INSTRUCTIONS = (
    "Translate into English to help an English speaker learn French. Stay close "
    "to French wording and grammar while preserving idiomatic meaning; do not "
    "produce misleading word-for-word English. Use paragraph and nearby context. "
    "Return exactly the response_template structure with every requested ID and "
    "source_hash in the same order, filling en with nonempty English. Do not "
    "translate context-only passages. Do not merge, omit, renumber, or split IDs. "
    "If the proposed segmentation makes a faithful translation impossible, report "
    "the issue to the operator instead of returning misaligned translations. "
    "Do not claim independent review. Return JSON, not Markdown."
)


class WorkflowError(Exception):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def digest(value):
    data = value if isinstance(value, bytes) else canonical(value).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def normalize(text):
    return re.sub(r"[\s\u200c\ufeff]+", " ", text).strip()


@dataclass
class Element:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list = field(default_factory=list)


class SourceHTML(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Element("document")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        if tag == "p" and self.stack[-1].tag == "p":
            self.stack.pop()
        element = Element(tag, {key: value or "" for key, value in attrs})
        self.stack[-1].children.append(element)
        if tag not in self.VOID:
            self.stack.append(element)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def elements(node):
    yield node
    for child in node.children:
        if isinstance(child, Element):
            yield from elements(child)


def text_content(node, breaks=False):
    if isinstance(node, str):
        return node
    if node.tag == "br" and breaks:
        return " "
    return "".join(text_content(child, breaks) for child in node.children)


def extract_source(html):
    parser = SourceHTML()
    parser.feed(html)
    root = next((node for node in elements(parser.root) if node.attrs.get("id") == "ws-summary"), None)
    if root is None:
        raise WorkflowError("The French source has no ws-summary container.")
    chapters = []
    paragraph_number = 0
    stopped = False

    def emit(text, paragraph_id):
        if not chapters or stopped:
            return
        rows = chapters[-1]["paragraphs"]
        if not text.strip() and not rows:
            return
        target = paragraph_id or (rows[-1]["id"] if rows else f'{chapters[-1]["id"]}-p000')
        if not rows or rows[-1]["id"] != target:
            rows.append({"id": target, "fr": ""})
        rows[-1]["fr"] += text

    def walk(node, paragraph_id=None, ignored=False):
        nonlocal paragraph_number, stopped
        if isinstance(node, str):
            if not ignored:
                emit(node, paragraph_id)
            return
        if stopped:
            return
        if node.tag == "h3":
            index = len(chapters)
            chapter_id = "preface" if index == 0 else "epilogue" if index == 68 else f"ch{index:02}"
            heading = normalize(text_content(node, breaks=True))
            match = re.fullmatch(r"CHAPITRE (PREMIER|[IVXLCDM]+)\.\s*(.*)", heading)
            if (index in (0, 68) and heading not in ("PRÉFACE.", "ÉPILOGUE.")) or (index not in (0, 68) and not match):
                raise WorkflowError(f"Unexpected chapter heading: {heading}")
            label = f'Chapitre {"I" if index == 1 else match[1]}' if match else "Préface" if index == 0 else "Épilogue"
            chapters.append({"id": chapter_id, "label": label, "title": match[2] if match else label, "paragraphs": []})
            paragraph_number = 0
            return
        if node.tag == "div" and normalize(text_content(node)) == "FIN DES TROIS MOUSQUETAIRES.":
            stopped = True
            return
        if node.tag == "p" and chapters:
            paragraph_number += 1
            paragraph_id = f'{chapters[-1]["id"]}-p{paragraph_number:03}'
        classes = set(node.attrs.get("class", "").split())
        ignored = ignored or node.tag in {"script", "style", "figure", "figcaption"} or bool(
            classes & {"ws-pagenum", "ws-noexport", "reference", "references"}
        )
        if node.tag == "img":
            if not ignored and node.attrs.get("alt", "").startswith("lettrine "):
                emit(node.attrs["alt"].removeprefix("lettrine "), paragraph_id)
            return
        previous = None
        for child in node.children:
            caption = (
                isinstance(child, Element) and child.tag == "div" and previous is not None
                and previous.tag == "figure" and "text-align:center" in child.attrs.get("style", "")
            )
            walk(child, paragraph_id, ignored or caption)
            if isinstance(child, Element):
                previous = child

    walk(root)
    if len(chapters) != 69 or not stopped:
        raise WorkflowError("Expected the preface, 67 chapters, epilogue, and final marker.")
    for chapter in chapters:
        chapter["paragraphs"] = [
            {"id": p["id"], "fr": normalize(p["fr"])} for p in chapter["paragraphs"] if normalize(p["fr"])
        ]
        if not chapter["paragraphs"]:
            raise WorkflowError(f'{chapter["id"]} contains no text.')
    return chapters


def segment(text):
    """Conservative proposed units; unusual dialogue still needs human review."""
    starts = [0]
    for match in re.finditer(r'[.!?…]+(?:\s*[»”"])*\s+', text):
        before = text[:match.start() + 1]
        after = text[match.end():]
        if not after or (after[0].islower()) or not any(character.isalnum() for character in after):
            continue
        if text[match.start()] == "." and re.search(r"\b(?:M|MM|Mme|Mmes|Mlle|Mlles|Dr|St|etc|[A-ZÀ-ÖØ-Þ])\.$", before):
            continue
        starts.append(match.end())
    starts.append(len(text))
    result = [text[start:end].strip() for start, end in zip(starts, starts[1:]) if text[start:end].strip()]
    if " ".join(result) != text:
        raise WorkflowError("Segmentation changed the French text.")
    return result


def prepare_source(source, seed):
    raw = source.read_bytes()
    chapters = extract_source(raw.decode("utf-8"))
    seeds = {}
    for paragraph in seed["paragraphs"]:
        if paragraph["id"] in seeds:
            raise WorkflowError("The seed contains duplicate paragraph IDs.")
        seeds[paragraph["id"]] = paragraph["sentences"]
    used = set()
    ids = set()
    for chapter in chapters:
        for paragraph_index, paragraph in enumerate(chapter["paragraphs"]):
            override = seeds.get(paragraph["id"])
            if override is not None:
                used.add(paragraph["id"])
                if " ".join(s["fr"] for s in override) != paragraph["fr"]:
                    raise WorkflowError(f'Seed/source mismatch at {paragraph["id"]}.')
                units = override
            else:
                units = [
                    {"id": f'{paragraph["id"]}-s{index:02}', "fr": fr, "en": None}
                    for index, fr in enumerate(segment(paragraph["fr"]), 1)
                ]
            for unit in units:
                if (
                    not isinstance(unit.get("id"), str) or not re.fullmatch(re.escape(paragraph["id"]) + r"-s\d{2,}", unit["id"])
                    or unit["id"] in ids or not isinstance(unit.get("fr"), str) or not unit["fr"].strip()
                    or (unit.get("en") is not None and (not isinstance(unit["en"], str) or not unit["en"].strip()))
                ):
                    raise WorkflowError(f'Invalid source or seed unit at {paragraph["id"]}.')
                ids.add(unit["id"])
            paragraph["sentences"] = units
            paragraph["fingerprint"] = digest({
                "units": [[u["id"], u["fr"]] for u in units],
                "before": chapter["paragraphs"][paragraph_index - 1]["fr"][-600:] if paragraph_index else "",
                "after": chapter["paragraphs"][paragraph_index + 1]["fr"][:600] if paragraph_index + 1 < len(chapter["paragraphs"]) else "",
            })
    if used != seeds.keys():
        raise WorkflowError("Some seed paragraphs do not exist in this source.")
    snapshot = [[c["id"], c["label"], c["title"], [[p["id"], p["fingerprint"]] for p in c["paragraphs"]]] for c in chapters]
    metadata = {
        "source_hash": digest(raw),
        "extractor_version": EXTRACTOR_VERSION,
        "segmentation_version": SEGMENTATION_VERSION,
        "snapshot_hash": digest(snapshot),
    }
    return digest(metadata), metadata, chapters


SCHEMA = """
CREATE TABLE editions (
 id TEXT PRIMARY KEY, source_hash TEXT NOT NULL, extractor_version TEXT NOT NULL,
 segmentation_version TEXT NOT NULL, snapshot_hash TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE chapters (
 edition TEXT NOT NULL REFERENCES editions(id), id TEXT NOT NULL, ordinal INTEGER NOT NULL,
 label TEXT NOT NULL, title TEXT NOT NULL, PRIMARY KEY (edition,id)
);
CREATE TABLE paragraphs (
 edition TEXT NOT NULL, id TEXT NOT NULL, chapter_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
 fr TEXT NOT NULL, fingerprint TEXT NOT NULL, PRIMARY KEY (edition,id),
 FOREIGN KEY (edition,chapter_id) REFERENCES chapters(edition,id)
);
CREATE TABLE units (
 edition TEXT NOT NULL, id TEXT NOT NULL, paragraph_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
 fr TEXT NOT NULL, source_hash TEXT NOT NULL, PRIMARY KEY (edition,id),
 FOREIGN KEY (edition,paragraph_id) REFERENCES paragraphs(edition,id)
);
CREATE INDEX units_by_paragraph ON units(edition,paragraph_id,ordinal);
CREATE INDEX paragraphs_in_order ON paragraphs(edition,chapter_id,ordinal);
CREATE TABLE batches (
 id TEXT PRIMARY KEY, edition TEXT NOT NULL REFERENCES editions(id),
 status TEXT NOT NULL CHECK(status IN ('queued','completed','failed')),
 request_json TEXT NOT NULL, request_hash TEXT NOT NULL, response_json TEXT,
 error TEXT, created_at TEXT NOT NULL
);
CREATE TABLE attempts (
 id INTEGER PRIMARY KEY, edition TEXT NOT NULL, unit_id TEXT NOT NULL,
 batch_id TEXT REFERENCES batches(id), source_hash TEXT NOT NULL, en TEXT,
 status TEXT NOT NULL CHECK(status IN ('drafted','reviewed','failed')), method TEXT NOT NULL,
 review_note TEXT, error TEXT, copied_from INTEGER REFERENCES attempts(id), created_at TEXT NOT NULL,
 FOREIGN KEY (edition,unit_id) REFERENCES units(edition,id)
);
CREATE TABLE work (
 edition TEXT NOT NULL, unit_id TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('pending','queued','drafted','reviewed','failed')),
 batch_id TEXT REFERENCES batches(id), attempt_id INTEGER REFERENCES attempts(id),
 PRIMARY KEY(edition,unit_id), FOREIGN KEY(edition,unit_id) REFERENCES units(edition,id)
);
CREATE TABLE batch_units (
 batch_id TEXT NOT NULL REFERENCES batches(id), edition TEXT NOT NULL, unit_id TEXT NOT NULL,
 ordinal INTEGER NOT NULL, PRIMARY KEY(batch_id,unit_id),
 FOREIGN KEY(edition,unit_id) REFERENCES units(edition,id)
);
CREATE TABLE events (
 id INTEGER PRIMARY KEY, edition TEXT NOT NULL REFERENCES editions(id), paragraph_id TEXT NOT NULL,
 reason TEXT NOT NULL, created_at TEXT NOT NULL
);
"""


def private_path(path):
    if path.resolve().is_relative_to(PUBLIC.resolve()):
        raise WorkflowError("Keep the ledger and request files outside public/.")


def connect(path, create=False):
    private_path(path)
    if not create and not path.is_file():
        raise WorkflowError("No ledger exists. Run init first.")
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 0 and create:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
            db.close()
            raise WorkflowError("Refusing to initialize an unrelated, nonempty database.")
        db.executescript(f"BEGIN IMMEDIATE;\n{SCHEMA}\nPRAGMA user_version={SCHEMA_VERSION};\nCOMMIT;")
    elif version != SCHEMA_VERSION:
        db.close()
        raise WorkflowError(f"Unsupported ledger schema {version}; expected {SCHEMA_VERSION}.")
    return db


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.rollback()
        raise
    else:
        db.commit()


def active_edition(db):
    row = db.execute("SELECT value FROM settings WHERE key='active_edition'").fetchone()
    if row is None:
        raise WorkflowError("The ledger has not been initialized.")
    return row[0]


def initialize(db, source, seed, new_version=False):
    edition, metadata, chapters = prepare_source(source, seed)
    with transaction(db):
        previous_row = db.execute("SELECT value FROM settings WHERE key='active_edition'").fetchone()
        previous = previous_row[0] if previous_row else None
        if previous == edition:
            return {"edition": edition, "unchanged": True, "message": "Existing progress and seed translations were not overwritten."}
        if previous and not new_version:
            raise WorkflowError("Source or segmentation changed. Use init --new-version explicitly; old work will remain in history.")
        if db.execute("SELECT 1 FROM editions WHERE id=?", (edition,)).fetchone():
            raise WorkflowError("This historical edition already exists; refusing to reactivate it implicitly.")
        db.execute(
            "INSERT INTO editions VALUES (?,?,?,?,?,?)",
            (edition, metadata["source_hash"], metadata["extractor_version"], metadata["segmentation_version"], metadata["snapshot_hash"], now()),
        )
        carried = seeded = 0
        for ci, chapter in enumerate(chapters):
            db.execute("INSERT INTO chapters VALUES (?,?,?,?,?)", (edition, chapter["id"], ci, chapter["label"], chapter["title"]))
            for pi, paragraph in enumerate(chapter["paragraphs"]):
                db.execute("INSERT INTO paragraphs VALUES (?,?,?,?,?,?)", (edition, paragraph["id"], chapter["id"], pi, paragraph["fr"], paragraph["fingerprint"]))
                old_paragraph = db.execute("SELECT fingerprint FROM paragraphs WHERE edition=? AND id=?", (previous, paragraph["id"])).fetchone() if previous else None
                unchanged = old_paragraph and old_paragraph[0] == paragraph["fingerprint"]
                for ui, unit in enumerate(paragraph["sentences"]):
                    source_hash = digest(unit["fr"])
                    db.execute("INSERT INTO units VALUES (?,?,?,?,?,?)", (edition, unit["id"], paragraph["id"], ui, unit["fr"], source_hash))
                    old = db.execute(
                        "SELECT a.* FROM work w JOIN attempts a ON a.id=w.attempt_id WHERE w.edition=? AND w.unit_id=? AND w.status IN ('drafted','reviewed')",
                        (previous, unit["id"]),
                    ).fetchone() if unchanged else None
                    status = "pending"
                    attempt_id = None
                    if old or (previous is None and unit.get("en")):
                        status = old["status"] if old else "drafted"
                        cursor = db.execute(
                            "INSERT INTO attempts (edition,unit_id,source_hash,en,status,method,review_note,copied_from,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                            (edition, unit["id"], source_hash, old["en"] if old else unit["en"], status,
                             old["method"] if old else "existing-demo", old["review_note"] if old else None, old["id"] if old else None, now()),
                        )
                        attempt_id = cursor.lastrowid
                        carried += bool(old)
                        seeded += not bool(old)
                    db.execute("INSERT INTO work VALUES (?,?,?,?,?)", (edition, unit["id"], status, None, attempt_id))
        db.execute("INSERT OR REPLACE INTO settings VALUES ('active_edition',?)", (edition,))
        db.execute("INSERT OR IGNORE INTO settings VALUES ('initial_edition',?)", (edition,))
    return {"edition": edition, "chapters": len(chapters), "paragraphs": sum(len(c["paragraphs"]) for c in chapters), "seeded": seeded, "carried": carried}


def write_json(path, value, replace=False, compact=False):
    data = json.dumps(value, ensure_ascii=False, indent=None if compact else 2,
                      separators=(",", ":") if compact else None, sort_keys=True) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not replace:
        if path.read_text(encoding="utf-8") == data or read_json(path) == value:
            return
        raise WorkflowError(f"Refusing to overwrite a different file: {path}")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def batch_request(db, chapter=None, limit=3, max_chars=6000, retry_failed=False, paragraph_id=None):
    if limit < 1 or max_chars < 1:
        raise WorkflowError("Batch paragraph and source-character limits must be positive.")
    with transaction(db):
        edition = active_edition(db)
        allowed = ("pending", "failed") if retry_failed else ("pending",)
        rows = db.execute(
            """SELECT p.*, c.ordinal AS chapter_order FROM paragraphs p
            JOIN chapters c ON c.edition=p.edition AND c.id=p.chapter_id
            WHERE p.edition=? AND (? IS NULL OR p.chapter_id=?) AND (? IS NULL OR p.id=?)
            AND NOT EXISTS (SELECT 1 FROM units u JOIN work w ON w.edition=u.edition AND w.unit_id=u.id
              WHERE u.edition=p.edition AND u.paragraph_id=p.id AND w.status NOT IN (%s))
            ORDER BY c.ordinal,p.ordinal""" % ",".join("?" * len(allowed)),
            (edition, chapter, chapter, paragraph_id, paragraph_id, *allowed),
        ).fetchall()
        if chapter and not db.execute("SELECT 1 FROM chapters WHERE edition=? AND id=?", (edition, chapter)).fetchone():
            raise WorkflowError(f"Unknown chapter: {chapter}")
        if paragraph_id:
            paragraph = db.execute("SELECT chapter_id FROM paragraphs WHERE edition=? AND id=?", (edition, paragraph_id)).fetchone()
            if not paragraph or (chapter and paragraph["chapter_id"] != chapter):
                raise WorkflowError("The selected paragraph does not exist in that chapter.")
        if not rows:
            return None
        chosen = []
        size = 0
        for row in rows:
            if len(chosen) == limit or row["chapter_id"] != rows[0]["chapter_id"]:
                break
            if size + len(row["fr"]) > max_chars:
                if not chosen:
                    raise WorkflowError(f'{row["id"]} needs {len(row["fr"])} source characters; increase --max-chars.')
                break
            chosen.append(row)
            size += len(row["fr"])
        batch_id = uuid.uuid4().hex
        units = []
        paragraphs = []
        for paragraph in chosen:
            source_units = db.execute("SELECT id,fr,source_hash FROM units WHERE edition=? AND paragraph_id=? ORDER BY ordinal", (edition, paragraph["id"])).fetchall()
            before = db.execute("SELECT fr FROM paragraphs WHERE edition=? AND chapter_id=? AND ordinal=?", (edition, paragraph["chapter_id"], paragraph["ordinal"] - 1)).fetchone()
            after = db.execute("SELECT fr FROM paragraphs WHERE edition=? AND chapter_id=? AND ordinal=?", (edition, paragraph["chapter_id"], paragraph["ordinal"] + 1)).fetchone()
            paragraphs.append({
                "id": paragraph["id"], "fr": paragraph["fr"],
                "context_before": before[0][-600:] if before else "",
                "context_after": after[0][:600] if after else "",
                "units": [dict(unit) for unit in source_units],
            })
            units.extend(source_units)
        template = {
            "batch_id": batch_id, "edition": edition, "request_hash": "",
            "method": "REPLACE WITH TOOL/MODEL OR HUMAN TRANSLATOR",
            "translations": [{"id": u["id"], "source_hash": u["source_hash"], "en": ""} for u in units],
        }
        request = {
            "format_version": 1, "batch_id": batch_id, "edition": edition,
            "segmentation_version": db.execute("SELECT segmentation_version FROM editions WHERE id=?", (edition,)).fetchone()[0],
            "segmentation_review_required": True, "instructions": INSTRUCTIONS,
            "source_characters": size, "paragraphs": paragraphs,
        }
        request_hash = digest(request)
        template["request_hash"] = request_hash
        request["request_hash"] = request_hash
        request["response_template"] = template
        db.execute("INSERT INTO batches VALUES (?,?,?,?,?,?,?,?)", (batch_id, edition, "queued", canonical(request), request_hash, None, None, now()))
        for index, unit in enumerate(units):
            db.execute("INSERT INTO batch_units VALUES (?,?,?,?)", (batch_id, edition, unit["id"], index))
            db.execute("UPDATE work SET status='queued',batch_id=? WHERE edition=? AND unit_id=?", (batch_id, edition, unit["id"]))
    return request


def queued_batch(db, batch_id):
    batch = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if batch is None:
        raise WorkflowError("Unknown batch ID.")
    if batch["edition"] != active_edition(db):
        raise WorkflowError("This batch belongs to an inactive source edition.")
    if batch["status"] != "queued":
        raise WorkflowError(f'This batch is {batch["status"]}, not queued.')
    return batch


def receive(db, response):
    with transaction(db):
        if not isinstance(response, dict) or not isinstance(response.get("batch_id"), str):
            raise WorkflowError("A response must be an object with a batch_id.")
        batch = queued_batch(db, response["batch_id"])
        if response.get("edition") != batch["edition"] or response.get("request_hash") != batch["request_hash"]:
            raise WorkflowError("Response edition or request hash does not match the reserved batch.")
        method = response.get("method")
        if not isinstance(method, str) or not method.strip() or method.startswith("REPLACE WITH"):
            raise WorkflowError("Record the translation method/tool/model in method.")
        translations = response.get("translations")
        expected = db.execute(
            "SELECT b.unit_id,u.source_hash FROM batch_units b JOIN units u ON u.edition=b.edition AND u.id=b.unit_id WHERE b.batch_id=? ORDER BY b.ordinal",
            (batch["id"],),
        ).fetchall()
        if not isinstance(translations, list) or len(translations) != len(expected):
            raise WorkflowError("Response must cover exactly every requested unit.")
        for value, unit in zip(translations, expected):
            if (
                not isinstance(value, dict) or value.get("id") != unit["unit_id"] or value.get("source_hash") != unit["source_hash"]
                or not isinstance(value.get("en"), str) or not value["en"].strip()
            ):
                raise WorkflowError("Missing, duplicate, reordered, empty, or source-mismatched translation.")
        for value, unit in zip(translations, expected):
            cursor = db.execute(
                "INSERT INTO attempts (edition,unit_id,batch_id,source_hash,en,status,method,created_at) VALUES (?,?,?,?,?,'drafted',?,?)",
                (batch["edition"], unit["unit_id"], batch["id"], unit["source_hash"], value["en"].strip(), method.strip(), now()),
            )
            db.execute("UPDATE work SET status='drafted',attempt_id=? WHERE edition=? AND unit_id=?", (cursor.lastrowid, batch["edition"], unit["unit_id"]))
        db.execute("UPDATE batches SET status='completed',response_json=? WHERE id=?", (canonical(response), batch["id"]))
    return {"batch_id": batch["id"], "drafted": len(expected)}


def fail_batch(db, batch_id, error):
    if not error.strip():
        raise WorkflowError("A failure needs an explicit reason.")
    with transaction(db):
        batch = queued_batch(db, batch_id)
        units = db.execute("SELECT u.* FROM batch_units b JOIN units u ON u.edition=b.edition AND u.id=b.unit_id WHERE b.batch_id=?", (batch_id,)).fetchall()
        for unit in units:
            cursor = db.execute(
                "INSERT INTO attempts (edition,unit_id,batch_id,source_hash,status,method,error,created_at) VALUES (?,?,?,?,'failed','file-batch',?,?)",
                (batch["edition"], unit["id"], batch_id, unit["source_hash"], error, now()),
            )
            db.execute("UPDATE work SET status='failed',attempt_id=? WHERE edition=? AND unit_id=?", (cursor.lastrowid, batch["edition"], unit["id"]))
        db.execute("UPDATE batches SET status='failed',error=? WHERE id=?", (error, batch_id))


def review(db, batch_id, note):
    if not note.strip():
        raise WorkflowError("Review needs a note describing the check performed.")
    with transaction(db):
        edition = active_edition(db)
        if batch_id == "seed":
            rows = db.execute("SELECT a.id,a.unit_id FROM work w JOIN attempts a ON a.id=w.attempt_id WHERE w.edition=? AND w.status='drafted' AND a.method='existing-demo'", (edition,)).fetchall()
        else:
            batch = db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
            if not batch or batch["edition"] != edition or batch["status"] != "completed":
                raise WorkflowError("Review requires a completed batch from the active edition.")
            rows = db.execute("SELECT a.id,a.unit_id FROM work w JOIN attempts a ON a.id=w.attempt_id WHERE w.edition=? AND w.status='drafted' AND a.batch_id=?", (edition, batch_id)).fetchall()
        if not rows:
            raise WorkflowError("No current drafts in that batch are available for review.")
        for row in rows:
            db.execute("UPDATE attempts SET status='reviewed',review_note=? WHERE id=?", (note, row["id"]))
            db.execute("UPDATE work SET status='reviewed' WHERE edition=? AND unit_id=?", (edition, row["unit_id"]))
    return {"reviewed": len(rows)}


def revise(db, paragraph_id, reason, allow_reviewed=False):
    if not reason.strip():
        raise WorkflowError("Revision needs a reason.")
    with transaction(db):
        edition = active_edition(db)
        rows = db.execute("SELECT w.status,w.unit_id FROM work w JOIN units u ON u.edition=w.edition AND u.id=w.unit_id WHERE w.edition=? AND u.paragraph_id=?", (edition, paragraph_id)).fetchall()
        if not rows or any(row["status"] == "queued" for row in rows):
            raise WorkflowError("Unknown paragraph or an existing batch still reserves it.")
        if any(row["status"] == "reviewed" for row in rows) and not allow_reviewed:
            raise WorkflowError("This paragraph has reviewed work. Use --allow-reviewed explicitly to revise it.")
        db.execute("INSERT INTO events (edition,paragraph_id,reason,created_at) VALUES (?,?,?,?)", (edition, paragraph_id, reason, now()))
        for row in rows:
            db.execute("UPDATE work SET status='pending',batch_id=NULL WHERE edition=? AND unit_id=?", (edition, row["unit_id"]))


def status(db):
    edition = active_edition(db)
    counts = dict(db.execute("SELECT status,count(*) FROM work WHERE edition=? GROUP BY status", (edition,)))
    batches = [dict(row) for row in db.execute("SELECT id,status,error FROM batches WHERE edition=? AND status!='completed' ORDER BY created_at", (edition,))]
    return {"edition": edition, "units": counts, "open_or_failed_batches": batches}


def export_book(db, include_drafts=False):
    with transaction(db):
        edition = active_edition(db)
        metadata = dict(db.execute("SELECT * FROM editions WHERE id=?", (edition,)).fetchone())
        initial = db.execute("SELECT value FROM settings WHERE key='initial_edition'").fetchone()[0]
        chapters = []
        for chapter in db.execute("SELECT * FROM chapters WHERE edition=? ORDER BY ordinal", (edition,)).fetchall():
            paragraphs = []
            for p in db.execute("SELECT * FROM paragraphs WHERE edition=? AND chapter_id=? ORDER BY ordinal", (edition, chapter["id"])).fetchall():
                units = db.execute(
                    """SELECT u.*,w.status AS work_status,a.source_hash AS attempt_hash,a.status AS attempt_status,a.en
                    FROM units u JOIN work w ON w.edition=u.edition AND w.unit_id=u.id
                    LEFT JOIN attempts a ON a.id=w.attempt_id
                    WHERE u.edition=? AND u.paragraph_id=? ORDER BY u.ordinal""",
                    (edition, p["id"]),
                ).fetchall()
                sentences = []
                for unit in units:
                    publish = unit["work_status"] == "reviewed" or (include_drafts and unit["work_status"] == "drafted")
                    if publish and (unit["attempt_hash"] != unit["source_hash"] or unit["attempt_status"] != unit["work_status"] or not unit["en"]):
                        raise WorkflowError(f'Invalid translation provenance for {unit["id"]}.')
                    sentences.append({"id": unit["id"], "fr": unit["fr"], "en": unit["en"] if publish else None})
                if " ".join(s["fr"] for s in sentences) != p["fr"]:
                    raise WorkflowError(f'Source reconstruction failed at {p["id"]}.')
                paragraphs.append({"id": p["id"], "sentences": sentences})
            chapters.append({"id": chapter["id"], "label": chapter["label"], "title": chapter["title"], "paragraphs": paragraphs})
    return {
        "format_version": 1, "source_version": edition, "source_hash": metadata["source_hash"],
        "extractor_version": metadata["extractor_version"], "segmentation_version": metadata["segmentation_version"],
        "legacy_bookmarks_compatible": edition == initial,
        "translation_policy": "drafts-included" if include_drafts else "reviewed-only",
        "chapters": chapters,
    }


def parse_json(text, strict=True):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise WorkflowError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    return json.loads(text, object_pairs_hook=unique_keys, strict=strict)


def export_chapters(book, directory):
    release = digest(book)
    chapters = []
    for chapter in book["chapters"]:
        units = [unit for paragraph in chapter["paragraphs"] for unit in paragraph["sentences"]]
        url = f"chapters/{release}/{chapter['id']}.json"
        write_json(directory / url, {
            "format_version": 1, "source_version": book["source_version"],
            "release": release, "chapter": chapter,
        }, compact=True)
        chapters.append({
            "id": chapter["id"], "label": chapter["label"], "title": chapter["title"],
            "url": url, "paragraph_count": len(chapter["paragraphs"]),
            "unit_count": len(units), "translated_count": sum(unit["en"] is not None for unit in units),
        })
    manifest = {key: value for key, value in book.items() if key != "chapters"}
    manifest.update({"release": release, "chapters": chapters})
    write_json(directory / "manifest.json", manifest, replace=True, compact=True)
    return manifest


def read_json(path):
    return parse_json(path.read_text(encoding="utf-8"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Import a frozen French edition; repeated runs preserve progress.")
    init.add_argument("--source", type=Path, default=PUBLIC / "les_trois_mousquetaires.html")
    init.add_argument("--seed", type=Path, default=PUBLIC / "data/demo.json")
    init.add_argument("--new-version", action="store_true")
    commands.add_parser("status", help="Show unit progress and recoverable batch IDs.")
    batch = commands.add_parser("batch", help="Reserve pending paragraphs or re-export a queued request.")
    batch.add_argument("--chapter")
    batch.add_argument("--paragraph", help="Reserve just this paragraph, for example after an explicit revision.")
    batch.add_argument("--paragraphs", type=int, default=3)
    batch.add_argument("--max-chars", type=int, default=6000, help="French source characters only; excludes instructions/context.")
    batch.add_argument("--retry-failed", action="store_true")
    batch.add_argument("--resume", help="Re-export this queued batch without reserving more work.")
    batch.add_argument("--out", type=Path)
    receive_parser = commands.add_parser("receive", help="Validate and atomically accept a response as drafts.")
    receive_parser.add_argument("response", type=Path)
    review_parser = commands.add_parser("review", help="Mark current drafts reviewed; use seed for the initial sample.")
    review_parser.add_argument("batch_id")
    review_parser.add_argument("--note", required=True)
    fail = commands.add_parser("fail", help="Record a batch failure; retries require batch --retry-failed.")
    fail.add_argument("batch_id")
    fail.add_argument("--error", required=True)
    revise_parser = commands.add_parser("revise", help="Explicitly requeue a paragraph while preserving attempt history.")
    revise_parser.add_argument("paragraph_id")
    revise_parser.add_argument("--reason", required=True)
    revise_parser.add_argument("--allow-reviewed", action="store_true")
    export = commands.add_parser("export", help="Atomically publish validated static content, reviewed-only by default.")
    export.add_argument("--out", type=Path, default=PUBLIC / "data/book.json")
    export.add_argument("--include-drafts", action="store_true")
    export.add_argument("--chapters-dir", type=Path, help="Also publish a manifest and immutable chapter files here.")
    args = parser.parse_args(argv)
    db = None
    try:
        db = connect(args.db.resolve(), create=args.command == "init")
        if args.command == "init":
            result = initialize(db, args.source, read_json(args.seed), args.new_version)
        elif args.command == "status":
            result = status(db)
        elif args.command == "batch":
            if args.out:
                private_path(args.out)
            if args.resume:
                request = json.loads(queued_batch(db, args.resume)["request_json"])
            else:
                request = batch_request(db, args.chapter, args.paragraphs, args.max_chars, args.retry_failed, args.paragraph)
            if request is None:
                result = {"message": "No eligible pending paragraphs. Check status for reserved or failed work."}
            else:
                output = args.out or args.db.parent / "requests" / f'{request["batch_id"]}.json'
                private_path(output)
                write_json(output, request)
                result = {"batch_id": request["batch_id"], "request": str(output), "source_characters": request["source_characters"]}
        elif args.command == "receive":
            result = receive(db, read_json(args.response))
        elif args.command == "review":
            result = review(db, args.batch_id, args.note)
        elif args.command == "fail":
            fail_batch(db, args.batch_id, args.error)
            result = {"failed": args.batch_id}
        elif args.command == "revise":
            revise(db, args.paragraph_id, args.reason, args.allow_reviewed)
            result = {"requeued": args.paragraph_id}
        else:
            if args.out.suffix != ".json" or args.out.resolve() == args.db.resolve():
                raise WorkflowError("Static exports must be .json files distinct from the ledger.")
            book = export_book(db, args.include_drafts)
            write_json(args.out, book, replace=True)
            if args.chapters_dir:
                export_chapters(book, args.chapters_dir)
            result = {"export": str(args.out), "edition": book["source_version"], "policy": book["translation_policy"]}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (WorkflowError, OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        print(f"Translation workflow error: {error}", file=sys.stderr)
        return 1
    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    sys.exit(main())
