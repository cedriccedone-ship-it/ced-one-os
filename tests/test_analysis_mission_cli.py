"""Tiny CLI/default-deny checks; no native factual or strategy analysis."""
import importlib.util
import json
from pathlib import Path
import sqlite3

import pytest

from ced_one.business_divisions.trading import analysis_mission as product
from ced_one.business_divisions.trading import xauusd_causal_liquidity_reversal as native
from ced_one.memory.mission_store import ArchiveIOError
from tests.test_analysis_mission import inputs


@pytest.fixture(scope="module")
def cli():
    path = Path(__file__).parents[1] / "scripts" / "local_analysis_mission.py"
    spec = importlib.util.spec_from_file_location("bounded_analysis_cli_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def forbid_native_analysis(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("CLI checks must never invoke native analysis")
    monkeypatch.setattr(product.native_execution, "execute_factual_market_context_composition", forbidden)
    monkeypatch.setattr(native.XAUUSD_CAUSAL_LIQUIDITY_REVERSAL, "analyze", forbidden)
    monkeypatch.setattr(native.XAUUSD_CAUSAL_LIQUIDITY_REVERSAL, "analyze_with_diagnostics", forbidden)


@pytest.fixture
def files(tmp_path):
    intake, histories, profiles = inputs()
    paths = {}
    for name, value in (("intake", intake), ("histories", histories), ("profiles", profiles)):
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps(value))
        paths[name] = path
    paths["archive"] = tmp_path / "missions.sqlite3"
    return paths


def arguments(files):
    return ["run", "--archive", str(files["archive"]),
            "--intake", str(files["intake"]), "--histories", str(files["histories"]),
            "--profiles", str(files["profiles"])]


def reject(cli, files, capsys):
    assert cli.main(arguments(files)) == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    response = json.loads(captured.out)
    result = response["result"]
    assert result["success"] is False
    assert result["metadata"]["execution_performed"] is False
    assert result["metadata"]["archive"]["status"] == "stored"
    assert len(result["result_payload"]["child_missions"]) == 1
    assert result["result_payload"]["child_missions"][0]["execution_performed"] is False
    assert len(response["record_sha256"]) == 64
    return response


def test_cli_defaults_to_deny_and_preserves_input_files(cli, files, capsys):
    before = {key: path.read_bytes() for key, path in files.items() if key != "archive"}
    reject(cli, files, capsys)
    assert before == {key: files[key].read_bytes() for key in before}


def test_read_and_history_retrieve_rejection_without_archive_changes(cli, files, capsys):
    response = reject(cli, files, capsys)
    directory = files["archive"].parent
    before = {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}
    assert cli.main(["history", "--archive", str(files["archive"]), "--source-id", "synthetic"]) == 0
    history = json.loads(capsys.readouterr().out)
    assert len(history) == 1
    assert history[0]["selection"] == {
        "mission_id": response["mission_id"], "record_sha256": response["record_sha256"]}
    assert history[0]["current_validity"] == "NOT_ESTABLISHED"
    assert cli.main(["read", "--archive", str(files["archive"]), "--mission-id", response["mission_id"]]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["record_sha256"] == response["record_sha256"]
    assert record["result"] == response["result"]
    assert before == {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}


def test_read_only_archive_refuses_recovery_and_save(cli, tmp_path, monkeypatch):
    path = tmp_path / "never-created.sqlite3"
    archive = cli._ReadOnlyArchive(path)
    read = archive._get_existing
    calls = []

    def needs_recovery(mission_id, *, recover=False):
        calls.append(recover)
        if not recover:
            error = sqlite3.OperationalError("read requires recovery")
            error.sqlite_errorcode = sqlite3.SQLITE_READONLY_ROLLBACK
            raise error
        return read(mission_id, recover=True)

    monkeypatch.setattr(archive, "_get_existing", needs_recovery)
    with pytest.raises(ArchiveIOError):
        archive.get("mission_example")
    assert calls == [False, True]
    with pytest.raises(ArchiveIOError):
        archive.save(None, None, None)
    assert not path.exists()


@pytest.mark.parametrize("text,fragment", [
    ('{"user_goal":"a","user_goal":"b"}', "Duplicate JSON key"),
    ('{"value":NaN}', "Non-finite JSON value"),
    (" " * 65_537, "exceeds"),
])
def test_bad_json_is_rejected_before_service_creation(cli, files, capsys, monkeypatch, text, fragment):
    files["intake"].write_text(text)
    def forbidden(*args, **kwargs):
        raise AssertionError("Invalid JSON reached service construction")
    monkeypatch.setattr(cli, "create_analysis_service", forbidden)
    assert cli.main(arguments(files)) == 2
    error = json.loads(capsys.readouterr().err)
    assert fragment in error["error"]
    assert not files["archive"].exists()


@pytest.mark.parametrize("option,value", [
    ("--previous-mission-id", "mission_example"), ("--previous-record-sha256", "0" * 64),
])
def test_previous_selection_requires_both_exact_fields(cli, files, capsys, option, value):
    with pytest.raises(SystemExit) as raised:
        cli.main(arguments(files) + [option, value])
    assert raised.value.code == 2
    assert "must be supplied together" in capsys.readouterr().err
    assert not files["archive"].exists()


def test_history_of_missing_archive_does_not_create_storage(cli, tmp_path, capsys):
    path = tmp_path / "absent.sqlite3"
    assert cli.main(["history", "--archive", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert not path.exists()
