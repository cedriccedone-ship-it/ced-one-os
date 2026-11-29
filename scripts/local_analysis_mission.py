"""Submit one bounded XAUUSD mission through the official Mission Control entrypoint.

No analysis is allowed unless the host explicitly supplies --allow-analysis.
History/read register no capabilities and prohibit archive recovery writes.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, is_dataclass
from datetime import datetime
from enum import Enum
import json
from pathlib import Path
import sqlite3
import sys

from ced_one.core.application import CoreMissionControlService
from ced_one.business_divisions.trading.analysis_mission import create_analysis_service, analysis_policy
from ced_one.memory.mission_store import SQLiteMissionArchive, ArchiveError, ArchiveIOError


class _ReadOnlyArchive(SQLiteMissionArchive):
    """Use native integrity checks while refusing the optional recovery write."""
    def _connect(self, mode):
        if mode != "ro":
            raise ArchiveIOError()
        return super()._connect("ro")

    def save(self, *args, **kwargs):
        raise ArchiveIOError()


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Submit exactly one bounded analysis mission")
    run.add_argument("--archive", required=True, help="Explicit SQLite archive path; parent directory must exist")
    run.add_argument("--intake", required=True, help="Strict mission intake JSON object")
    run.add_argument("--histories", required=True, help="JSON mapping of primary timeframes to raw OHLC lists")
    run.add_argument("--profiles", required=True, help="JSON list of one or two explicit native Strategy #1 profiles")
    run.add_argument("--allow-analysis", action="store_true", help="Host opt-in to the existing read-only analysis policy")
    run.add_argument("--supplemental-timeframe", action="append", choices=("D1", "M30"), default=[],
                     help="Explicitly allow supplied supplemental context; repeat for the second timeframe")
    run.add_argument("--previous-mission-id", help="Exact earlier Core mission ID; requires --previous-record-sha256")
    run.add_argument("--previous-record-sha256", help="Expected earlier archive record SHA256; requires --previous-mission-id")
    history = commands.add_parser("history", help="Read bounded historical mission summaries without execution")
    history.add_argument("--archive", required=True)
    history.add_argument("--source-id", help="Exact data_source.id filter")
    history.add_argument("--limit", type=int, default=10, help="Maximum results, 1..50; searches the latest 200 Core records")
    read = commands.add_parser("read", help="Read one original Core mission without execution")
    read.add_argument("--archive", required=True)
    read.add_argument("--mission-id", required=True)
    return parser


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key: " + key)
        result[key] = value
    return result


def _finite(value):
    raise ValueError("Non-finite JSON value: " + value)


def _load(path, *, maximum_bytes):
    with Path(path).expanduser().open("rb") as source:
        text = source.read(maximum_bytes + 1)
    if len(text) > maximum_bytes:
        raise ValueError(f"JSON input exceeds its {maximum_bytes}-byte bound.")
    return json.loads(text.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_finite)


def _json_default(value):
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError("Unsupported output type: " + type(value).__name__)


def _emit(value, *, stream=None):
    print(json.dumps(value, default=_json_default, sort_keys=True, indent=2, allow_nan=False), file=stream)


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run" and bool(args.previous_mission_id) != bool(args.previous_record_sha256):
        parser.error("--previous-mission-id and --previous-record-sha256 must be supplied together")
    try:
        path = Path(args.archive).expanduser().absolute()
        if args.command != "run":
            # No workflow, division resolver, allow policy or executor is registered.
            service = CoreMissionControlService(workflow=None, archive=_ReadOnlyArchive(path))
            if args.command == "history":
                _emit(service.find_missions(source_id=args.source_id, limit=args.limit))
            else:
                _emit(service.read_mission(args.mission_id))
            return 0
        intake = _load(args.intake, maximum_bytes=65_536)
        profiles = _load(args.profiles, maximum_bytes=65_536)
        histories = _load(args.histories, maximum_bytes=8 * 1024 * 1024)
        service = create_analysis_service(
            profiles=profiles, archive=SQLiteMissionArchive(path),
            policy=analysis_policy() if args.allow_analysis else None,
            supplemental_timeframes=tuple(args.supplemental_timeframe),
        )
        previous = (dict(mission_id=args.previous_mission_id, record_sha256=args.previous_record_sha256)
                    if args.previous_mission_id else None)
        result = service.handle_mission(intake, timeframe_histories=histories, previous=previous)
        response = {"mission_id": result.request_id, "result": result}
        if result.metadata.get("archive", {}).get("status") == "stored":
            response["record_sha256"] = service.read_mission(result.request_id).record_sha256
        _emit(response)
        return 0 if result.success else 1
    except (ArchiveError, OSError, ValueError, TypeError, sqlite3.Error) as exc:
        _emit({"status": "ERROR", "error_type": type(exc).__name__,
               "error": str(exc)[:500]}, stream=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
