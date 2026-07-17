from __future__ import annotations

import json
import sqlite3
import tarfile
from pathlib import Path

from app.storage import WorkspaceStore


def test_legacy_database_is_migrated_without_losing_workspace(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    database = data_dir / "workspaces.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("""
            CREATE TABLE workspaces (
                id TEXT PRIMARY KEY, mode TEXT NOT NULL, filename TEXT NOT NULL,
                file_path TEXT NOT NULL, mapping_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL, updated_at REAL NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL,
                workspace_id TEXT, details_json TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE evaluation_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT NOT NULL,
                mode TEXT NOT NULL, question TEXT NOT NULL, rating TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '', interpretation_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL
            )
        """)
        connection.execute(
            "INSERT INTO workspaces VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("legacy", "travel", "legacy.csv", "/tmp/legacy.csv", "{}", 1.0, 1.0),
        )

    store = WorkspaceStore(data_dir)

    assert store.schema_version() == WorkspaceStore.LATEST_SCHEMA_VERSION
    workspace = store.get("legacy")
    assert workspace is not None
    assert workspace["owner_id"] == "local"
    assert workspace["settings"] == {}
    assert workspace["first_successful_answer_at"] is None
    with sqlite3.connect(database) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        feedback_columns = {row[1] for row in connection.execute("PRAGMA table_info(evaluation_feedback)")}
        question_columns = {row[1] for row in connection.execute("PRAGMA table_info(question_events)")}
        pilot_columns = {row[1] for row in connection.execute("PRAGMA table_info(pilot_runs)")}
    assert "pilot_runs" in tables
    assert "mapping_evaluations" in tables
    assert "question_events" in tables
    assert "review_category" in feedback_columns
    assert "review_term" in feedback_columns
    assert "pilot_run_id" in question_columns
    assert "data_origin" in pilot_columns
    assert {"privacy_status", "privacy_flags_json"} <= pilot_columns
    assert "idx_workspaces_owner_updated" in indexes


def test_backup_contains_consistent_database_uploads_and_manifest(tmp_path: Path):
    data_dir = tmp_path / "data"
    store = WorkspaceStore(data_dir, "test-encryption-key")
    upload = store.upload_dir / "workspace.csv"
    upload.write_text("package,revenue\nNile,100\n", encoding="utf-8")
    protected = store.protect_upload(upload)
    store.create("workspace", "travel", "workspace.csv", str(protected))

    backup = store.create_backup(tmp_path / "backups")

    assert backup.is_file()
    assert backup.stat().st_mode & 0o777 == 0o600
    with tarfile.open(backup, "r:gz") as archive:
        names = set(archive.getnames())
        assert {"workspaces.sqlite3", "manifest.json"}.issubset(names)
        assert any(name.startswith("uploads/") and name.endswith(".enc") for name in names)
        manifest_file = archive.extractfile("manifest.json")
        assert manifest_file is not None
        manifest = json.loads(manifest_file.read())
    assert manifest["schema_version"] == WorkspaceStore.LATEST_SCHEMA_VERSION
    assert manifest["workspace_count"] == 1
    assert manifest["encryption_enabled"] is True


def test_integrity_status_reports_current_healthy_store(tmp_path: Path):
    store = WorkspaceStore(tmp_path / "data")
    assert store.integrity_status() == {
        "ok": True,
        "database": "ok",
        "storage_writable": True,
    }
