"""SQLite history storage for tested boards, runs, and stage results.

Standard library only (sqlite3, csv, json). One connection is opened and closed per operation
so both the background monitor thread and HTTP request threads can use the database safely.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
VALID_VERDICTS = ("PASS", "FAIL", "INCOMPLETE")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS boards (
    id INTEGER PRIMARY KEY,
    board_uid TEXT UNIQUE NOT NULL,
    variant TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    board_id INTEGER REFERENCES boards(id),
    variant TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('PASS', 'FAIL', 'INCOMPLETE')),
    reason TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '',
    started_at TEXT,
    finished_at TEXT NOT NULL,
    source_file TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS stage_results (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    stage TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('PASS', 'FAIL', 'NOT_RUN')),
    problem TEXT NOT NULL DEFAULT '',
    seen TEXT,
    picture TEXT
);

CREATE INDEX IF NOT EXISTS idx_runs_board_id ON runs(board_id);
CREATE INDEX IF NOT EXISTS idx_stage_results_run_id ON stage_results(run_id);

CREATE VIEW IF NOT EXISTS board_summary AS
SELECT
    b.id,
    b.board_uid,
    COALESCE(
        NULLIF(b.variant, ''),
        (SELECT r.variant FROM runs r WHERE r.board_id = b.id
         ORDER BY r.finished_at DESC, r.id DESC LIMIT 1),
        ''
    ) AS variant,
    (SELECT COUNT(*) FROM runs r WHERE r.board_id = b.id) AS test_count,
    COALESCE(
        (SELECT r.verdict FROM runs r WHERE r.board_id = b.id
         ORDER BY r.finished_at DESC, r.id DESC LIMIT 1),
        'NOT TESTED'
    ) AS latest_verdict,
    (SELECT r.finished_at FROM runs r WHERE r.board_id = b.id
     ORDER BY r.finished_at DESC, r.id DESC LIMIT 1) AS last_tested_at,
    b.created_at,
    b.notes
FROM boards b;
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def normalize_board_uid(raw: str) -> str:
    """Trim, collapse whitespace, uppercase, and cap a board ID at 40 characters."""
    return " ".join(raw.split()).upper()[:40].strip()


def csv_safe(value: Any) -> str:
    """Guard spreadsheet cells against formula injection (=, +, -, @)."""
    text = "" if value is None else str(value)
    if text and (
        text[0] in ("=", "+", "-", "@", "\t", "\r")
        or text.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + text
    return text


def _like_pattern(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _extract_stages(
    run: dict[str, Any], stage_order: Sequence[str] | None = None
) -> list[dict[str, Any]]:
    """Normalise stage entries from both current and legacy run JSON formats."""
    raw_steps = run.get("steps")
    steps: dict[str, Any] = raw_steps if isinstance(raw_steps, dict) else {}
    raw_missing = run.get("missing_steps")
    missing: list[str] = [str(s) for s in raw_missing] if isinstance(raw_missing, list) else []

    names: list[str] = []
    for name in list(stage_order or []) + list(steps.keys()) + missing:
        if name not in names:
            names.append(name)

    rows: list[dict[str, Any]] = []
    for pos, stage in enumerate(names, start=1):
        entry = steps.get(stage)
        if not isinstance(entry, dict):
            rows.append({
                "position": pos,
                "stage": stage,
                "result": "NOT_RUN",
                "problem": "",
                "seen": None,
                "picture": None,
            })
            continue

        ok = bool(entry.get("ok"))
        result = "PASS" if ok else "FAIL"
        if isinstance(entry.get("results"), list):
            items = [x for x in entry["results"] if isinstance(x, dict)]
            problems = [
                str(p) for item in items for p in (item.get("problems") or []) if p
            ]
            failing = [item for item in items if not item.get("ok")]
            picture = next(
                (str(item["image"]) for item in failing if item.get("image")),
                None,
            ) or next(
                (str(item["image"]) for item in items if item.get("image")),
                None,
            )
            seen_val = next(
                (item.get("seen") for item in failing if item.get("seen") is not None),
                items[-1].get("seen") if items else None,
            )
        else:
            raw_problems = entry.get("problems") or []
            problems = [str(p) for p in raw_problems if p]
            picture = str(entry["image"]) if entry.get("image") else None
            seen_val = entry.get("seen")

        rows.append({
            "position": pos,
            "stage": stage,
            "result": result,
            "problem": "; ".join(problems),
            "seen": json.dumps(seen_val) if seen_val is not None else None,
            "picture": picture,
        })
    return rows


class HistoryDB:
    """SQLite store for PCB test history."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.init()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _ensure_board(
        self, conn: sqlite3.Connection, uid: str, variant: str = "", created_at: str | None = None
    ) -> int:
        norm = normalize_board_uid(uid)
        if not norm:
            raise ValueError("board_uid cannot be empty")
        conn.execute(
            "INSERT OR IGNORE INTO boards(board_uid, variant, created_at) VALUES (?, ?, ?)",
            (norm, variant, created_at or _now()),
        )
        if variant:
            conn.execute(
                "UPDATE boards SET variant = ? WHERE board_uid = ? AND variant = ''",
                (variant, norm),
            )
        row = conn.execute("SELECT id FROM boards WHERE board_uid = ?", (norm,)).fetchone()
        assert row is not None
        return int(row["id"])

    def register_boards(
        self, raw_ids: Sequence[str], variant: str = "", notes: str = ""
    ) -> dict[str, Any]:
        """Pre-register board IDs. Existing IDs are left untouched."""
        added: list[str] = []
        existing: list[str] = []
        ignored = 0
        seen_batch: set[str] = set()
        now = _now()

        with self._connect() as conn:
            for raw in raw_ids:
                uid = normalize_board_uid(str(raw))
                if not uid:
                    ignored += 1
                    continue
                if uid in seen_batch:
                    existing.append(uid)
                    continue
                seen_batch.add(uid)
                cur = conn.execute(
                    "INSERT OR IGNORE INTO boards(board_uid, variant, created_at, notes) "
                    "VALUES (?, ?, ?, ?)",
                    (uid, variant, now, notes),
                )
                if cur.rowcount == 1:
                    added.append(uid)
                else:
                    existing.append(uid)
        return {"added": added, "existing": existing, "ignored": ignored}

    def record_run(
        self,
        run: dict[str, Any],
        *,
        stage_order: Sequence[str] | None = None,
        source_file: str | None = None,
        operator: str = "",
    ) -> int | None:
        """Insert a run and its stage results. Returns run id, or None if source_file exists."""
        verdict = str(run.get("verdict") or "").upper()
        if verdict not in VALID_VERDICTS:
            raise ValueError(f"invalid verdict: {verdict!r}")

        src_raw = source_file if source_file is not None else run.get("file")
        src = str(src_raw) if src_raw else None
        uid = normalize_board_uid(str(run.get("serial") or ""))
        variant = str(run.get("variant") or "")
        reason = str(run.get("reason") or "")
        op = operator or str(run.get("operator") or "")
        started_at = str(run["started"]) if run.get("started") else None
        finished_at = str(run.get("finished") or _now())
        stages = _extract_stages(run, stage_order)

        with self._connect() as conn:
            if src is not None:
                found = conn.execute(
                    "SELECT id FROM runs WHERE source_file = ?", (src,)
                ).fetchone()
                if found is not None:
                    return None

            board_id = (
                self._ensure_board(conn, uid, variant=variant, created_at=finished_at)
                if uid
                else None
            )
            cur = conn.execute(
                "INSERT INTO runs("
                "board_id, variant, verdict, reason, operator, started_at, finished_at, source_file"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (board_id, variant, verdict, reason, op, started_at, finished_at, src),
            )
            assert cur.lastrowid is not None
            run_id = int(cur.lastrowid)
            conn.executemany(
                "INSERT INTO stage_results("
                "run_id, position, stage, result, problem, seen, picture"
                ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        run_id,
                        s["position"],
                        s["stage"],
                        s["result"],
                        s["problem"],
                        s["seen"],
                        s["picture"],
                    )
                    for s in stages
                ],
            )
            return run_id

    def attach_board(self, run_id: int, raw_uid: str, variant: str = "") -> bool:
        """Attach a board ID to a run only if that run currently has no board_id."""
        uid = normalize_board_uid(raw_uid)
        if not uid:
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, board_id, variant, finished_at FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if row is None or row["board_id"] is not None:
                return False
            board_id = self._ensure_board(
                conn,
                uid,
                variant=variant or str(row["variant"] or ""),
                created_at=str(row["finished_at"] or _now()),
            )
            cur = conn.execute(
                "UPDATE runs SET board_id = ? WHERE id = ? AND board_id IS NULL",
                (board_id, run_id),
            )
            return cur.rowcount == 1

    def list_boards(self, board: str = "") -> list[dict[str, Any]]:
        """List boards with their test count and latest verdict from board_summary."""
        norm = normalize_board_uid(board)
        with self._connect() as conn:
            if norm:
                rows = conn.execute(
                    "SELECT id, board_uid, variant, test_count, latest_verdict, "
                    "last_tested_at, created_at, notes "
                    "FROM board_summary "
                    "WHERE board_uid LIKE ? ESCAPE '\\' "
                    "ORDER BY (last_tested_at IS NULL), last_tested_at DESC, board_uid ASC",
                    (_like_pattern(norm),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, board_uid, variant, test_count, latest_verdict, "
                    "last_tested_at, created_at, notes "
                    "FROM board_summary "
                    "ORDER BY (last_tested_at IS NULL), last_tested_at DESC, board_uid ASC"
                ).fetchall()
        return [dict(r) for r in rows]

    def list_runs(
        self, *, board: str = "", verdict: str = "", limit: int = 200
    ) -> list[dict[str, Any]]:
        """List runs newest first, optionally filtered by board ID substring and verdict."""
        clauses: list[str] = []
        params: list[Any] = []
        norm_board = normalize_board_uid(board)
        if norm_board:
            clauses.append("b.board_uid LIKE ? ESCAPE '\\'")
            params.append(_like_pattern(norm_board))
        norm_verdict = verdict.strip().upper()
        if norm_verdict:
            clauses.append("r.verdict = ?")
            params.append(norm_verdict)

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT r.id, b.board_uid, r.variant, r.verdict, r.reason, r.operator, "
            "r.started_at, r.finished_at, r.source_file "
            "FROM runs r "
            "LEFT JOIN boards b ON b.id = r.board_id "
            f"{where} "
            "ORDER BY r.finished_at DESC, r.id DESC "
            "LIMIT ?"
        )
        params.append(max(1, min(int(limit), 100000)))

        with self._connect() as conn:
            run_rows = conn.execute(sql, params).fetchall()
            if not run_rows:
                return []
            ids = [int(r["id"]) for r in run_rows]
            placeholders = ",".join("?" for _ in ids)
            stage_rows = conn.execute(
                f"SELECT run_id, stage, result, problem FROM stage_results "
                f"WHERE run_id IN ({placeholders}) ORDER BY position ASC",
                ids,
            ).fetchall()

        by_run: dict[int, list[sqlite3.Row]] = {rid: [] for rid in ids}
        for sr in stage_rows:
            by_run[int(sr["run_id"])].append(sr)

        out: list[dict[str, Any]] = []
        for r in run_rows:
            rid = int(r["id"])
            stages = by_run[rid]
            passed = sum(1 for s in stages if s["result"] == "PASS")
            failed_stages = [str(s["stage"]) for s in stages if s["result"] == "FAIL"]
            fault_parts = [
                f"{s['stage']}: {s['problem']}" if s["problem"] else str(s["stage"])
                for s in stages
                if s["result"] == "FAIL"
            ]
            fault = "; ".join(fault_parts)
            if not fault and r["verdict"] == "INCOMPLETE":
                fault = str(r["reason"] or "incomplete")
            out.append({
                "id": rid,
                "board_uid": r["board_uid"],
                "variant": r["variant"],
                "verdict": r["verdict"],
                "reason": r["reason"],
                "operator": r["operator"],
                "started_at": r["started_at"],
                "finished_at": r["finished_at"],
                "source_file": r["source_file"],
                "passed": passed,
                "total": len(stages),
                "failed_stages": failed_stages,
                "fault": fault,
            })
        return out

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        """Return a single run and all its stage results, or None if not found."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT r.id, b.board_uid, r.variant, r.verdict, r.reason, r.operator, "
                "r.started_at, r.finished_at, r.source_file "
                "FROM runs r LEFT JOIN boards b ON b.id = r.board_id "
                "WHERE r.id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                return None
            stage_rows = conn.execute(
                "SELECT id, position, stage, result, problem, seen, picture "
                "FROM stage_results WHERE run_id = ? ORDER BY position ASC",
                (run_id,),
            ).fetchall()

        stages: list[dict[str, Any]] = []
        for sr in stage_rows:
            seen_raw = sr["seen"]
            seen_parsed: Any = None
            if seen_raw is not None:
                try:
                    seen_parsed = json.loads(seen_raw)
                except ValueError:
                    seen_parsed = seen_raw
            stages.append({
                "id": int(sr["id"]),
                "position": int(sr["position"]),
                "stage": sr["stage"],
                "result": sr["result"],
                "problem": sr["problem"],
                "seen": seen_parsed,
                "picture": sr["picture"],
            })

        data = dict(row)
        data["passed"] = sum(1 for s in stages if s["result"] == "PASS")
        data["total"] = len(stages)
        data["stages"] = stages
        return data

    def export_csv(self, *, board: str = "", verdict: str = "") -> str:
        """Export runs as CSV with spreadsheet formula injection protection."""
        runs = self.list_runs(board=board, verdict=verdict, limit=100000)
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow([
            "run_id",
            "board_uid",
            "variant",
            "verdict",
            "started_at",
            "finished_at",
            "passed",
            "total",
            "failed_stages",
            "fault",
            "reason",
            "operator",
            "source_file",
        ])
        for r in runs:
            writer.writerow([
                csv_safe(r["id"]),
                csv_safe(r["board_uid"] or ""),
                csv_safe(r["variant"]),
                csv_safe(r["verdict"]),
                csv_safe(r["started_at"] or ""),
                csv_safe(r["finished_at"]),
                csv_safe(r["passed"]),
                csv_safe(r["total"]),
                csv_safe(", ".join(r["failed_stages"])),
                csv_safe(r["fault"]),
                csv_safe(r["reason"]),
                csv_safe(r["operator"]),
                csv_safe(r["source_file"] or ""),
            ])
        return buf.getvalue()

    def import_runs_dir(
        self, runs_dir: Path | str, stage_order: Sequence[str] | None = None
    ) -> dict[str, Any]:
        """Import every *.json run file in runs_dir; safe to run multiple times."""
        folder = Path(runs_dir)
        imported = 0
        skipped = 0
        errors: list[str] = []
        if not folder.is_dir():
            return {"imported": 0, "skipped": 0, "errors": [f"folder not found: {folder}"]}

        for path in sorted(folder.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise TypeError("JSON root must be an object")
                run_id = self.record_run(data, stage_order=stage_order, source_file=path.name)
                if run_id is None:
                    skipped += 1
                else:
                    imported += 1
            except (OSError, TypeError, ValueError, sqlite3.Error) as exc:
                errors.append(f"{path.name}: {exc}")
        return {"imported": imported, "skipped": skipped, "errors": errors}
