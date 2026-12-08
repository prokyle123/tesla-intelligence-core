import argparse
import base64
import hashlib
import json
import sqlite3
import time
from pathlib import Path

ROOT = Path.home() / ".local/share/ghost-genesis"
ROOT.mkdir(parents=True, exist_ok=True)

ARCHIVE = ROOT / "scientific-memory.sqlite3"
SOURCE = Path("/var/lib/ghost-research-lab-pi/edge.sqlite3")

def digest(data):
    return hashlib.sha256(data).hexdigest()

def encode_binary(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return {
            "__sqlite_type__": "BLOB",
            "encoding": "base64",
            "length": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "data": base64.b64encode(raw).decode("ascii")
        }
    raise TypeError(
        "Unsupported scientific data type: "
        + type(value).__name__
    )

def encode(value):
    return json.dumps(
        value, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
        default=encode_binary
    ).encode("utf-8")

def connect():
    db = sqlite3.connect(ARCHIVE, timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS evidence (
            kind TEXT NOT NULL,
            identity TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            payload BLOB NOT NULL,
            created_at REAL NOT NULL,
            PRIMARY KEY(kind, identity, sha256)
        );

        CREATE TRIGGER IF NOT EXISTS evidence_no_update
        BEFORE UPDATE ON evidence
        BEGIN
            SELECT RAISE(ABORT, 'Scientific evidence is append-only');
        END;

        CREATE TRIGGER IF NOT EXISTS evidence_no_delete
        BEFORE DELETE ON evidence
        BEGIN
            SELECT RAISE(ABORT, 'Scientific evidence is append-only');
        END;
    """)
    return db

def store(db, kind, identity, value):
    payload = encode(value)
    checksum = digest(payload)
    cursor = db.execute("""
        INSERT OR IGNORE INTO evidence
        VALUES (?, ?, ?, ?, ?)
    """, (
        kind, identity, checksum,
        payload, time.time()
    ))
    return cursor.rowcount

def import_qualification(db, folder):
    folder = Path(folder)
    files = {}

    for name in (
        "manifest.json",
        "receipts.json",
        "trace.txt",
        "verification-recovery.json"
    ):
        raw = (folder / name).read_bytes()
        files[name] = {
            "sha256": digest(raw),
            "base64": base64.b64encode(raw).decode("ascii")
        }

    verification = json.loads(
        (folder / "verification-recovery.json").read_text(
            encoding="utf-8-sig"
        )
    )

    record = {
        "mission": "GENESIS",
        "classification": "hardware_qualification",
        "numerical_verification":
            verification["all_backend_checks_passed"],
        "original_outcome_certification":
            verification["all_original_pi_cases_matched"],
        "full_scientific_certification":
            verification["full_scientific_certification"],
        "cases": verification["cases"],
        "predictions_per_backend":
            verification["predictions_per_backend"],
        "files": files
    }

    inserted = store(
        db,
        "qualification",
        files["manifest.json"]["sha256"],
        record
    )

    print("Qualification records added:", inserted)
    print("Numerical qualification:",
          record["numerical_verification"])
    print("Outcome certification:",
          record["original_outcome_certification"])

def capture(db):
    existing = {
        row[0] for row in db.execute("""
            SELECT DISTINCT identity FROM evidence
            WHERE kind='completed_study'
        """)
    }

    added = 0

    with sqlite3.connect(
        SOURCE.resolve().as_uri() + "?mode=ro",
        uri=True, timeout=5
    ) as source:

        source.row_factory = sqlite3.Row
        source.execute("PRAGMA query_only=ON")

        identities = source.execute("""
            SELECT j.id
            FROM jobs j
            JOIN edge_studies s ON s.id=j.id
            WHERE j.state='finished'
              AND json_extract(
                  s.spec,'$.model.protocol'
              )='intelligence-residual-v1'
            ORDER BY j.submitted
        """).fetchall()

        pending = [
            row["id"] for row in identities
            if row["id"] not in existing
        ]

        for identity in pending[:32]:
            row = source.execute("""
                SELECT j.id, j.state, j.submitted,
                       j.receipt, j.result,
                       s.spec, s.calibration
                FROM jobs j
                JOIN edge_studies s ON s.id=j.id
                WHERE j.id=? AND j.state='finished'
            """, (identity,)).fetchone()

            if row is not None:
                added += store(
                    db, "completed_study",
                    identity, dict(row)
                )

    print("New scientific studies archived:", added)

def capture_thermal_twin(db):
    """Persist local shadow experiment evidence under a distinct provenance kind."""
    source = SOURCE.with_name("archive.sqlite3")
    if not source.is_file():
        return 0
    existing = {row[0] for row in db.execute(
        "SELECT DISTINCT identity FROM evidence WHERE kind='thermal_twin_experiment_v1'")}
    added = 0
    from contextlib import closing
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True, timeout=2)) as research:
        table = research.execute("SELECT 1 FROM sqlite_master WHERE name='thermal_twin_experiments'").fetchone()
        if table:
            for identity, raw in research.execute(
                    "SELECT generation,report FROM thermal_twin_experiments ORDER BY recorded_at DESC LIMIT 64"):
                if identity in existing:
                    continue
                result = json.loads(raw)
                if result["generation"] != identity or result["production_eligible"] is not False:
                    raise ValueError("Invalid thermal twin research provenance")
                added += store(db, "thermal_twin_experiment_v1", identity, result)
    return added

def verify(db):
    count = 0

    for checksum, payload in db.execute("""
        SELECT sha256, payload FROM evidence
    """):
        if digest(payload) != checksum:
            raise RuntimeError("Evidence checksum mismatch")
        count += 1

    integrity = db.execute(
        "PRAGMA quick_check"
    ).fetchone()[0]

    if integrity != "ok":
        raise RuntimeError(integrity)

    print("Evidence hashes verified:", count)
    print("Database integrity:", integrity)

def status(db):
    print("\n===== GENESIS SCIENTIFIC MEMORY =====")

    for kind, count in db.execute("""
        SELECT kind, COUNT(*)
        FROM evidence GROUP BY kind
    """):
        print(kind + ":", count)

    print("Archive:", ARCHIVE)
    print("Production database: READ ONLY")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--import-evidence")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    with connect() as db:
        if args.import_evidence:
            import_qualification(
                db, args.import_evidence
            )

        capture(db)
        print("Thermal twin experiments archived:", capture_thermal_twin(db))

        if args.check:
            verify(db)

        status(db)

if __name__ == "__main__":
    main()
