"""Safe online SQLite backup CLI for DataInsight AI.

Uses Python's built-in ``sqlite3.Connection.backup()`` API so backups are
consistent even while the FastAPI application is actively serving traffic.
Never prints environment variables or secrets.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import sys

BACKEND_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE = BACKEND_DIR / "data" / "datainsight.db"
DEFAULT_DEST = BACKEND_DIR / "data" / "backups"
DEFAULT_KEEP = 7
BACKUP_PREFIX = "datainsight_backup_"
BACKUP_SUFFIX = ".db"


def build_backup_filename(now: datetime | None = None) -> str:
    timestamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{BACKUP_PREFIX}{timestamp}{BACKUP_SUFFIX}"


def prune_old_backups(dest_dir: Path, keep: int) -> list[Path]:
    """Delete the oldest backup files in ``dest_dir``, keeping ``keep`` newest."""
    backups = sorted(
        (
            p
            for p in dest_dir.glob(f"{BACKUP_PREFIX}*{BACKUP_SUFFIX}")
            if p.is_file()
        ),
        key=lambda p: p.name,
    )
    if len(backups) <= keep:
        return []

    to_delete = backups[: len(backups) - keep]
    deleted: list[Path] = []
    for old_backup in to_delete:
        old_backup.unlink()
        deleted.append(old_backup)
    return deleted


def backup_sqlite_db(source: Path, dest_dir: Path, keep: int) -> tuple[Path, list[Path]]:
    """Create a consistent SQLite backup and prune old backups."""
    if keep < 1:
        raise ValueError("--keep must be at least 1.")
    if not source.exists() or not source.is_file():
        raise FileNotFoundError(f"Source SQLite database not found: {source}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    target_path = dest_dir / build_backup_filename()
    temp_path = dest_dir / f".{target_path.name}.tmp"

    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        src_conn = sqlite3.connect(f"file:{source.resolve().as_posix()}?mode=ro", uri=True)
        dst_conn = sqlite3.connect(str(temp_path))
        src_conn.backup(dst_conn)
        dst_conn.commit()
    except Exception:
        if dst_conn is not None:
            dst_conn.close()
            dst_conn = None
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)
        raise
    finally:
        if dst_conn is not None:
            dst_conn.close()
        if src_conn is not None:
            src_conn.close()

    temp_path.replace(target_path)
    pruned = prune_old_backups(dest_dir, keep)
    return target_path, pruned


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create an online SQLite backup for DataInsight AI and prune old backups."
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_SOURCE,
        help=f"Path to source SQLite database (default: {DEFAULT_SOURCE})",
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=DEFAULT_DEST,
        help=f"Directory to write backup files (default: {DEFAULT_DEST})",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=DEFAULT_KEEP,
        help=f"Number of most recent backups to retain (default: {DEFAULT_KEEP})",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        backup_path, pruned = backup_sqlite_db(
            source=args.source,
            dest_dir=args.dest,
            keep=args.keep,
        )
    except (FileNotFoundError, ValueError, sqlite3.Error, OSError) as exc:
        print(f"ERROR: Backup failed: {exc}", file=sys.stderr)
        return 1

    size_bytes = backup_path.stat().st_size
    print(
        f"Backup created: {backup_path} ({size_bytes} bytes); "
        f"pruned {len(pruned)} old backup(s) (keep={args.keep})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
