from __future__ import annotations

import json
import base64
import hashlib
import os
import sqlite3
import time
import shutil
import statistics
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class WorkspaceStore:
    LATEST_SCHEMA_VERSION = 23

    def __init__(self, root: Path, encryption_key: str | None = None):
        self.root = root
        self.upload_dir = root / "uploads"
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_dir = root / "runtime"
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.delivery_dir = root / "report_deliveries"
        self.delivery_dir.mkdir(parents=True, exist_ok=True)
        for stale_runtime in self.runtime_dir.iterdir():
            if stale_runtime.is_file():
                stale_runtime.unlink()
        self._fernet = None
        if encryption_key:
            derived = base64.urlsafe_b64encode(hashlib.sha256(encryption_key.encode()).digest())
            self._fernet = Fernet(derived)
        self.database = root / "workspaces.sqlite3"
        self._initialize()

    @property
    def encryption_enabled(self) -> bool:
        return self._fernet is not None

    def protect_upload(self, path: Path) -> Path:
        if not self._fernet:
            return path
        protected = path.with_suffix(path.suffix + ".enc")
        protected.write_bytes(self._fernet.encrypt(path.read_bytes()))
        protected.chmod(0o600)
        path.unlink()
        return protected

    def materialize(self, workspace: dict[str, Any]) -> tuple[Path, bool]:
        stored = Path(workspace["file_path"])
        if stored.suffix != ".enc":
            return stored, False
        if not self._fernet:
            raise ValueError("This workspace is encrypted but no encryption key is configured.")
        suffix = Path(workspace["filename"]).suffix.lower()
        runtime = self.runtime_dir / f'{workspace["id"]}{suffix}'
        try:
            runtime.write_bytes(self._fernet.decrypt(stored.read_bytes()))
        except InvalidToken as exc:
            raise ValueError("The configured encryption key cannot decrypt this workspace.") from exc
        runtime.chmod(0o600)
        return runtime, True

    def _connect(self):
        connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at REAL NOT NULL
                )
            """)
            applied = {row[0] for row in connection.execute("SELECT version FROM schema_migrations").fetchall()}
            migrations = (
                (1, "baseline tables", self._migration_baseline),
                (2, "ownership and pilot workflow", self._migration_ownership_and_pilots),
                (3, "operational indexes", self._migration_indexes),
                (4, "first successful answer timing", self._migration_first_successful_answer_timing),
                (5, "mapping reliability events", self._migration_mapping_reliability),
                (6, "structured interpretation review categories", self._migration_review_categories),
                (7, "question coverage events", self._migration_question_coverage),
                (8, "structured terminology confusion", self._migration_terminology_confusion),
                (9, "pilot question attribution", self._migration_pilot_question_attribution),
                (10, "pilot evidence origin", self._migration_pilot_evidence_origin),
                (11, "pilot privacy qualification", self._migration_pilot_privacy_qualification),
                (12, "saved recurring reports", self._migration_saved_reports),
                (13, "scheduled report refresh", self._migration_report_schedules),
                (14, "secure report delivery links", self._migration_report_deliveries),
                (15, "persistent management dashboards", self._migration_management_dashboards),
                (16, "team workspaces and roles", self._migration_teams),
                (17, "encrypted accounting connections", self._migration_accounting_connections),
                (18, "connected executive snapshots", self._migration_executive_snapshots),
                (19, "scheduled executive synthesis delivery", self._migration_executive_schedules),
                (20, "executive reviewer approval", self._migration_executive_reviews),
                (21, "monthly close playbook", self._migration_monthly_close),
                (22, "white label distribution portals", self._migration_white_label_portals),
                (23, "distribution intelligence records", self._migration_distribution_intelligence),
            )
            for version, name, migration in migrations:
                if version in applied:
                    continue
                migration(connection)
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (version, name, time.time()),
                )

    @staticmethod
    def _migration_baseline(connection: sqlite3.Connection) -> None:
        connection.execute("""
                CREATE TABLE IF NOT EXISTS workspaces (
                    id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    mapping_json TEXT NOT NULL DEFAULT '{}',
                    settings_json TEXT NOT NULL DEFAULT '{}',
                    owner_id TEXT NOT NULL DEFAULT 'local',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
            """)
        connection.execute("""
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL,
                    workspace_id TEXT,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    owner_id TEXT NOT NULL DEFAULT 'local',
                    created_at REAL NOT NULL
                )
            """)
        connection.execute("""
                CREATE TABLE IF NOT EXISTS evaluation_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workspace_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    question TEXT NOT NULL,
                    rating TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    interpretation_json TEXT NOT NULL DEFAULT '{}',
                    owner_id TEXT NOT NULL DEFAULT 'local',
                    pilot_run_id TEXT,
                    pilot_task TEXT,
                    created_at REAL NOT NULL
                )
            """)

    @classmethod
    def _migration_ownership_and_pilots(cls, connection: sqlite3.Connection) -> None:
        cls._ensure_column(connection, "workspaces", "settings_json", "TEXT NOT NULL DEFAULT '{}'")
        cls._ensure_column(connection, "workspaces", "owner_id", "TEXT NOT NULL DEFAULT 'local'")
        cls._ensure_column(connection, "audit_events", "owner_id", "TEXT NOT NULL DEFAULT 'local'")
        cls._ensure_column(connection, "evaluation_feedback", "owner_id", "TEXT NOT NULL DEFAULT 'local'")
        cls._ensure_column(connection, "evaluation_feedback", "pilot_run_id", "TEXT")
        cls._ensure_column(connection, "evaluation_feedback", "pilot_task", "TEXT")
        connection.execute("""
                CREATE TABLE IF NOT EXISTS pilot_runs (
                    id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    participant_code TEXT NOT NULL,
                    business_type TEXT NOT NULL,
                    consent_confirmed INTEGER NOT NULL,
                    anonymized_confirmed INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    started_at REAL NOT NULL,
                    completed_at REAL
                )
            """)

    @staticmethod
    def _migration_indexes(connection: sqlite3.Connection) -> None:
        connection.execute("CREATE INDEX IF NOT EXISTS idx_workspaces_owner_updated ON workspaces(owner_id, updated_at DESC)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_audit_owner_created ON audit_events(owner_id, created_at DESC)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_feedback_owner_created ON evaluation_feedback(owner_id, created_at DESC)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_pilot_workspace_owner ON pilot_runs(workspace_id, owner_id, started_at DESC)")

    @classmethod
    def _migration_first_successful_answer_timing(cls, connection: sqlite3.Connection) -> None:
        cls._ensure_column(connection, "workspaces", "first_successful_answer_at", "REAL")
        cls._ensure_column(connection, "pilot_runs", "first_successful_answer_at", "REAL")

    @staticmethod
    def _migration_mapping_reliability(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS mapping_evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                mode TEXT NOT NULL,
                event_type TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_mapping_evaluations_owner_created "
            "ON mapping_evaluations(owner_id, created_at DESC)"
        )

    @classmethod
    def _migration_review_categories(cls, connection: sqlite3.Connection) -> None:
        cls._ensure_column(connection, "evaluation_feedback", "review_category", "TEXT")

    @staticmethod
    def _migration_question_coverage(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS question_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                mode TEXT NOT NULL,
                question TEXT NOT NULL,
                normalized_question TEXT NOT NULL,
                family TEXT NOT NULL,
                supported INTEGER NOT NULL,
                clarification TEXT NOT NULL DEFAULT '',
                interpretation_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_question_events_owner_created "
            "ON question_events(owner_id, created_at DESC)"
        )

    @classmethod
    def _migration_terminology_confusion(cls, connection: sqlite3.Connection) -> None:
        cls._ensure_column(connection, "evaluation_feedback", "review_term", "TEXT")

    @classmethod
    def _migration_pilot_question_attribution(cls, connection: sqlite3.Connection) -> None:
        cls._ensure_column(connection, "question_events", "pilot_run_id", "TEXT")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_question_events_pilot_run ON question_events(pilot_run_id)"
        )

    @classmethod
    def _migration_pilot_evidence_origin(cls, connection: sqlite3.Connection) -> None:
        cls._ensure_column(connection, "pilot_runs", "data_origin", "TEXT NOT NULL DEFAULT 'unspecified'")

    @classmethod
    def _migration_pilot_privacy_qualification(cls, connection: sqlite3.Connection) -> None:
        cls._ensure_column(connection, "pilot_runs", "privacy_status", "TEXT NOT NULL DEFAULT 'unknown'")
        cls._ensure_column(connection, "pilot_runs", "privacy_flags_json", "TEXT NOT NULL DEFAULT '[]'")

    @staticmethod
    def _migration_saved_reports(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS saved_reports (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                name TEXT NOT NULL COLLATE NOCASE,
                mode TEXT NOT NULL,
                filters_json TEXT NOT NULL DEFAULT '{}',
                run_count INTEGER NOT NULL DEFAULT 0,
                last_run_at REAL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(owner_id, workspace_id, name)
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_saved_reports_owner_updated "
            "ON saved_reports(owner_id, updated_at DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_saved_reports_workspace "
            "ON saved_reports(workspace_id, owner_id, updated_at DESC)"
        )

    @staticmethod
    def _migration_report_schedules(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS report_schedules (
                id TEXT PRIMARY KEY,
                saved_report_id TEXT NOT NULL UNIQUE,
                workspace_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                cadence TEXT NOT NULL,
                time_of_day TEXT NOT NULL,
                timezone TEXT NOT NULL,
                weekday INTEGER,
                day_of_month INTEGER,
                enabled INTEGER NOT NULL DEFAULT 1,
                next_run_at REAL,
                last_run_at REAL,
                last_status TEXT NOT NULL DEFAULT 'never_run',
                last_error TEXT NOT NULL DEFAULT '',
                run_count INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_report_schedules_due "
            "ON report_schedules(enabled, next_run_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_report_schedules_owner "
            "ON report_schedules(owner_id, workspace_id, updated_at DESC)"
        )

    @staticmethod
    def _migration_report_deliveries(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS report_deliveries (
                id TEXT PRIMARY KEY,
                token_hash TEXT NOT NULL UNIQUE,
                saved_report_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                artifact_path TEXT NOT NULL,
                filename TEXT NOT NULL,
                expires_at REAL NOT NULL,
                max_downloads INTEGER NOT NULL,
                download_count INTEGER NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                last_download_at REAL
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_report_deliveries_owner "
            "ON report_deliveries(owner_id, saved_report_id, created_at DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_report_deliveries_expiry "
            "ON report_deliveries(expires_at)"
        )

    @staticmethod
    def _migration_management_dashboards(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS management_dashboards (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                name TEXT NOT NULL COLLATE NOCASE,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(owner_id, name)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS dashboard_items (
                id TEXT PRIMARY KEY,
                dashboard_id TEXT NOT NULL,
                saved_report_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                position INTEGER NOT NULL,
                snapshot_json TEXT NOT NULL DEFAULT '{}',
                last_status TEXT NOT NULL DEFAULT 'never_refreshed',
                last_error TEXT NOT NULL DEFAULT '',
                refreshed_at REAL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(dashboard_id, saved_report_id)
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_management_dashboards_owner "
            "ON management_dashboards(owner_id, updated_at DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_dashboard_items_dashboard "
            "ON dashboard_items(dashboard_id, position)"
        )

    @staticmethod
    def _migration_executive_snapshots(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS executive_snapshots (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                name TEXT NOT NULL COLLATE NOCASE,
                payload_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                UNIQUE(owner_id, name)
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_executive_snapshots_owner_created "
            "ON executive_snapshots(owner_id, created_at DESC)"
        )

    @staticmethod
    def _migration_executive_schedules(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS executive_schedules (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                name TEXT NOT NULL COLLATE NOCASE,
                cadence TEXT NOT NULL,
                time_of_day TEXT NOT NULL,
                timezone TEXT NOT NULL,
                weekday INTEGER,
                day_of_month INTEGER,
                enabled INTEGER NOT NULL DEFAULT 1,
                recipient TEXT NOT NULL DEFAULT '',
                public_base_url TEXT NOT NULL DEFAULT '',
                expires_in_days INTEGER NOT NULL DEFAULT 7,
                max_downloads INTEGER NOT NULL DEFAULT 10,
                next_run_at REAL,
                last_run_at REAL,
                last_status TEXT NOT NULL DEFAULT 'never_run',
                last_error TEXT NOT NULL DEFAULT '',
                run_count INTEGER NOT NULL DEFAULT 0,
                latest_snapshot_id TEXT,
                latest_delivery_id TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(owner_id, name)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS executive_deliveries (
                id TEXT PRIMARY KEY,
                schedule_id TEXT,
                snapshot_id TEXT NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                owner_id TEXT NOT NULL,
                artifact_path TEXT NOT NULL,
                filename TEXT NOT NULL,
                expires_at REAL NOT NULL,
                max_downloads INTEGER NOT NULL,
                download_count INTEGER NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                last_download_at REAL
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_executive_schedules_due "
            "ON executive_schedules(enabled, next_run_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_executive_schedules_owner "
            "ON executive_schedules(owner_id, updated_at DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_executive_deliveries_owner "
            "ON executive_deliveries(owner_id, created_at DESC)"
        )

    @classmethod
    def _migration_executive_reviews(cls, connection: sqlite3.Connection) -> None:
        cls._ensure_column(connection, "executive_snapshots", "review_status", "TEXT NOT NULL DEFAULT 'draft'")
        cls._ensure_column(connection, "executive_snapshots", "reviewed_by", "TEXT NOT NULL DEFAULT ''")
        cls._ensure_column(connection, "executive_snapshots", "review_note", "TEXT NOT NULL DEFAULT ''")
        cls._ensure_column(connection, "executive_snapshots", "reviewed_at", "REAL")
        cls._ensure_column(connection, "executive_snapshots", "approved_at", "REAL")
        cls._ensure_column(connection, "executive_snapshots", "origin_schedule_id", "TEXT")
        cls._ensure_column(connection, "executive_schedules", "approval_required", "INTEGER NOT NULL DEFAULT 1")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS executive_review_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                from_status TEXT NOT NULL,
                to_status TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_executive_review_events_snapshot "
            "ON executive_review_events(snapshot_id, owner_id, created_at)"
        )

    @staticmethod
    def _migration_monthly_close(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS monthly_close_cycles (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                period TEXT NOT NULL,
                name TEXT NOT NULL,
                financial_workspace_id TEXT,
                executive_snapshot_id TEXT,
                status TEXT NOT NULL DEFAULT 'open',
                notes TEXT NOT NULL DEFAULT '',
                created_by TEXT NOT NULL,
                reviewer_id TEXT NOT NULL DEFAULT '',
                approver_id TEXT NOT NULL DEFAULT '',
                submitted_at REAL,
                approved_at REAL,
                closed_at REAL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(owner_id, period)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS monthly_close_tasks (
                id TEXT PRIMARY KEY,
                cycle_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                task_key TEXT NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                kind TEXT NOT NULL,
                required INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'pending',
                evidence TEXT NOT NULL DEFAULT '',
                completed_by TEXT NOT NULL DEFAULT '',
                completed_at REAL,
                updated_at REAL NOT NULL,
                UNIQUE(cycle_id, task_key)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS monthly_close_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cycle_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_monthly_close_owner_period "
            "ON monthly_close_cycles(owner_id, period DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_monthly_close_tasks_cycle "
            "ON monthly_close_tasks(cycle_id, category, task_key)"
        )

    @staticmethod
    def _migration_white_label_portals(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS white_label_portals (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                name TEXT NOT NULL,
                slug TEXT NOT NULL UNIQUE,
                brand_name TEXT NOT NULL,
                tagline TEXT NOT NULL DEFAULT '',
                logo_path TEXT,
                primary_color TEXT NOT NULL DEFAULT '#173f3d',
                accent_color TEXT NOT NULL DEFAULT '#c85a35',
                support_email TEXT NOT NULL DEFAULT '',
                custom_domain TEXT UNIQUE,
                access_mode TEXT NOT NULL DEFAULT 'private',
                status TEXT NOT NULL DEFAULT 'draft',
                allowed_origins_json TEXT NOT NULL DEFAULT '[]',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS portal_publications (
                id TEXT PRIMARY KEY,
                portal_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                title TEXT NOT NULL,
                position INTEGER NOT NULL DEFAULT 1,
                visible INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(portal_id, resource_type, resource_id)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS portal_access_links (
                id TEXT PRIMARY KEY,
                portal_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                label TEXT NOT NULL DEFAULT '',
                expires_at REAL NOT NULL,
                max_views INTEGER NOT NULL,
                view_count INTEGER NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0,
                last_viewed_at REAL,
                created_at REAL NOT NULL
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_white_label_portals_owner "
            "ON white_label_portals(owner_id, updated_at DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_portal_publications_portal "
            "ON portal_publications(portal_id, position)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_portal_access_links_portal "
            "ON portal_access_links(portal_id, created_at DESC)"
        )

    @staticmethod
    def _migration_distribution_intelligence(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS distribution_intelligence_records (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                key_label TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_distribution_intelligence_owner_kind "
            "ON distribution_intelligence_records(owner_id, kind, updated_at DESC)"
        )

    @classmethod
    def _migration_teams(cls, connection: sqlite3.Connection) -> None:
        cls._ensure_column(connection, "workspaces", "team_id", "TEXT")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS teams (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                name TEXT NOT NULL COLLATE NOCASE,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(owner_id, name)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS team_memberships (
                team_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                role TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY(team_id, user_id)
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_team_memberships_user "
            "ON team_memberships(user_id, team_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_workspaces_team ON workspaces(team_id, updated_at DESC)"
        )

    @staticmethod
    def _migration_accounting_connections(connection: sqlite3.Connection) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS accounting_connections (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                realm_id TEXT NOT NULL,
                company_name TEXT NOT NULL,
                environment TEXT NOT NULL,
                scope TEXT NOT NULL,
                access_token_encrypted BLOB NOT NULL,
                refresh_token_encrypted BLOB NOT NULL,
                access_expires_at REAL NOT NULL,
                refresh_expires_at REAL,
                last_sync_at REAL,
                last_error TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(owner_id, provider)
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_accounting_connections_owner "
            "ON accounting_connections(owner_id, provider)"
        )

    @staticmethod
    def _ensure_column(connection: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in columns:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def schema_version(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT coalesce(max(version), 0) FROM schema_migrations").fetchone()
        return int(row[0])

    def integrity_status(self) -> dict[str, Any]:
        try:
            with self._connect() as connection:
                result = connection.execute("PRAGMA quick_check").fetchone()[0]
                connection.execute("SELECT 1 FROM workspaces LIMIT 1").fetchone()
            writable = os.access(self.root, os.W_OK)
            return {"ok": result == "ok" and writable, "database": result, "storage_writable": writable}
        except sqlite3.Error as exc:
            return {"ok": False, "database": str(exc), "storage_writable": False}

    def create_backup(self, destination: Path) -> Path:
        destination.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        target = destination / f"readmydata-backup-{timestamp}.tar.gz"
        with tempfile.TemporaryDirectory(prefix="readmydata-backup-") as temporary:
            staging = Path(temporary)
            database_copy = staging / "workspaces.sqlite3"
            with self._connect() as source, sqlite3.connect(database_copy) as output:
                source.backup(output)
            upload_copy = staging / "uploads"
            shutil.copytree(self.upload_dir, upload_copy)
            delivery_copy = staging / "report_deliveries"
            shutil.copytree(self.delivery_dir, delivery_copy)
            summary = self.storage_summary()
            manifest = {
                "created_at": datetime.now(timezone.utc).isoformat(),
                "schema_version": self.schema_version(),
                "workspace_count": summary["workspace_count"],
                "stored_bytes": summary["stored_bytes"],
                "encryption_enabled": self.encryption_enabled,
            }
            (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            with tarfile.open(target, "w:gz") as archive:
                archive.add(database_copy, arcname="workspaces.sqlite3")
                archive.add(upload_copy, arcname="uploads")
                archive.add(delivery_copy, arcname="report_deliveries")
                archive.add(staging / "manifest.json", arcname="manifest.json")
        target.chmod(0o600)
        return target

    def create(self, workspace_id: str, mode: str, filename: str, file_path: str,
               mapping: dict[str, Any] | None = None, settings: dict[str, Any] | None = None,
               owner_id: str = "local") -> None:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO workspaces (id, mode, filename, file_path, mapping_json, settings_json, owner_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (workspace_id, mode, filename, file_path, json.dumps(mapping or {}), json.dumps(settings or {}), owner_id, now, now),
            )

    def update_mapping(self, workspace_id: str, mapping: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE workspaces SET mapping_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(mapping), time.time(), workspace_id),
            )

    def touch(self, workspace_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE workspaces SET updated_at = ? WHERE id = ?",
                (time.time(), workspace_id),
            )

    def update_settings(self, workspace_id: str, settings: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE workspaces SET settings_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(settings), time.time(), workspace_id),
            )

    def record_event(self, action: str, workspace_id: str | None = None,
                     details: dict[str, Any] | None = None, owner_id: str = "local") -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO audit_events (action, workspace_id, details_json, owner_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (action, workspace_id, json.dumps(details or {}), owner_id, time.time()),
            )

    def upsert_accounting_connection(self, connection_id: str, owner_id: str,
                                     provider: str, realm_id: str, company_name: str,
                                     environment: str, scope: str, access_token: str,
                                     refresh_token: str, access_expires_at: float,
                                     refresh_expires_at: float | None) -> dict[str, Any]:
        access = self._encrypt_connector_secret(access_token)
        refresh = self._encrypt_connector_secret(refresh_token)
        now = time.time()
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT id, created_at FROM accounting_connections "
                "WHERE owner_id = ? AND provider = ?", (owner_id, provider),
            ).fetchone()
            if existing:
                connection_id = existing["id"]
                connection.execute(
                    "UPDATE accounting_connections SET realm_id = ?, company_name = ?, environment = ?, "
                    "scope = ?, access_token_encrypted = ?, refresh_token_encrypted = ?, "
                    "access_expires_at = ?, refresh_expires_at = ?, last_error = '', updated_at = ? "
                    "WHERE id = ? AND owner_id = ?",
                    (realm_id, company_name, environment, scope, access, refresh,
                     access_expires_at, refresh_expires_at, now, connection_id, owner_id),
                )
            else:
                connection.execute(
                    "INSERT INTO accounting_connections "
                    "(id, owner_id, provider, realm_id, company_name, environment, scope, "
                    "access_token_encrypted, refresh_token_encrypted, access_expires_at, "
                    "refresh_expires_at, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (connection_id, owner_id, provider, realm_id, company_name, environment,
                     scope, access, refresh, access_expires_at, refresh_expires_at, now, now),
                )
        return self.get_accounting_connection(owner_id, provider) or {}

    def get_accounting_connection(self, owner_id: str,
                                  provider: str = "quickbooks",
                                  include_tokens: bool = False) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM accounting_connections WHERE owner_id = ? AND provider = ?",
                (owner_id, provider),
            ).fetchone()
        if not row:
            return None
        result = {
            "id": row["id"], "owner_id": row["owner_id"], "provider": row["provider"],
            "realm_id": row["realm_id"], "company_name": row["company_name"],
            "environment": row["environment"], "scope": row["scope"],
            "access_expires_at": row["access_expires_at"],
            "refresh_expires_at": row["refresh_expires_at"],
            "last_sync_at": row["last_sync_at"], "last_error": row["last_error"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }
        if include_tokens:
            result["access_token"] = self._decrypt_connector_secret(row["access_token_encrypted"])
            result["refresh_token"] = self._decrypt_connector_secret(row["refresh_token_encrypted"])
        return result

    def update_accounting_tokens(self, owner_id: str, provider: str,
                                 access_token: str, refresh_token: str,
                                 access_expires_at: float,
                                 refresh_expires_at: float | None) -> dict[str, Any] | None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE accounting_connections SET access_token_encrypted = ?, "
                "refresh_token_encrypted = ?, access_expires_at = ?, refresh_expires_at = ?, "
                "last_error = '', updated_at = ? WHERE owner_id = ? AND provider = ?",
                (self._encrypt_connector_secret(access_token),
                 self._encrypt_connector_secret(refresh_token), access_expires_at,
                 refresh_expires_at, time.time(), owner_id, provider),
            )
        return self.get_accounting_connection(owner_id, provider, include_tokens=True) if cursor.rowcount else None

    def mark_accounting_sync(self, owner_id: str, provider: str,
                             error: str = "") -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE accounting_connections SET last_sync_at = ?, last_error = ?, updated_at = ? "
                "WHERE owner_id = ? AND provider = ?",
                (now if not error else None, error[:500], now, owner_id, provider),
            )
        return self.get_accounting_connection(owner_id, provider) if cursor.rowcount else None

    def delete_accounting_connection(self, owner_id: str,
                                     provider: str = "quickbooks") -> dict[str, Any] | None:
        existing = self.get_accounting_connection(owner_id, provider)
        if not existing:
            return None
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM accounting_connections WHERE owner_id = ? AND provider = ?",
                (owner_id, provider),
            )
        return existing

    def _encrypt_connector_secret(self, value: str) -> bytes:
        if not self._fernet:
            raise ValueError("Accounting connections require READMYDATA_ENCRYPTION_KEY.")
        return self._fernet.encrypt(value.encode())

    def _decrypt_connector_secret(self, value: bytes) -> str:
        if not self._fernet:
            raise ValueError("Accounting connections require READMYDATA_ENCRYPTION_KEY.")
        try:
            return self._fernet.decrypt(value).decode()
        except InvalidToken as exc:
            raise ValueError("The configured encryption key cannot decrypt the accounting connection.") from exc

    def create_saved_report(self, report_id: str, workspace_id: str, owner_id: str,
                            name: str, mode: str, filters: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO saved_reports "
                "(id, workspace_id, owner_id, name, mode, filters_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (report_id, workspace_id, owner_id, name, mode, json.dumps(filters), now, now),
            )
        return self.get_saved_report(report_id, owner_id)

    def get_saved_report(self, report_id: str, owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT r.*, w.filename AS workspace_filename FROM saved_reports r "
                "JOIN workspaces w ON w.id = r.workspace_id "
                "WHERE r.id = ? AND r.owner_id = ?",
                (report_id, owner_id),
            ).fetchone()
        return self._saved_report_row(row) if row else None

    def list_saved_reports(self, owner_id: str, workspace_id: str | None = None) -> list[dict[str, Any]]:
        query = (
            "SELECT r.*, w.filename AS workspace_filename FROM saved_reports r "
            "JOIN workspaces w ON w.id = r.workspace_id WHERE r.owner_id = ?"
        )
        params: tuple[Any, ...] = (owner_id,)
        if workspace_id:
            query += " AND r.workspace_id = ?"
            params += (workspace_id,)
        with self._connect() as connection:
            rows = connection.execute(query + " ORDER BY r.updated_at DESC", params).fetchall()
        return [self._saved_report_row(row) for row in rows]

    def update_saved_report(self, report_id: str, owner_id: str, name: str,
                            filters: dict[str, Any]) -> dict[str, Any] | None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE saved_reports SET name = ?, filters_json = ?, updated_at = ? "
                "WHERE id = ? AND owner_id = ?",
                (name, json.dumps(filters), time.time(), report_id, owner_id),
            )
        return self.get_saved_report(report_id, owner_id) if cursor.rowcount else None

    def mark_saved_report_run(self, report_id: str, owner_id: str) -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE saved_reports SET run_count = run_count + 1, last_run_at = ?, updated_at = ? "
                "WHERE id = ? AND owner_id = ?",
                (now, now, report_id, owner_id),
            )
        return self.get_saved_report(report_id, owner_id) if cursor.rowcount else None

    def delete_saved_report(self, report_id: str, owner_id: str) -> dict[str, Any] | None:
        report = self.get_saved_report(report_id, owner_id)
        if not report:
            return None
        deliveries = self.list_report_deliveries(owner_id, report_id)
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM dashboard_items WHERE saved_report_id = ?", (report_id,),
            )
            connection.execute(
                "DELETE FROM report_deliveries WHERE saved_report_id = ? AND owner_id = ?",
                (report_id, owner_id),
            )
            connection.execute(
                "DELETE FROM report_schedules WHERE saved_report_id = ? AND owner_id = ?",
                (report_id, owner_id),
            )
            connection.execute(
                "DELETE FROM saved_reports WHERE id = ? AND owner_id = ?", (report_id, owner_id)
            )
        for delivery in deliveries:
            Path(delivery["artifact_path"]).unlink(missing_ok=True)
        return report

    def upsert_report_schedule(self, schedule_id: str, saved_report_id: str,
                               workspace_id: str, owner_id: str,
                               config: dict[str, Any], enabled: bool,
                               next_run_at: float | None) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT id FROM report_schedules WHERE saved_report_id = ? AND owner_id = ?",
                (saved_report_id, owner_id),
            ).fetchone()
            if existing:
                schedule_id = existing["id"]
                connection.execute(
                    "UPDATE report_schedules SET cadence = ?, time_of_day = ?, timezone = ?, "
                    "weekday = ?, day_of_month = ?, enabled = ?, next_run_at = ?, updated_at = ? "
                    "WHERE id = ? AND owner_id = ?",
                    (config["cadence"], config["time_of_day"], config["timezone"],
                     config.get("weekday"), config.get("day_of_month"), int(enabled),
                     next_run_at, now, schedule_id, owner_id),
                )
            else:
                connection.execute(
                    "INSERT INTO report_schedules "
                    "(id, saved_report_id, workspace_id, owner_id, cadence, time_of_day, timezone, "
                    "weekday, day_of_month, enabled, next_run_at, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (schedule_id, saved_report_id, workspace_id, owner_id, config["cadence"],
                     config["time_of_day"], config["timezone"], config.get("weekday"),
                     config.get("day_of_month"), int(enabled), next_run_at, now, now),
                )
        return self.get_report_schedule(schedule_id, owner_id)

    def get_report_schedule(self, schedule_id: str, owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT s.*, r.name AS saved_report_name FROM report_schedules s "
                "JOIN saved_reports r ON r.id = s.saved_report_id "
                "WHERE s.id = ? AND s.owner_id = ?", (schedule_id, owner_id),
            ).fetchone()
        return self._schedule_row(row) if row else None

    def list_report_schedules(self, owner_id: str,
                              workspace_id: str | None = None) -> list[dict[str, Any]]:
        query = (
            "SELECT s.*, r.name AS saved_report_name FROM report_schedules s "
            "JOIN saved_reports r ON r.id = s.saved_report_id WHERE s.owner_id = ?"
        )
        params: tuple[Any, ...] = (owner_id,)
        if workspace_id:
            query += " AND s.workspace_id = ?"
            params += (workspace_id,)
        with self._connect() as connection:
            rows = connection.execute(query + " ORDER BY s.updated_at DESC", params).fetchall()
        return [self._schedule_row(row) for row in rows]

    def due_report_schedules(self, now: float, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT s.*, r.name AS saved_report_name FROM report_schedules s "
                "JOIN saved_reports r ON r.id = s.saved_report_id "
                "WHERE s.enabled = 1 AND s.next_run_at IS NOT NULL AND s.next_run_at <= ? "
                "ORDER BY s.next_run_at LIMIT ?", (now, limit),
            ).fetchall()
        return [self._schedule_row(row) for row in rows]

    def set_report_schedule_enabled(self, schedule_id: str, owner_id: str,
                                    enabled: bool, next_run_at: float | None) -> dict[str, Any] | None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE report_schedules SET enabled = ?, next_run_at = ?, updated_at = ? "
                "WHERE id = ? AND owner_id = ?",
                (int(enabled), next_run_at, time.time(), schedule_id, owner_id),
            )
        return self.get_report_schedule(schedule_id, owner_id) if cursor.rowcount else None

    def complete_report_schedule_run(self, schedule_id: str, owner_id: str,
                                     status: str, next_run_at: float | None,
                                     error: str = "") -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE report_schedules SET run_count = run_count + 1, last_run_at = ?, "
                "last_status = ?, last_error = ?, next_run_at = ?, updated_at = ? "
                "WHERE id = ? AND owner_id = ?",
                (now, status, error[:500], next_run_at, now, schedule_id, owner_id),
            )
        return self.get_report_schedule(schedule_id, owner_id) if cursor.rowcount else None

    def delete_report_schedule(self, schedule_id: str, owner_id: str) -> dict[str, Any] | None:
        schedule = self.get_report_schedule(schedule_id, owner_id)
        if not schedule:
            return None
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM report_schedules WHERE id = ? AND owner_id = ?",
                (schedule_id, owner_id),
            )
        return schedule

    def create_report_delivery(self, delivery_id: str, token_hash: str,
                               saved_report_id: str, workspace_id: str, owner_id: str,
                               artifact_path: str, filename: str, expires_at: float,
                               max_downloads: int) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO report_deliveries "
                "(id, token_hash, saved_report_id, workspace_id, owner_id, artifact_path, "
                "filename, expires_at, max_downloads, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (delivery_id, token_hash, saved_report_id, workspace_id, owner_id,
                 artifact_path, filename, expires_at, max_downloads, now),
            )
        return self.get_report_delivery(delivery_id, owner_id)

    def get_report_delivery(self, delivery_id: str, owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT d.*, r.name AS saved_report_name FROM report_deliveries d "
                "JOIN saved_reports r ON r.id = d.saved_report_id "
                "WHERE d.id = ? AND d.owner_id = ?", (delivery_id, owner_id),
            ).fetchone()
        return self._delivery_row(row) if row else None

    def list_report_deliveries(self, owner_id: str,
                               saved_report_id: str | None = None) -> list[dict[str, Any]]:
        query = (
            "SELECT d.*, r.name AS saved_report_name FROM report_deliveries d "
            "JOIN saved_reports r ON r.id = d.saved_report_id WHERE d.owner_id = ?"
        )
        params: tuple[Any, ...] = (owner_id,)
        if saved_report_id:
            query += " AND d.saved_report_id = ?"
            params += (saved_report_id,)
        with self._connect() as connection:
            rows = connection.execute(query + " ORDER BY d.created_at DESC", params).fetchall()
        return [self._delivery_row(row) for row in rows]

    def consume_report_delivery(self, token_hash: str, now: float) -> dict[str, Any] | None:
        with self._connect() as connection:
            claimed = connection.execute(
                "UPDATE report_deliveries SET download_count = download_count + 1, "
                "last_download_at = ? WHERE token_hash = ? AND revoked = 0 AND expires_at > ? "
                "AND download_count < max_downloads RETURNING id", (now, token_hash, now),
            ).fetchone()
            if not claimed:
                return None
            refreshed = connection.execute(
                "SELECT d.*, r.name AS saved_report_name FROM report_deliveries d "
                "JOIN saved_reports r ON r.id = d.saved_report_id WHERE d.id = ?", (claimed["id"],),
            ).fetchone()
        return self._delivery_row(refreshed)

    def revoke_report_delivery(self, delivery_id: str, owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE report_deliveries SET revoked = 1 WHERE id = ? AND owner_id = ?",
                (delivery_id, owner_id),
            )
        return self.get_report_delivery(delivery_id, owner_id) if cursor.rowcount else None

    def delete_report_delivery(self, delivery_id: str, owner_id: str) -> dict[str, Any] | None:
        delivery = self.get_report_delivery(delivery_id, owner_id)
        if not delivery:
            return None
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM report_deliveries WHERE id = ? AND owner_id = ?",
                (delivery_id, owner_id),
            )
        Path(delivery["artifact_path"]).unlink(missing_ok=True)
        return delivery

    def create_distribution_intelligence_record(
        self, record_id: str, owner_id: str, kind: str, name: str,
        key_label: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO distribution_intelligence_records "
                "(id, owner_id, kind, name, key_label, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (record_id, owner_id, kind, name, key_label, json.dumps(payload), now, now),
            )
        return self.get_distribution_intelligence_record(record_id, owner_id) or {}

    def get_distribution_intelligence_record(
        self, record_id: str, owner_id: str,
    ) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM distribution_intelligence_records WHERE id = ? AND owner_id = ?",
                (record_id, owner_id),
            ).fetchone()
        return self._distribution_intelligence_row(row) if row else None

    def list_distribution_intelligence_records(
        self, owner_id: str, kind: str,
    ) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM distribution_intelligence_records "
                "WHERE owner_id = ? AND kind = ? ORDER BY updated_at DESC",
                (owner_id, kind),
            ).fetchall()
        return [self._distribution_intelligence_row(row) for row in rows]

    def delete_distribution_intelligence_record(
        self, record_id: str, owner_id: str, kind: str,
    ) -> dict[str, Any] | None:
        record = self.get_distribution_intelligence_record(record_id, owner_id)
        if not record or record["kind"] != kind:
            return None
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM distribution_intelligence_records WHERE id = ? AND owner_id = ? AND kind = ?",
                (record_id, owner_id, kind),
            )
        return record

    def create_white_label_portal(
        self, portal_id: str, owner_id: str, name: str, slug: str,
        brand_name: str, tagline: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO white_label_portals "
                "(id, owner_id, name, slug, brand_name, tagline, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (portal_id, owner_id, name, slug, brand_name, tagline, now, now),
            )
        return self.get_white_label_portal(portal_id, owner_id) or {}

    def get_white_label_portal(self, portal_id: str,
                               owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT p.*, count(DISTINCT pub.id) AS publication_count, "
                "count(DISTINCT CASE WHEN l.revoked = 0 AND l.expires_at > ? AND l.view_count < l.max_views THEN l.id END) AS active_link_count "
                "FROM white_label_portals p "
                "LEFT JOIN portal_publications pub ON pub.portal_id = p.id "
                "LEFT JOIN portal_access_links l ON l.portal_id = p.id "
                "WHERE p.id = ? AND p.owner_id = ? GROUP BY p.id",
                (time.time(), portal_id, owner_id),
            ).fetchone()
        return self._white_label_portal_row(row) if row else None

    def get_white_label_portal_by_slug(self, slug: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT p.*, count(DISTINCT pub.id) AS publication_count, "
                "count(DISTINCT CASE WHEN l.revoked = 0 AND l.expires_at > ? AND l.view_count < l.max_views THEN l.id END) AS active_link_count "
                "FROM white_label_portals p "
                "LEFT JOIN portal_publications pub ON pub.portal_id = p.id "
                "LEFT JOIN portal_access_links l ON l.portal_id = p.id "
                "WHERE p.slug = ? GROUP BY p.id", (time.time(), slug),
            ).fetchone()
        return self._white_label_portal_row(row) if row else None

    def get_white_label_portal_by_domain(self, domain: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT p.*, count(DISTINCT pub.id) AS publication_count, "
                "count(DISTINCT CASE WHEN l.revoked = 0 AND l.expires_at > ? AND l.view_count < l.max_views THEN l.id END) AS active_link_count "
                "FROM white_label_portals p "
                "LEFT JOIN portal_publications pub ON pub.portal_id = p.id "
                "LEFT JOIN portal_access_links l ON l.portal_id = p.id "
                "WHERE p.custom_domain = ? GROUP BY p.id", (time.time(), domain),
            ).fetchone()
        return self._white_label_portal_row(row) if row else None

    def list_white_label_portals(self, owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT p.*, count(DISTINCT pub.id) AS publication_count, "
                "count(DISTINCT CASE WHEN l.revoked = 0 AND l.expires_at > ? AND l.view_count < l.max_views THEN l.id END) AS active_link_count "
                "FROM white_label_portals p "
                "LEFT JOIN portal_publications pub ON pub.portal_id = p.id "
                "LEFT JOIN portal_access_links l ON l.portal_id = p.id "
                "WHERE p.owner_id = ? GROUP BY p.id ORDER BY p.updated_at DESC",
                (time.time(), owner_id),
            ).fetchall()
        return [self._white_label_portal_row(row) for row in rows]

    def update_white_label_portal(self, portal_id: str, owner_id: str,
                                  values: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "name", "slug", "brand_name", "tagline", "logo_path",
            "primary_color", "accent_color", "support_email", "custom_domain",
            "access_mode", "status", "allowed_origins_json",
        }
        updates = {key: value for key, value in values.items() if key in allowed}
        if not updates:
            return self.get_white_label_portal(portal_id, owner_id)
        updates["updated_at"] = time.time()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        with self._connect() as connection:
            cursor = connection.execute(
                f"UPDATE white_label_portals SET {assignments} WHERE id = ? AND owner_id = ?",
                (*updates.values(), portal_id, owner_id),
            )
        return self.get_white_label_portal(portal_id, owner_id) if cursor.rowcount else None

    def delete_white_label_portal(self, portal_id: str,
                                  owner_id: str) -> dict[str, Any] | None:
        portal = self.get_white_label_portal(portal_id, owner_id)
        if not portal:
            return None
        with self._connect() as connection:
            connection.execute("DELETE FROM portal_access_links WHERE portal_id = ?", (portal_id,))
            connection.execute("DELETE FROM portal_publications WHERE portal_id = ?", (portal_id,))
            connection.execute(
                "DELETE FROM white_label_portals WHERE id = ? AND owner_id = ?", (portal_id, owner_id),
            )
        if portal.get("logo_path"):
            Path(portal["logo_path"]).unlink(missing_ok=True)
        return portal

    def create_portal_publication(
        self, publication_id: str, portal_id: str, owner_id: str,
        resource_type: str, resource_id: str, title: str,
    ) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            position = connection.execute(
                "SELECT coalesce(max(position), 0) + 1 FROM portal_publications WHERE portal_id = ?",
                (portal_id,),
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO portal_publications "
                "(id, portal_id, owner_id, resource_type, resource_id, title, position, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (publication_id, portal_id, owner_id, resource_type, resource_id,
                 title, position, now, now),
            )
            connection.execute(
                "UPDATE white_label_portals SET updated_at = ? WHERE id = ? AND owner_id = ?",
                (now, portal_id, owner_id),
            )
        return self.get_portal_publication(publication_id, owner_id) or {}

    def get_portal_publication(self, publication_id: str,
                               owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM portal_publications WHERE id = ? AND owner_id = ?",
                (publication_id, owner_id),
            ).fetchone()
        return self._portal_publication_row(row) if row else None

    def list_portal_publications(self, portal_id: str,
                                 owner_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as connection:
            if owner_id is None:
                rows = connection.execute(
                    "SELECT * FROM portal_publications WHERE portal_id = ? AND visible = 1 ORDER BY position",
                    (portal_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM portal_publications WHERE portal_id = ? AND owner_id = ? ORDER BY position",
                    (portal_id, owner_id),
                ).fetchall()
        return [self._portal_publication_row(row) for row in rows]

    def delete_portal_publication(self, publication_id: str,
                                  owner_id: str) -> dict[str, Any] | None:
        publication = self.get_portal_publication(publication_id, owner_id)
        if not publication:
            return None
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM portal_publications WHERE id = ? AND owner_id = ?",
                (publication_id, owner_id),
            )
            connection.execute(
                "UPDATE white_label_portals SET updated_at = ?, "
                "status = CASE WHEN NOT EXISTS (SELECT 1 FROM portal_publications WHERE portal_id = ?) "
                "THEN 'draft' ELSE status END WHERE id = ?",
                (time.time(), publication["portal_id"], publication["portal_id"]),
            )
        return publication

    def create_portal_access_link(
        self, link_id: str, portal_id: str, owner_id: str, token_hash: str,
        label: str, expires_at: float, max_views: int,
    ) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO portal_access_links "
                "(id, portal_id, owner_id, token_hash, label, expires_at, max_views, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (link_id, portal_id, owner_id, token_hash, label, expires_at, max_views, time.time()),
            )
        return self.get_portal_access_link(link_id, owner_id) or {}

    def get_portal_access_link(self, link_id: str,
                               owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM portal_access_links WHERE id = ? AND owner_id = ?",
                (link_id, owner_id),
            ).fetchone()
        return self._portal_access_link_row(row) if row else None

    def list_portal_access_links(self, portal_id: str,
                                 owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM portal_access_links WHERE portal_id = ? AND owner_id = ? "
                "ORDER BY created_at DESC", (portal_id, owner_id),
            ).fetchall()
        return [self._portal_access_link_row(row) for row in rows]

    def revoke_portal_access_link(self, link_id: str,
                                  owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE portal_access_links SET revoked = 1 WHERE id = ? AND owner_id = ?",
                (link_id, owner_id),
            )
        return self.get_portal_access_link(link_id, owner_id) if cursor.rowcount else None

    def resolve_portal_access(self, slug: str,
                              token_hash: str) -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT l.*, p.status AS portal_status FROM portal_access_links l "
                "JOIN white_label_portals p ON p.id = l.portal_id "
                "WHERE p.slug = ? AND l.token_hash = ?", (slug, token_hash),
            ).fetchone()
            if (not row or row["portal_status"] != "published" or row["revoked"]
                    or row["expires_at"] <= now or row["view_count"] >= row["max_views"]):
                return None
            cursor = connection.execute(
                "UPDATE portal_access_links SET view_count = view_count + 1, last_viewed_at = ? "
                "WHERE id = ? AND revoked = 0 AND expires_at > ? AND view_count < max_views",
                (now, row["id"], now),
            )
            if not cursor.rowcount:
                return None
        link = self.get_portal_access_link(row["id"], row["owner_id"])
        portal = self.get_white_label_portal(row["portal_id"], row["owner_id"])
        return {"portal": portal, "link": link} if portal and link else None

    def create_management_dashboard(self, dashboard_id: str, owner_id: str,
                                    name: str) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO management_dashboards (id, owner_id, name, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)", (dashboard_id, owner_id, name, now, now),
            )
        return self.get_management_dashboard(dashboard_id, owner_id)

    def get_management_dashboard(self, dashboard_id: str,
                                 owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT d.*, count(i.id) AS item_count FROM management_dashboards d "
                "LEFT JOIN dashboard_items i ON i.dashboard_id = d.id "
                "WHERE d.id = ? AND d.owner_id = ? GROUP BY d.id",
                (dashboard_id, owner_id),
            ).fetchone()
        return self._dashboard_row(row) if row else None

    def list_management_dashboards(self, owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT d.*, count(i.id) AS item_count FROM management_dashboards d "
                "LEFT JOIN dashboard_items i ON i.dashboard_id = d.id "
                "WHERE d.owner_id = ? GROUP BY d.id ORDER BY d.updated_at DESC", (owner_id,),
            ).fetchall()
        return [self._dashboard_row(row) for row in rows]

    def update_management_dashboard(self, dashboard_id: str, owner_id: str,
                                    name: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE management_dashboards SET name = ?, updated_at = ? "
                "WHERE id = ? AND owner_id = ?", (name, time.time(), dashboard_id, owner_id),
            )
        return self.get_management_dashboard(dashboard_id, owner_id) if cursor.rowcount else None

    def delete_management_dashboard(self, dashboard_id: str,
                                    owner_id: str) -> dict[str, Any] | None:
        dashboard = self.get_management_dashboard(dashboard_id, owner_id)
        if not dashboard:
            return None
        with self._connect() as connection:
            connection.execute(
                "UPDATE white_label_portals SET status = 'draft', updated_at = ? WHERE id IN "
                "(SELECT portal_id FROM portal_publications WHERE resource_type = 'dashboard' "
                "AND resource_id = ? AND owner_id = ?)", (time.time(), dashboard_id, owner_id),
            )
            connection.execute(
                "DELETE FROM portal_publications WHERE resource_type = 'dashboard' AND resource_id = ? AND owner_id = ?",
                (dashboard_id, owner_id),
            )
            connection.execute("DELETE FROM dashboard_items WHERE dashboard_id = ?", (dashboard_id,))
            connection.execute(
                "DELETE FROM management_dashboards WHERE id = ? AND owner_id = ?",
                (dashboard_id, owner_id),
            )
        return dashboard

    def add_dashboard_item(self, item_id: str, dashboard_id: str, saved_report_id: str,
                           workspace_id: str, owner_id: str) -> dict[str, Any]:
        dashboard = self.get_management_dashboard(dashboard_id, owner_id)
        if not dashboard:
            raise ValueError("Management dashboard not found.")
        now = time.time()
        with self._connect() as connection:
            position = connection.execute(
                "SELECT coalesce(max(position), 0) + 1 FROM dashboard_items WHERE dashboard_id = ?",
                (dashboard_id,),
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO dashboard_items "
                "(id, dashboard_id, saved_report_id, workspace_id, position, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (item_id, dashboard_id, saved_report_id, workspace_id, position, now, now),
            )
            connection.execute(
                "UPDATE management_dashboards SET updated_at = ? WHERE id = ?", (now, dashboard_id),
            )
        return self.get_dashboard_item(item_id, owner_id)

    def get_dashboard_item(self, item_id: str, owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT i.*, r.name AS saved_report_name, r.mode, r.filters_json, "
                "w.filename AS workspace_filename FROM dashboard_items i "
                "JOIN management_dashboards d ON d.id = i.dashboard_id "
                "JOIN saved_reports r ON r.id = i.saved_report_id "
                "JOIN workspaces w ON w.id = i.workspace_id "
                "WHERE i.id = ? AND d.owner_id = ?", (item_id, owner_id),
            ).fetchone()
        return self._dashboard_item_row(row) if row else None

    def list_dashboard_items(self, dashboard_id: str, owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT i.*, r.name AS saved_report_name, r.mode, r.filters_json, "
                "w.filename AS workspace_filename FROM dashboard_items i "
                "JOIN management_dashboards d ON d.id = i.dashboard_id "
                "JOIN saved_reports r ON r.id = i.saved_report_id "
                "JOIN workspaces w ON w.id = i.workspace_id "
                "WHERE i.dashboard_id = ? AND d.owner_id = ? ORDER BY i.position",
                (dashboard_id, owner_id),
            ).fetchall()
        return [self._dashboard_item_row(row) for row in rows]

    def update_dashboard_item_snapshot(self, item_id: str, owner_id: str,
                                       status: str, snapshot: dict[str, Any] | None,
                                       error: str = "") -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE dashboard_items SET snapshot_json = ?, last_status = ?, last_error = ?, "
                "refreshed_at = ?, updated_at = ? WHERE id = ? AND dashboard_id IN "
                "(SELECT id FROM management_dashboards WHERE owner_id = ?)",
                (json.dumps(snapshot or {}), status, error[:500], now, now, item_id, owner_id),
            )
        return self.get_dashboard_item(item_id, owner_id) if cursor.rowcount else None

    def update_dashboard_items_for_report(self, saved_report_id: str, owner_id: str,
                                          snapshot: dict[str, Any]) -> int:
        now = time.time()
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE dashboard_items SET snapshot_json = ?, last_status = 'success', "
                "last_error = '', refreshed_at = ?, updated_at = ? WHERE saved_report_id = ? "
                "AND dashboard_id IN (SELECT id FROM management_dashboards WHERE owner_id = ?)",
                (json.dumps(snapshot), now, now, saved_report_id, owner_id),
            )
        return cursor.rowcount

    def delete_dashboard_item(self, item_id: str, owner_id: str) -> dict[str, Any] | None:
        item = self.get_dashboard_item(item_id, owner_id)
        if not item:
            return None
        with self._connect() as connection:
            connection.execute("DELETE FROM dashboard_items WHERE id = ?", (item_id,))
            connection.execute(
                "UPDATE management_dashboards SET updated_at = ? WHERE id = ?",
                (time.time(), item["dashboard_id"]),
            )
        return item

    def create_executive_snapshot(self, snapshot_id: str, owner_id: str,
                                  name: str, payload: dict[str, Any],
                                  origin_schedule_id: str | None = None) -> dict[str, Any]:
        created_at = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO executive_snapshots "
                "(id, owner_id, name, payload_json, created_at, origin_schedule_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (snapshot_id, owner_id, name, json.dumps(payload), created_at, origin_schedule_id),
            )
        return self.get_executive_snapshot(snapshot_id, owner_id)

    def get_executive_snapshot(self, snapshot_id: str,
                               owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM executive_snapshots WHERE id = ? AND owner_id = ?",
                (snapshot_id, owner_id),
            ).fetchone()
        return self._executive_snapshot_row(row, include_payload=True) if row else None

    def list_executive_snapshots(self, owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM executive_snapshots WHERE owner_id = ? ORDER BY created_at DESC",
                (owner_id,),
            ).fetchall()
        return [self._executive_snapshot_row(row, include_payload=False) for row in rows]

    def delete_executive_snapshot(self, snapshot_id: str,
                                  owner_id: str) -> dict[str, Any] | None:
        snapshot = self.get_executive_snapshot(snapshot_id, owner_id)
        if not snapshot:
            return None
        with self._connect() as connection:
            connection.execute(
                "UPDATE white_label_portals SET status = 'draft', updated_at = ? WHERE id IN "
                "(SELECT portal_id FROM portal_publications WHERE resource_type = 'executive_snapshot' "
                "AND resource_id = ? AND owner_id = ?)", (time.time(), snapshot_id, owner_id),
            )
            connection.execute(
                "DELETE FROM portal_publications WHERE resource_type = 'executive_snapshot' "
                "AND resource_id = ? AND owner_id = ?",
                (snapshot_id, owner_id),
            )
            delivery_rows = connection.execute(
                "SELECT artifact_path FROM executive_deliveries WHERE snapshot_id = ? AND owner_id = ?",
                (snapshot_id, owner_id),
            ).fetchall()
            connection.execute(
                "DELETE FROM executive_deliveries WHERE snapshot_id = ? AND owner_id = ?",
                (snapshot_id, owner_id),
            )
            connection.execute(
                "DELETE FROM executive_snapshots WHERE id = ? AND owner_id = ?",
                (snapshot_id, owner_id),
            )
        for delivery in delivery_rows:
            Path(delivery["artifact_path"]).unlink(missing_ok=True)
        return snapshot

    def transition_executive_snapshot_review(
        self, snapshot_id: str, owner_id: str, actor_id: str,
        from_status: str, to_status: str, note: str,
    ) -> dict[str, Any] | None:
        now = time.time()
        reviewed_at = now if to_status in {"in_review", "approved", "rejected"} else None
        approved_at = now if to_status == "approved" else None
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE executive_snapshots SET review_status = ?, reviewed_by = ?, review_note = ?, "
                "reviewed_at = ?, approved_at = ? WHERE id = ? AND owner_id = ? AND review_status = ?",
                (to_status, actor_id, note, reviewed_at, approved_at, snapshot_id, owner_id, from_status),
            )
            if not cursor.rowcount:
                return None
            connection.execute(
                "INSERT INTO executive_review_events "
                "(snapshot_id, owner_id, actor_id, from_status, to_status, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (snapshot_id, owner_id, actor_id, from_status, to_status, note, now),
            )
        return self.get_executive_snapshot(snapshot_id, owner_id)

    def list_executive_review_events(self, snapshot_id: str,
                                     owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM executive_review_events WHERE snapshot_id = ? AND owner_id = ? "
                "ORDER BY created_at, id", (snapshot_id, owner_id),
            ).fetchall()
        return [{
            "id": row["id"], "snapshot_id": row["snapshot_id"],
            "actor_id": row["actor_id"], "from_status": row["from_status"],
            "to_status": row["to_status"], "note": row["note"],
            "created_at": row["created_at"],
        } for row in rows]

    def upsert_executive_schedule(
        self, schedule_id: str, owner_id: str, name: str, config: dict[str, Any],
        enabled: bool, next_run_at: float | None, recipient: str = "",
        public_base_url: str = "", expires_in_days: int = 7, max_downloads: int = 10,
        approval_required: bool = True,
    ) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT id FROM executive_schedules WHERE id = ? AND owner_id = ?",
                (schedule_id, owner_id),
            ).fetchone()
            values = (
                name, config["cadence"], config["time_of_day"], config["timezone"],
                config.get("weekday"), config.get("day_of_month"), int(enabled), recipient,
                public_base_url, expires_in_days, max_downloads, int(approval_required), next_run_at, now,
            )
            if existing:
                connection.execute(
                    "UPDATE executive_schedules SET name = ?, cadence = ?, time_of_day = ?, "
                    "timezone = ?, weekday = ?, day_of_month = ?, enabled = ?, recipient = ?, "
                    "public_base_url = ?, expires_in_days = ?, max_downloads = ?, approval_required = ?, next_run_at = ?, "
                    "updated_at = ? WHERE id = ? AND owner_id = ?",
                    values + (schedule_id, owner_id),
                )
            else:
                connection.execute(
                    "INSERT INTO executive_schedules "
                    "(id, owner_id, name, cadence, time_of_day, timezone, weekday, day_of_month, "
                    "enabled, recipient, public_base_url, expires_in_days, max_downloads, approval_required, "
                    "next_run_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (schedule_id, owner_id) + values[:-1] + (now, now),
                )
        return self.get_executive_schedule(schedule_id, owner_id)

    def get_executive_schedule(self, schedule_id: str,
                               owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM executive_schedules WHERE id = ? AND owner_id = ?",
                (schedule_id, owner_id),
            ).fetchone()
        return self._executive_schedule_row(row) if row else None

    def list_executive_schedules(self, owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM executive_schedules WHERE owner_id = ? ORDER BY updated_at DESC",
                (owner_id,),
            ).fetchall()
        return [self._executive_schedule_row(row) for row in rows]

    def due_executive_schedules(self, now: float, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM executive_schedules WHERE enabled = 1 AND next_run_at IS NOT NULL "
                "AND next_run_at <= ? ORDER BY next_run_at LIMIT ?", (now, limit),
            ).fetchall()
        return [self._executive_schedule_row(row) for row in rows]

    def set_executive_schedule_enabled(
        self, schedule_id: str, owner_id: str, enabled: bool,
        next_run_at: float | None,
    ) -> dict[str, Any] | None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE executive_schedules SET enabled = ?, next_run_at = ?, updated_at = ? "
                "WHERE id = ? AND owner_id = ?",
                (int(enabled), next_run_at, time.time(), schedule_id, owner_id),
            )
        return self.get_executive_schedule(schedule_id, owner_id) if cursor.rowcount else None

    def complete_executive_schedule_run(
        self, schedule_id: str, owner_id: str, status: str, next_run_at: float | None,
        error: str = "", snapshot_id: str | None = None, delivery_id: str | None = None,
    ) -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE executive_schedules SET run_count = run_count + 1, last_run_at = ?, "
                "last_status = ?, last_error = ?, next_run_at = ?, latest_snapshot_id = coalesce(?, latest_snapshot_id), "
                "latest_delivery_id = coalesce(?, latest_delivery_id), updated_at = ? "
                "WHERE id = ? AND owner_id = ?",
                (now, status, error[:500], next_run_at, snapshot_id, delivery_id, now,
                 schedule_id, owner_id),
            )
        return self.get_executive_schedule(schedule_id, owner_id) if cursor.rowcount else None

    def mark_executive_schedule_released(
        self, schedule_id: str, owner_id: str, delivery_id: str,
    ) -> dict[str, Any] | None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE executive_schedules SET last_status = 'success', last_error = '', "
                "latest_delivery_id = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
                (delivery_id, time.time(), schedule_id, owner_id),
            )
        return self.get_executive_schedule(schedule_id, owner_id) if cursor.rowcount else None

    def mark_executive_schedule_awaiting_approval(
        self, schedule_id: str, owner_id: str,
    ) -> dict[str, Any] | None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE executive_schedules SET last_status = 'awaiting_approval', "
                "latest_delivery_id = NULL, updated_at = ? WHERE id = ? AND owner_id = ?",
                (time.time(), schedule_id, owner_id),
            )
        return self.get_executive_schedule(schedule_id, owner_id) if cursor.rowcount else None

    def delete_executive_schedule(self, schedule_id: str,
                                  owner_id: str) -> dict[str, Any] | None:
        schedule = self.get_executive_schedule(schedule_id, owner_id)
        if not schedule:
            return None
        deliveries = self.list_executive_deliveries(owner_id, schedule_id)
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM executive_deliveries WHERE schedule_id = ? AND owner_id = ?",
                (schedule_id, owner_id),
            )
            connection.execute(
                "DELETE FROM executive_schedules WHERE id = ? AND owner_id = ?",
                (schedule_id, owner_id),
            )
        for delivery in deliveries:
            Path(delivery["artifact_path"]).unlink(missing_ok=True)
        return schedule

    def create_executive_delivery(
        self, delivery_id: str, schedule_id: str | None, snapshot_id: str,
        token_hash: str, owner_id: str, artifact_path: str, filename: str,
        expires_at: float, max_downloads: int,
    ) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO executive_deliveries "
                "(id, schedule_id, snapshot_id, token_hash, owner_id, artifact_path, filename, "
                "expires_at, max_downloads, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (delivery_id, schedule_id, snapshot_id, token_hash, owner_id, artifact_path,
                 filename, expires_at, max_downloads, time.time()),
            )
        return self.get_executive_delivery(delivery_id, owner_id)

    def get_executive_delivery(self, delivery_id: str,
                               owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM executive_deliveries WHERE id = ? AND owner_id = ?",
                (delivery_id, owner_id),
            ).fetchone()
        return self._executive_delivery_row(row) if row else None

    def list_executive_deliveries(self, owner_id: str,
                                  schedule_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM executive_deliveries WHERE owner_id = ?"
        params: tuple[Any, ...] = (owner_id,)
        if schedule_id:
            query += " AND schedule_id = ?"
            params += (schedule_id,)
        with self._connect() as connection:
            rows = connection.execute(query + " ORDER BY created_at DESC", params).fetchall()
        return [self._executive_delivery_row(row) for row in rows]

    def consume_executive_delivery(self, token_hash: str, now: float) -> dict[str, Any] | None:
        with self._connect() as connection:
            claimed = connection.execute(
                "UPDATE executive_deliveries SET download_count = download_count + 1, "
                "last_download_at = ? WHERE token_hash = ? AND revoked = 0 AND expires_at > ? "
                "AND download_count < max_downloads RETURNING id", (now, token_hash, now),
            ).fetchone()
            if not claimed:
                return None
            row = connection.execute(
                "SELECT * FROM executive_deliveries WHERE id = ?", (claimed["id"],),
            ).fetchone()
        return self._executive_delivery_row(row)

    def revoke_executive_delivery(self, delivery_id: str, owner_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE executive_deliveries SET revoked = 1 WHERE id = ? AND owner_id = ?",
                (delivery_id, owner_id),
            )

    def revoke_executive_deliveries_for_snapshot(self, snapshot_id: str,
                                                 owner_id: str) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE executive_deliveries SET revoked = 1 "
                "WHERE snapshot_id = ? AND owner_id = ? AND revoked = 0",
                (snapshot_id, owner_id),
            )
        return cursor.rowcount

    def create_monthly_close_cycle(
        self, cycle_id: str, owner_id: str, period: str, name: str,
        financial_workspace_id: str | None, actor_id: str,
        tasks: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO monthly_close_cycles "
                "(id, owner_id, period, name, financial_workspace_id, created_by, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (cycle_id, owner_id, period, name, financial_workspace_id, actor_id, now, now),
            )
            connection.executemany(
                "INSERT INTO monthly_close_tasks "
                "(id, cycle_id, owner_id, task_key, category, title, description, kind, required, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(
                    task["id"], cycle_id, owner_id, task["key"], task["category"],
                    task["title"], task["description"], task["kind"],
                    int(task.get("required", True)), now,
                ) for task in tasks],
            )
            connection.execute(
                "INSERT INTO monthly_close_events "
                "(cycle_id, owner_id, actor_id, event_type, details_json, created_at) "
                "VALUES (?, ?, ?, 'created', ?, ?)",
                (cycle_id, owner_id, actor_id, json.dumps({"period": period}), now),
            )
        return self.get_monthly_close_cycle(cycle_id, owner_id)

    def get_monthly_close_cycle(self, cycle_id: str,
                                owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT c.*, count(t.id) AS task_count, "
                "sum(CASE WHEN t.required = 1 THEN 1 ELSE 0 END) AS required_count, "
                "sum(CASE WHEN t.required = 1 AND t.status IN ('passed','completed') THEN 1 ELSE 0 END) AS completed_required, "
                "sum(CASE WHEN t.required = 1 AND t.status = 'failed' THEN 1 ELSE 0 END) AS failed_required "
                "FROM monthly_close_cycles c LEFT JOIN monthly_close_tasks t ON t.cycle_id = c.id "
                "WHERE c.id = ? AND c.owner_id = ? GROUP BY c.id", (cycle_id, owner_id),
            ).fetchone()
        return self._monthly_close_cycle_row(row) if row else None

    def list_monthly_close_cycles(self, owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT c.*, count(t.id) AS task_count, "
                "sum(CASE WHEN t.required = 1 THEN 1 ELSE 0 END) AS required_count, "
                "sum(CASE WHEN t.required = 1 AND t.status IN ('passed','completed') THEN 1 ELSE 0 END) AS completed_required, "
                "sum(CASE WHEN t.required = 1 AND t.status = 'failed' THEN 1 ELSE 0 END) AS failed_required "
                "FROM monthly_close_cycles c LEFT JOIN monthly_close_tasks t ON t.cycle_id = c.id "
                "WHERE c.owner_id = ? GROUP BY c.id ORDER BY c.period DESC", (owner_id,),
            ).fetchall()
        return [self._monthly_close_cycle_row(row) for row in rows]

    def delete_monthly_close_cycle(self, cycle_id: str,
                                   owner_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT status FROM monthly_close_cycles WHERE id = ? AND owner_id = ?",
                (cycle_id, owner_id),
            ).fetchone()
            if not row or row["status"] != "open":
                return False
            connection.execute(
                "DELETE FROM monthly_close_events WHERE cycle_id = ? AND owner_id = ?",
                (cycle_id, owner_id),
            )
            connection.execute(
                "DELETE FROM monthly_close_tasks WHERE cycle_id = ? AND owner_id = ?",
                (cycle_id, owner_id),
            )
            cursor = connection.execute(
                "DELETE FROM monthly_close_cycles WHERE id = ? AND owner_id = ? AND status = 'open'",
                (cycle_id, owner_id),
            )
        return bool(cursor.rowcount)

    def list_monthly_close_tasks(self, cycle_id: str,
                                 owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM monthly_close_tasks WHERE cycle_id = ? AND owner_id = ? "
                "ORDER BY CASE category WHEN 'Data collection' THEN 1 WHEN 'Reconciliation' THEN 2 "
                "WHEN 'Exceptions' THEN 3 WHEN 'Management review' THEN 4 ELSE 5 END, task_key",
                (cycle_id, owner_id),
            ).fetchall()
        return [self._monthly_close_task_row(row) for row in rows]

    def update_monthly_close_task(
        self, cycle_id: str, owner_id: str, task_key: str, status: str,
        evidence: str, actor_id: str,
    ) -> dict[str, Any] | None:
        now = time.time()
        completed = now if status in {"passed", "completed", "not_applicable"} else None
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE monthly_close_tasks SET status = ?, evidence = ?, completed_by = ?, "
                "completed_at = ?, updated_at = ? WHERE cycle_id = ? AND owner_id = ? AND task_key = ?",
                (status, evidence, actor_id, completed, now, cycle_id, owner_id, task_key),
            )
            if not cursor.rowcount:
                return None
            connection.execute(
                "UPDATE monthly_close_cycles SET updated_at = ? WHERE id = ? AND owner_id = ?",
                (now, cycle_id, owner_id),
            )
        return next((task for task in self.list_monthly_close_tasks(cycle_id, owner_id)
                     if task["task_key"] == task_key), None)

    def set_monthly_close_snapshot(self, cycle_id: str, owner_id: str,
                                   snapshot_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE monthly_close_cycles SET executive_snapshot_id = ?, updated_at = ? "
                "WHERE id = ? AND owner_id = ?",
                (snapshot_id, time.time(), cycle_id, owner_id),
            )
        return self.get_monthly_close_cycle(cycle_id, owner_id) if cursor.rowcount else None

    def transition_monthly_close_cycle(
        self, cycle_id: str, owner_id: str, actor_id: str, from_status: str,
        to_status: str, notes: str = "",
    ) -> dict[str, Any] | None:
        now = time.time()
        submitted_at = now if to_status == "ready_for_review" else None
        approved_at = now if to_status == "approved" else None
        closed_at = now if to_status == "closed" else None
        reviewer_id = actor_id if to_status == "ready_for_review" else ""
        approver_id = actor_id if to_status == "approved" else ""
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE monthly_close_cycles SET status = ?, notes = ?, "
                "submitted_at = coalesce(?, submitted_at), approved_at = coalesce(?, approved_at), closed_at = ?, "
                "reviewer_id = CASE WHEN ? != '' THEN ? ELSE reviewer_id END, "
                "approver_id = CASE WHEN ? != '' THEN ? ELSE approver_id END, updated_at = ? "
                "WHERE id = ? AND owner_id = ? AND status = ?",
                (to_status, notes, submitted_at, approved_at, closed_at,
                 reviewer_id, reviewer_id, approver_id, approver_id, now,
                 cycle_id, owner_id, from_status),
            )
            if not cursor.rowcount:
                return None
            connection.execute(
                "INSERT INTO monthly_close_events "
                "(cycle_id, owner_id, actor_id, event_type, details_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (cycle_id, owner_id, actor_id, f"status:{to_status}",
                 json.dumps({"from": from_status, "to": to_status, "notes": notes}), now),
            )
        return self.get_monthly_close_cycle(cycle_id, owner_id)

    def record_monthly_close_event(self, cycle_id: str, owner_id: str,
                                   actor_id: str, event_type: str,
                                   details: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO monthly_close_events "
                "(cycle_id, owner_id, actor_id, event_type, details_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (cycle_id, owner_id, actor_id, event_type, json.dumps(details), time.time()),
            )

    def list_monthly_close_events(self, cycle_id: str,
                                  owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM monthly_close_events WHERE cycle_id = ? AND owner_id = ? "
                "ORDER BY created_at, id", (cycle_id, owner_id),
            ).fetchall()
        return [{
            "id": row["id"], "actor_id": row["actor_id"],
            "event_type": row["event_type"], "details": json.loads(row["details_json"]),
            "created_at": row["created_at"],
        } for row in rows]

    def record_mapping_evaluation(self, workspace_id: str, owner_id: str, mode: str,
                                  event_type: str, details: dict[str, Any]) -> int:
        if event_type not in {"initial", "correction", "failed"}:
            raise ValueError("Unknown mapping evaluation type.")
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO mapping_evaluations "
                "(workspace_id, owner_id, mode, event_type, details_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (workspace_id, owner_id, mode, event_type, json.dumps(details), time.time()),
            )
        return int(cursor.lastrowid)

    def mapping_reliability_summary(self, owner_id: str | None = None) -> dict[str, Any]:
        with self._connect() as connection:
            query = "SELECT workspace_id, mode, event_type, details_json FROM mapping_evaluations"
            params: tuple[Any, ...] = ()
            if owner_id is not None:
                query += " WHERE owner_id = ?"
                params = (owner_id,)
            rows = connection.execute(query + " ORDER BY id", params).fetchall()

        initial_by_workspace: dict[str, dict[str, Any]] = {}
        corrected_workspaces: set[str] = set()
        corrected_fields: dict[str, int] = {}
        missing_fields: dict[str, int] = {}
        failure_reasons: dict[str, int] = {}
        correction_events = 0
        corrected_field_total = 0
        failed_attempts = 0
        by_mode: dict[str, dict[str, Any]] = {}
        for row in rows:
            details = json.loads(row["details_json"])
            mode = row["mode"]
            mode_item = by_mode.setdefault(mode, {
                "evaluated_workspaces": set(), "complete_on_upload": 0,
                "corrected_workspaces": set(), "failed_attempts": 0,
            })
            if row["event_type"] == "initial":
                if row["workspace_id"] in initial_by_workspace:
                    continue
                initial_by_workspace[row["workspace_id"]] = details
                mode_item["evaluated_workspaces"].add(row["workspace_id"])
                mode_item["complete_on_upload"] += int(bool(details.get("complete")))
                for field in details.get("missing_fields", []):
                    missing_fields[field] = missing_fields.get(field, 0) + 1
            elif row["event_type"] == "correction":
                changed = list(details.get("changed_fields", []))
                if changed:
                    correction_events += 1
                    corrected_workspaces.add(row["workspace_id"])
                    mode_item["corrected_workspaces"].add(row["workspace_id"])
                    corrected_field_total += len(changed)
                    for field in changed:
                        corrected_fields[field] = corrected_fields.get(field, 0) + 1
            elif row["event_type"] == "failed":
                failed_attempts += 1
                mode_item["failed_attempts"] += 1
                reason = str(details.get("reason") or "other")
                failure_reasons[reason] = failure_reasons.get(reason, 0) + 1

        evaluated = len(initial_by_workspace)
        complete = sum(bool(item.get("complete")) for item in initial_by_workspace.values())
        for item in by_mode.values():
            mode_evaluated = len(item["evaluated_workspaces"])
            mode_corrected = len(item["corrected_workspaces"])
            item["evaluated_workspaces"] = mode_evaluated
            item["corrected_workspaces"] = mode_corrected
            item["automatic_complete_rate"] = None if not mode_evaluated else round(
                100.0 * item["complete_on_upload"] / mode_evaluated, 1
            )
            item["manual_correction_rate"] = None if not mode_evaluated else round(
                100.0 * mode_corrected / mode_evaluated, 1
            )
        ranked = lambda values: [
            {"field": key, "count": count}
            for key, count in sorted(values.items(), key=lambda pair: (-pair[1], pair[0]))[:10]
        ]
        return {
            "evaluated_workspaces": evaluated,
            "complete_on_upload": complete,
            "automatic_complete_rate": None if not evaluated else round(100.0 * complete / evaluated, 1),
            "workspaces_manually_corrected": len(corrected_workspaces),
            "manual_correction_rate": None if not evaluated else round(100.0 * len(corrected_workspaces) / evaluated, 1),
            "correction_events": correction_events,
            "corrected_field_total": corrected_field_total,
            "failed_mapping_attempts": failed_attempts,
            "most_corrected_fields": ranked(corrected_fields),
            "most_missing_initial_fields": ranked(missing_fields),
            "failure_reasons": [
                {"reason": key, "count": count}
                for key, count in sorted(failure_reasons.items(), key=lambda pair: (-pair[1], pair[0]))
            ],
            "by_mode": by_mode,
        }

    def mark_first_successful_answer(self, workspace_id: str, owner_id: str,
                                     pilot_run_id: str | None = None) -> dict[str, Any]:
        answered_at = time.time()
        with self._connect() as connection:
            workspace_cursor = connection.execute(
                "UPDATE workspaces SET first_successful_answer_at = ? "
                "WHERE id = ? AND owner_id = ? AND first_successful_answer_at IS NULL",
                (answered_at, workspace_id, owner_id),
            )
            pilot_marked = False
            if pilot_run_id:
                pilot_cursor = connection.execute(
                    "UPDATE pilot_runs SET first_successful_answer_at = ? "
                    "WHERE id = ? AND workspace_id = ? AND owner_id = ? "
                    "AND status = 'active' AND first_successful_answer_at IS NULL",
                    (answered_at, pilot_run_id, workspace_id, owner_id),
                )
                pilot_marked = pilot_cursor.rowcount > 0
        workspace = self.get(workspace_id, owner_id)
        run = self.get_pilot_run(pilot_run_id, owner_id) if pilot_run_id else None
        return {
            "workspace_marked": workspace_cursor.rowcount > 0,
            "pilot_marked": pilot_marked,
            "answered_at": answered_at,
            "upload_to_first_answer_seconds": None if not workspace else self._elapsed(
                workspace["created_at"], workspace["first_successful_answer_at"]
            ),
            "pilot_to_first_answer_seconds": None if not run else self._elapsed(
                run["started_at"], run["first_successful_answer_at"]
            ),
        }

    def first_use_summary(self, owner_id: str | None = None) -> dict[str, Any]:
        with self._connect() as connection:
            workspace_query = (
                "SELECT mode, created_at, first_successful_answer_at FROM workspaces"
            )
            pilot_query = (
                "SELECT mode, started_at, first_successful_answer_at FROM pilot_runs"
            )
            workspace_params: tuple[Any, ...] = ()
            pilot_params: tuple[Any, ...] = ()
            if owner_id is not None:
                workspace_query += " WHERE owner_id = ?"
                pilot_query += " WHERE owner_id = ?"
                workspace_params = (owner_id,)
                pilot_params = (owner_id,)
            workspace_rows = connection.execute(workspace_query, workspace_params).fetchall()
            pilot_rows = connection.execute(pilot_query, pilot_params).fetchall()

        successful_workspaces = [row for row in workspace_rows if row["first_successful_answer_at"] is not None]
        successful_pilots = [row for row in pilot_rows if row["first_successful_answer_at"] is not None]
        upload_seconds = [self._elapsed(row["created_at"], row["first_successful_answer_at"]) for row in successful_workspaces]
        pilot_seconds = [self._elapsed(row["started_at"], row["first_successful_answer_at"]) for row in successful_pilots]
        by_mode: dict[str, dict[str, Any]] = {}
        for row in pilot_rows:
            item = by_mode.setdefault(row["mode"], {"total_runs": 0, "answered_runs": 0, "seconds": []})
            item["total_runs"] += 1
            if row["first_successful_answer_at"] is not None:
                item["answered_runs"] += 1
                item["seconds"].append(self._elapsed(row["started_at"], row["first_successful_answer_at"]))
        for item in by_mode.values():
            item["median_seconds"] = self._median(item.pop("seconds"))
            item["answer_rate"] = round(100.0 * item["answered_runs"] / item["total_runs"], 1)
        return {
            "workspace_count": len(workspace_rows),
            "workspaces_with_successful_answer": len(successful_workspaces),
            "workspaces_without_successful_answer": len(workspace_rows) - len(successful_workspaces),
            "median_upload_to_first_successful_answer_seconds": self._median(upload_seconds),
            "pilot_run_count": len(pilot_rows),
            "pilot_runs_with_successful_answer": len(successful_pilots),
            "pilot_runs_without_successful_answer": len(pilot_rows) - len(successful_pilots),
            "pilot_first_answer_rate": None if not pilot_rows else round(100.0 * len(successful_pilots) / len(pilot_rows), 1),
            "median_pilot_to_first_successful_answer_seconds": self._median(pilot_seconds),
            "by_mode": by_mode,
        }

    @staticmethod
    def _elapsed(started_at: float | None, finished_at: float | None) -> float | None:
        if started_at is None or finished_at is None:
            return None
        return round(max(0.0, float(finished_at) - float(started_at)), 3)

    @staticmethod
    def _median(values: list[float | None]) -> float | None:
        available = [value for value in values if value is not None]
        return None if not available else round(float(statistics.median(available)), 3)

    def list_events(self, limit: int = 50, owner_id: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 200))
        with self._connect() as connection:
            query = "SELECT id, action, workspace_id, details_json, owner_id, created_at FROM audit_events"
            params: tuple[Any, ...] = ()
            if owner_id is not None:
                query += " WHERE owner_id = ?"
                params = (owner_id,)
            rows = connection.execute(query + " ORDER BY id DESC LIMIT ?", (*params, limit)).fetchall()
        return [{
            "id": row["id"], "action": row["action"], "workspace_id": row["workspace_id"],
            "details": json.loads(row["details_json"]), "owner_id": row["owner_id"], "created_at": row["created_at"],
        } for row in rows]

    def record_feedback(self, workspace_id: str, mode: str, question: str,
                        rating: str, notes: str, interpretation: dict[str, Any], owner_id: str = "local",
                        pilot_run_id: str | None = None, pilot_task: str | None = None,
                        review_category: str | None = None,
                        review_term: str | None = None) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO evaluation_feedback "
                "(workspace_id, mode, question, rating, notes, interpretation_json, owner_id, "
                "pilot_run_id, pilot_task, review_category, review_term, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (workspace_id, mode, question, rating, notes, json.dumps(interpretation), owner_id,
                 pilot_run_id, pilot_task, review_category, review_term, time.time()),
            )
            return int(cursor.lastrowid)

    def record_question_event(self, workspace_id: str, owner_id: str, mode: str,
                              question: str, normalized_question: str, family: str,
                              supported: bool, clarification: str,
                              interpretation: dict[str, Any], pilot_run_id: str | None = None) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO question_events "
                "(workspace_id, owner_id, mode, question, normalized_question, family, supported, "
                "clarification, interpretation_json, pilot_run_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (workspace_id, owner_id, mode, question, normalized_question, family, int(supported),
                 clarification, json.dumps(interpretation), pilot_run_id, time.time()),
            )
            return int(cursor.lastrowid)

    def list_question_events(self, limit: int = 10_000,
                             owner_id: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 50_000))
        with self._connect() as connection:
            if owner_id is None:
                rows = connection.execute(
                    "SELECT * FROM question_events ORDER BY id DESC LIMIT ?", (limit,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM question_events WHERE owner_id = ? ORDER BY id DESC LIMIT ?",
                    (owner_id, limit),
                ).fetchall()
        return [{
            "id": row["id"], "workspace_id": row["workspace_id"], "owner_id": row["owner_id"],
            "mode": row["mode"], "question": row["question"],
            "normalized_question": row["normalized_question"], "family": row["family"],
            "supported": bool(row["supported"]), "clarification": row["clarification"],
            "pilot_run_id": row["pilot_run_id"],
            "interpretation": json.loads(row["interpretation_json"]), "created_at": row["created_at"],
        } for row in rows]

    def pilot_scorecard(self, owner_id: str, thresholds: dict[str, dict[str, Any]]) -> dict[str, Any]:
        with self._connect() as connection:
            runs = connection.execute(
                "SELECT * FROM pilot_runs WHERE owner_id = ? ORDER BY started_at", (owner_id,),
            ).fetchall()
            mapping_rows = connection.execute(
                "SELECT workspace_id, mode, event_type, details_json FROM mapping_evaluations "
                "WHERE owner_id = ? ORDER BY id", (owner_id,),
            ).fetchall()
        feedback = [item for item in self.list_feedback(owner_id=owner_id) if item.get("pilot_run_id")]
        questions = [item for item in self.list_question_events(owner_id=owner_id) if item.get("pilot_run_id")]
        run_dicts = [self._pilot_row(row) for row in runs]

        scopes = ["overall", "travel", "financial", "crm", "marketing", "service", "supplier", "workforce", "inventory", "pricing", "payments", "banking", "budget", "reputation", "loyalty"]
        scorecards: dict[str, Any] = {}
        interpretation_categories = {
            "wrong_metric", "wrong_dimension", "wrong_aggregation", "wrong_scope_or_filter",
            "wrong_formula", "terminology_confusion", "unsupported_false_positive", "incomplete_answer",
        }
        for scope in scopes:
            observed_runs = [run for run in run_dicts if scope == "overall" or run["mode"] == scope]
            if not observed_runs and scope != "overall":
                continue
            origin_counts: dict[str, int] = {}
            for run in observed_runs:
                origin = run["data_origin"]
                origin_counts[origin] = origin_counts.get(origin, 0) + 1
            scoped_runs = [
                run for run in observed_runs
                if run["data_origin"] == "real_anonymized" and run["privacy_status"] == "passed"
            ]
            exclusion_reasons: dict[str, int] = {}
            for run in observed_runs:
                if run in scoped_runs:
                    continue
                if run["data_origin"] != "real_anonymized":
                    reason = run["data_origin"]
                else:
                    reason = "privacy_not_verified"
                exclusion_reasons[reason] = exclusion_reasons.get(reason, 0) + 1
            run_ids = {run["id"] for run in scoped_runs}
            workspace_ids = {run["workspace_id"] for run in scoped_runs}
            completed = [run for run in scoped_runs if run["status"] == "completed"]
            completed_ids = {run["id"] for run in completed}

            latest_feedback: dict[tuple[str, str], dict[str, Any]] = {}
            for item in reversed(feedback):
                if item["pilot_run_id"] in completed_ids and item.get("pilot_task"):
                    latest_feedback[(item["pilot_run_id"], item["pilot_task"])] = item
            rated = list(latest_feedback.values())
            scoped_questions = [item for item in questions if item["pilot_run_id"] in run_ids]

            initial: dict[str, dict[str, Any]] = {}
            corrected: set[str] = set()
            for row in mapping_rows:
                if row["workspace_id"] not in workspace_ids:
                    continue
                if row["event_type"] == "initial" and row["workspace_id"] not in initial:
                    initial[row["workspace_id"]] = json.loads(row["details_json"])
                elif row["event_type"] == "correction" and json.loads(row["details_json"]).get("changed_fields"):
                    corrected.add(row["workspace_id"])

            timings = [
                self._elapsed(run["started_at"], run["first_successful_answer_at"])
                for run in completed if run["first_successful_answer_at"] is not None
            ]
            values = {
                "minimum_completed_runs": len(completed),
                "run_completion_rate": None if not scoped_runs else round(100.0 * len(completed) / len(scoped_runs), 1),
                "answer_correct_rate": None if not rated else round(100.0 * sum(item["rating"] == "correct" for item in rated) / len(rated), 1),
                "interpretation_error_rate": None if not rated else round(100.0 * sum(item.get("review_category") in interpretation_categories for item in rated) / len(rated), 1),
                "automatic_mapping_rate": None if not initial else round(100.0 * sum(bool(item.get("complete")) for item in initial.values()) / len(initial), 1),
                "manual_correction_rate": None if not initial else round(100.0 * len(corrected) / len(initial), 1),
                "unsupported_question_rate": None if not scoped_questions else round(100.0 * sum(not item["supported"] for item in scoped_questions) / len(scoped_questions), 1),
                "median_time_to_first_answer_seconds": self._median(timings),
            }
            gates = []
            for key, rule in thresholds.items():
                value = values[key]
                passed = value is not None and (value >= rule["target"] if rule["direction"] == "minimum" else value <= rule["target"])
                gates.append({
                    "metric": key, "value": value, "target": rule["target"],
                    "direction": rule["direction"], "unit": rule["unit"],
                    "status": "not_measured" if value is None else ("pass" if passed else "fail"),
                })
            enough_data = len(completed) >= thresholds["minimum_completed_runs"]["target"]
            release_status = "insufficient_data" if not enough_data else (
                "ready" if all(gate["status"] == "pass" for gate in gates) else "not_ready"
            )
            scorecards[scope] = {
                "release_status": release_status,
                "observed_runs": len(observed_runs),
                "started_runs": len(scoped_runs), "completed_runs": len(completed),
                "excluded_runs": len(observed_runs) - len(scoped_runs),
                "evidence_by_origin": origin_counts,
                "exclusion_reasons": exclusion_reasons,
                "rated_answers": len(rated), "tracked_questions": len(scoped_questions),
                "evaluated_workspaces": len(initial), "gates": gates,
                "blocking_metrics": [gate["metric"] for gate in gates if gate["status"] != "pass"],
            }
        return {"thresholds_version": 1, "scorecards": scorecards}

    def question_coverage_summary(self, owner_id: str | None = None) -> dict[str, Any]:
        items = self.list_question_events(owner_id=owner_id)
        unsupported = [item for item in items if not item["supported"]]
        family_counts: dict[str, int] = {}
        family_examples: dict[str, list[str]] = {}
        question_counts: dict[tuple[str, str, str], dict[str, Any]] = {}
        by_mode: dict[str, dict[str, Any]] = {}
        for item in items:
            mode = by_mode.setdefault(item["mode"], {
                "total_questions": 0, "supported_questions": 0, "unsupported_questions": 0,
            })
            mode["total_questions"] += 1
            mode["supported_questions" if item["supported"] else "unsupported_questions"] += 1
            if item["supported"]:
                continue
            family = item["family"]
            family_counts[family] = family_counts.get(family, 0) + 1
            examples = family_examples.setdefault(family, [])
            if item["question"] not in examples and len(examples) < 3:
                examples.append(item["question"])
            identity = (item["mode"], family, item["normalized_question"])
            entry = question_counts.setdefault(identity, {
                "mode": item["mode"], "family": family, "question": item["question"], "count": 0,
            })
            entry["count"] += 1
        for mode in by_mode.values():
            mode["unsupported_rate"] = round(
                100.0 * mode["unsupported_questions"] / mode["total_questions"], 1
            )
        ranked_families = [{
            "family": family, "count": count,
            "share_of_unsupported": round(100.0 * count / len(unsupported), 1),
            "examples": family_examples[family],
        } for family, count in sorted(family_counts.items(), key=lambda pair: (-pair[1], pair[0]))]
        top_questions = sorted(question_counts.values(), key=lambda item: (-item["count"], item["mode"], item["question"].lower()))[:20]
        return {
            "total_questions": len(items),
            "supported_questions": len(items) - len(unsupported),
            "unsupported_questions": len(unsupported),
            "unsupported_rate": None if not items else round(100.0 * len(unsupported) / len(items), 1),
            "unique_unsupported_questions": len(question_counts),
            "unsupported_families": ranked_families,
            "top_unsupported_questions": top_questions,
            "by_mode": by_mode,
        }

    def list_feedback(self, limit: int = 1_000, owner_id: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 10_000))
        with self._connect() as connection:
            if owner_id is None:
                rows = connection.execute("SELECT * FROM evaluation_feedback ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            else:
                rows = connection.execute("SELECT * FROM evaluation_feedback WHERE owner_id = ? ORDER BY id DESC LIMIT ?", (owner_id, limit)).fetchall()
        return [{
            "id": row["id"], "workspace_id": row["workspace_id"], "mode": row["mode"],
            "question": row["question"], "rating": row["rating"], "notes": row["notes"],
            "review_category": row["review_category"],
            "review_term": row["review_term"],
            "interpretation": json.loads(row["interpretation_json"]), "owner_id": row["owner_id"],
            "pilot_run_id": row["pilot_run_id"], "pilot_task": row["pilot_task"], "created_at": row["created_at"],
        } for row in rows]

    def create_pilot_run(self, run_id: str, workspace_id: str, owner_id: str, mode: str,
                         participant_code: str, business_type: str,
                         data_origin: str = "unspecified", privacy_status: str = "unknown",
                         privacy_flags: list[str] | None = None) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "UPDATE pilot_runs SET status = 'abandoned', completed_at = ? WHERE workspace_id = ? AND owner_id = ? AND status = 'active'",
                (now, workspace_id, owner_id),
            )
            connection.execute(
                "INSERT INTO pilot_runs (id, workspace_id, owner_id, mode, participant_code, business_type, data_origin, privacy_status, privacy_flags_json, consent_confirmed, anonymized_confirmed, status, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 'active', ?)",
                (run_id, workspace_id, owner_id, mode, participant_code, business_type, data_origin,
                 privacy_status, json.dumps(privacy_flags or []), now),
            )
        return self.get_pilot_run(run_id, owner_id)

    def get_pilot_run(self, run_id: str, owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM pilot_runs WHERE id = ? AND owner_id = ?", (run_id, owner_id)
            ).fetchone()
        return self._pilot_row(row) if row else None

    def active_pilot_run(self, workspace_id: str, owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM pilot_runs WHERE workspace_id = ? AND owner_id = ? AND status = 'active' ORDER BY started_at DESC LIMIT 1",
                (workspace_id, owner_id),
            ).fetchone()
        return self._pilot_row(row) if row else None

    def latest_pilot_run(self, workspace_id: str, owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM pilot_runs WHERE workspace_id = ? AND owner_id = ? ORDER BY started_at DESC LIMIT 1",
                (workspace_id, owner_id),
            ).fetchone()
        return self._pilot_row(row) if row else None

    def complete_pilot_run(self, run_id: str, owner_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE pilot_runs SET status = 'completed', completed_at = ? WHERE id = ? AND owner_id = ? AND status = 'active'",
                (time.time(), run_id, owner_id),
            )
        return self.get_pilot_run(run_id, owner_id)

    def pilot_feedback(self, run_id: str, owner_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM evaluation_feedback WHERE pilot_run_id = ? AND owner_id = ? ORDER BY id",
                (run_id, owner_id),
            ).fetchall()
        return [{
            "id": row["id"], "workspace_id": row["workspace_id"], "mode": row["mode"],
            "question": row["question"], "rating": row["rating"], "notes": row["notes"],
            "review_category": row["review_category"],
            "review_term": row["review_term"],
            "interpretation": json.loads(row["interpretation_json"]), "owner_id": row["owner_id"],
            "pilot_run_id": row["pilot_run_id"], "pilot_task": row["pilot_task"], "created_at": row["created_at"],
        } for row in rows]

    def feedback_summary(self, owner_id: str | None = None) -> dict[str, Any]:
        items = self.list_feedback(limit=10_000, owner_id=owner_id)
        total = len(items)
        correct = sum(item["rating"] == "correct" for item in items)
        needs_review = total - correct
        by_mode: dict[str, dict[str, int]] = {}
        review_metrics: dict[str, int] = {}
        review_categories: dict[str, int] = {}
        interpretation_error_categories = {
            "wrong_metric", "wrong_dimension", "wrong_aggregation", "wrong_scope_or_filter",
            "wrong_formula", "terminology_confusion", "unsupported_false_positive", "incomplete_answer",
        }
        interpretation_error_count = 0
        categorized_review_count = 0
        terminology_terms: dict[str, dict[str, Any]] = {}
        terminology_by_mode: dict[str, dict[str, int]] = {}
        for item in items:
            mode = by_mode.setdefault(item["mode"], {
                "total": 0, "correct": 0, "needs_review": 0, "interpretation_errors": 0,
            })
            mode["total"] += 1
            mode[item["rating"]] += 1
            if item["rating"] == "needs_review":
                metric = str(item["interpretation"].get("metric") or item["interpretation"].get("diagnosis") or "unclassified")
                review_metrics[metric] = review_metrics.get(metric, 0) + 1
                category = item.get("review_category") or "uncategorized"
                review_categories[category] = review_categories.get(category, 0) + 1
                if category != "uncategorized":
                    categorized_review_count += 1
                if category in interpretation_error_categories:
                    interpretation_error_count += 1
                    mode["interpretation_errors"] += 1
                if category == "terminology_confusion" and item.get("review_term"):
                    term = item["review_term"]
                    identity = term.casefold()
                    term_entry = terminology_terms.setdefault(identity, {"term": term, "count": 0})
                    term_entry["count"] += 1
                    mode_terms = terminology_by_mode.setdefault(item["mode"], {})
                    mode_terms[identity] = mode_terms.get(identity, 0) + 1
        top_review_metrics = [
            {"metric": metric, "count": count}
            for metric, count in sorted(review_metrics.items(), key=lambda pair: (-pair[1], pair[0]))[:10]
        ]
        regression_candidate_count = len({
            (item["mode"], item["question"].strip().lower())
            for item in items if item["rating"] == "correct"
        })
        return {
            "total": total, "correct": correct, "needs_review": needs_review,
            "correct_rate": None if not total else 100.0 * correct / total,
            "needs_review_rate": None if not total else 100.0 * needs_review / total,
            "categorized_review_count": categorized_review_count,
            "uncategorized_review_count": needs_review - categorized_review_count,
            "interpretation_error_count": interpretation_error_count,
            "interpretation_error_rate": None if not total else 100.0 * interpretation_error_count / total,
            "review_categories": [
                {"category": category, "count": count}
                for category, count in sorted(review_categories.items(), key=lambda pair: (-pair[1], pair[0]))
            ],
            "terminology": {
                "confusion_count": review_categories.get("terminology_confusion", 0),
                "identified_term_count": sum(item["count"] for item in terminology_terms.values()),
                "unidentified_term_count": review_categories.get("terminology_confusion", 0)
                - sum(item["count"] for item in terminology_terms.values()),
                "terms": sorted(terminology_terms.values(), key=lambda item: (-item["count"], item["term"].lower())),
                "by_mode": {
                    mode_name: [
                        {"term": terminology_terms[identity]["term"], "count": count}
                        for identity, count in sorted(
                            terms.items(),
                            key=lambda pair: (-pair[1], terminology_terms[pair[0]]["term"].lower()),
                        )
                    ]
                    for mode_name, terms in terminology_by_mode.items()
                },
            },
            "by_mode": by_mode, "top_review_metrics": top_review_metrics,
            "regression_candidate_count": regression_candidate_count,
            "first_use": self.first_use_summary(owner_id),
            "mapping_reliability": self.mapping_reliability_summary(owner_id),
            "question_coverage": self.question_coverage_summary(owner_id),
        }

    def create_team(self, team_id: str, owner_id: str, name: str) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO teams (id, owner_id, name, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (team_id, owner_id, name, now, now),
            )
            connection.execute(
                "INSERT INTO team_memberships (team_id, user_id, role, created_at, updated_at) "
                "VALUES (?, ?, 'admin', ?, ?)", (team_id, owner_id, now, now),
            )
        return self.get_team(team_id, owner_id)

    def get_team(self, team_id: str, user_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT t.*, m.role, "
                "(SELECT count(*) FROM team_memberships x WHERE x.team_id = t.id) AS member_count, "
                "(SELECT count(*) FROM workspaces w WHERE w.team_id = t.id) AS workspace_count "
                "FROM teams t JOIN team_memberships m ON m.team_id = t.id "
                "WHERE t.id = ? AND m.user_id = ?", (team_id, user_id),
            ).fetchone()
        return self._team_row(row) if row else None

    def list_teams(self, user_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT t.*, m.role, "
                "(SELECT count(*) FROM team_memberships x WHERE x.team_id = t.id) AS member_count, "
                "(SELECT count(*) FROM workspaces w WHERE w.team_id = t.id) AS workspace_count "
                "FROM teams t JOIN team_memberships m ON m.team_id = t.id "
                "WHERE m.user_id = ? ORDER BY t.updated_at DESC", (user_id,),
            ).fetchall()
        return [self._team_row(row) for row in rows]

    def list_team_members(self, team_id: str, user_id: str) -> list[dict[str, Any]]:
        if not self.get_team(team_id, user_id):
            return []
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT user_id, role, created_at, updated_at FROM team_memberships "
                "WHERE team_id = ? ORDER BY role, user_id", (team_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_team_member(self, team_id: str, user_id: str, role: str) -> dict[str, Any]:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO team_memberships (team_id, user_id, role, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(team_id, user_id) DO UPDATE SET "
                "role = excluded.role, updated_at = excluded.updated_at",
                (team_id, user_id, role, now, now),
            )
            connection.execute("UPDATE teams SET updated_at = ? WHERE id = ?", (now, team_id))
            row = connection.execute(
                "SELECT user_id, role, created_at, updated_at FROM team_memberships "
                "WHERE team_id = ? AND user_id = ?", (team_id, user_id),
            ).fetchone()
        return dict(row)

    def remove_team_member(self, team_id: str, user_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM team_memberships WHERE team_id = ? AND user_id = ?", (team_id, user_id),
            )
            connection.execute("UPDATE teams SET updated_at = ? WHERE id = ?", (time.time(), team_id))
        return bool(cursor.rowcount)

    def delete_team(self, team_id: str, owner_id: str) -> dict[str, Any] | None:
        team = self.get_team(team_id, owner_id)
        if not team or team["owner_id"] != owner_id:
            return None
        with self._connect() as connection:
            connection.execute("UPDATE workspaces SET team_id = NULL WHERE team_id = ?", (team_id,))
            connection.execute("DELETE FROM team_memberships WHERE team_id = ?", (team_id,))
            connection.execute("DELETE FROM teams WHERE id = ?", (team_id,))
        return team

    def assign_workspace_team(self, workspace_id: str, team_id: str | None) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE workspaces SET team_id = ?, updated_at = ? WHERE id = ?",
                (team_id, time.time(), workspace_id),
            )
            if team_id:
                connection.execute("UPDATE teams SET updated_at = ? WHERE id = ?", (time.time(), team_id))

    def workspace_role(self, workspace_id: str, user_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT CASE WHEN w.owner_id = ? THEN 'admin' ELSE m.role END AS access_role "
                "FROM workspaces w LEFT JOIN team_memberships m "
                "ON m.team_id = w.team_id AND m.user_id = ? "
                "WHERE w.id = ? AND (w.owner_id = ? OR m.user_id IS NOT NULL)",
                (user_id, user_id, workspace_id, user_id),
            ).fetchone()
        return row["access_role"] if row else None

    def get(self, workspace_id: str, owner_id: str | None = None) -> dict[str, Any] | None:
        with self._connect() as connection:
            if owner_id is None:
                row = connection.execute(
                    "SELECT w.*, t.name AS team_name, 'admin' AS access_role FROM workspaces w "
                    "LEFT JOIN teams t ON t.id = w.team_id WHERE w.id = ?", (workspace_id,),
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT w.*, t.name AS team_name, "
                    "CASE WHEN w.owner_id = ? THEN 'admin' ELSE m.role END AS access_role "
                    "FROM workspaces w LEFT JOIN teams t ON t.id = w.team_id "
                    "LEFT JOIN team_memberships m ON m.team_id = w.team_id AND m.user_id = ? "
                    "WHERE w.id = ? AND (w.owner_id = ? OR m.user_id IS NOT NULL)",
                    (owner_id, owner_id, workspace_id, owner_id),
                ).fetchone()
        return self._row(row) if row else None

    def list(self, limit: int = 20, owner_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as connection:
            if owner_id is None:
                rows = connection.execute(
                    "SELECT w.*, t.name AS team_name, 'admin' AS access_role FROM workspaces w "
                    "LEFT JOIN teams t ON t.id = w.team_id ORDER BY w.updated_at DESC LIMIT ?", (limit,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT w.*, t.name AS team_name, "
                    "CASE WHEN w.owner_id = ? THEN 'admin' ELSE m.role END AS access_role "
                    "FROM workspaces w LEFT JOIN teams t ON t.id = w.team_id "
                    "LEFT JOIN team_memberships m ON m.team_id = w.team_id AND m.user_id = ? "
                    "WHERE w.owner_id = ? OR m.user_id IS NOT NULL "
                    "ORDER BY w.updated_at DESC LIMIT ?", (owner_id, owner_id, owner_id, limit),
                ).fetchall()
        return [self._row(row) for row in rows]

    def list_older_than(self, cutoff: float) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM workspaces WHERE updated_at < ? ORDER BY updated_at ASC",
                (cutoff,),
            ).fetchall()
        return [self._row(row) for row in rows]

    def storage_summary(self, owner_id: str | None = None) -> dict[str, Any]:
        with self._connect() as connection:
            if owner_id is None:
                rows = connection.execute("SELECT file_path FROM workspaces").fetchall()
                delivery_rows = connection.execute("SELECT artifact_path FROM report_deliveries").fetchall()
                executive_delivery_rows = connection.execute(
                    "SELECT artifact_path FROM executive_deliveries"
                ).fetchall()
            else:
                rows = connection.execute("SELECT file_path FROM workspaces WHERE owner_id = ?", (owner_id,)).fetchall()
                delivery_rows = connection.execute(
                    "SELECT artifact_path FROM report_deliveries WHERE owner_id = ?", (owner_id,),
                ).fetchall()
                executive_delivery_rows = connection.execute(
                    "SELECT artifact_path FROM executive_deliveries WHERE owner_id = ?", (owner_id,),
                ).fetchall()
        files = [Path(row["file_path"]) for row in rows]
        files.extend(Path(row["artifact_path"]) for row in delivery_rows)
        files.extend(Path(row["artifact_path"]) for row in executive_delivery_rows)
        return {
            "workspace_count": len(rows),
            "stored_bytes": sum(path.stat().st_size for path in files if path.exists()),
            "encryption_enabled": self.encryption_enabled,
        }

    def delete(self, workspace_id: str, owner_id: str | None = None) -> dict[str, Any] | None:
        workspace = self.get(workspace_id, owner_id=owner_id)
        if not workspace:
            return None
        with self._connect() as connection:
            artifact_rows = connection.execute(
                "SELECT artifact_path FROM report_deliveries WHERE workspace_id = ?", (workspace_id,),
            ).fetchall()
            connection.execute("DELETE FROM report_deliveries WHERE workspace_id = ?", (workspace_id,))
            connection.execute("DELETE FROM dashboard_items WHERE workspace_id = ?", (workspace_id,))
            connection.execute("DELETE FROM report_schedules WHERE workspace_id = ?", (workspace_id,))
            connection.execute("DELETE FROM saved_reports WHERE workspace_id = ?", (workspace_id,))
            connection.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,))
        for artifact in artifact_rows:
            Path(artifact["artifact_path"]).unlink(missing_ok=True)
        try:
            Path(workspace["file_path"]).unlink()
        except FileNotFoundError:
            pass
        for runtime in self.runtime_dir.glob(f"{workspace_id}.*"):
            try:
                runtime.unlink()
            except FileNotFoundError:
                pass
        return workspace

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        return {
            "id": row["id"], "mode": row["mode"], "filename": row["filename"],
            "file_path": row["file_path"], "mapping": json.loads(row["mapping_json"]),
            "settings": json.loads(row["settings_json"]),
            "owner_id": row["owner_id"],
            "team_id": row["team_id"] if "team_id" in keys else None,
            "team_name": row["team_name"] if "team_name" in keys else None,
            "access_role": row["access_role"] if "access_role" in keys else None,
            "first_successful_answer_at": row["first_successful_answer_at"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    @staticmethod
    def _team_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "owner_id": row["owner_id"], "name": row["name"],
            "role": row["role"], "member_count": row["member_count"],
            "workspace_count": row["workspace_count"], "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _pilot_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "workspace_id": row["workspace_id"], "owner_id": row["owner_id"],
            "mode": row["mode"], "participant_code": row["participant_code"],
            "business_type": row["business_type"], "consent_confirmed": bool(row["consent_confirmed"]),
            "data_origin": row["data_origin"],
            "privacy_status": row["privacy_status"],
            "privacy_flags": json.loads(row["privacy_flags_json"]),
            "anonymized_confirmed": bool(row["anonymized_confirmed"]), "status": row["status"],
            "started_at": row["started_at"], "completed_at": row["completed_at"],
            "first_successful_answer_at": row["first_successful_answer_at"],
        }

    @staticmethod
    def _saved_report_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "workspace_id": row["workspace_id"],
            "workspace_filename": row["workspace_filename"], "owner_id": row["owner_id"],
            "name": row["name"], "mode": row["mode"],
            "filters": json.loads(row["filters_json"]), "run_count": row["run_count"],
            "last_run_at": row["last_run_at"], "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _schedule_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "saved_report_id": row["saved_report_id"],
            "saved_report_name": row["saved_report_name"], "workspace_id": row["workspace_id"],
            "owner_id": row["owner_id"], "cadence": row["cadence"],
            "time_of_day": row["time_of_day"], "timezone": row["timezone"],
            "weekday": row["weekday"], "day_of_month": row["day_of_month"],
            "enabled": bool(row["enabled"]), "next_run_at": row["next_run_at"],
            "last_run_at": row["last_run_at"], "last_status": row["last_status"],
            "last_error": row["last_error"], "run_count": row["run_count"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    @staticmethod
    def _delivery_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "saved_report_id": row["saved_report_id"],
            "saved_report_name": row["saved_report_name"], "workspace_id": row["workspace_id"],
            "owner_id": row["owner_id"], "artifact_path": row["artifact_path"],
            "filename": row["filename"], "expires_at": row["expires_at"],
            "max_downloads": row["max_downloads"], "download_count": row["download_count"],
            "revoked": bool(row["revoked"]), "created_at": row["created_at"],
            "last_download_at": row["last_download_at"],
        }

    @staticmethod
    def _distribution_intelligence_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "owner_id": row["owner_id"], "kind": row["kind"],
            "name": row["name"], "key_label": row["key_label"],
            "payload": json.loads(row["payload_json"]),
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    @staticmethod
    def _white_label_portal_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "owner_id": row["owner_id"], "name": row["name"],
            "slug": row["slug"], "brand_name": row["brand_name"],
            "tagline": row["tagline"], "logo_path": row["logo_path"],
            "primary_color": row["primary_color"], "accent_color": row["accent_color"],
            "support_email": row["support_email"], "custom_domain": row["custom_domain"],
            "access_mode": row["access_mode"], "status": row["status"],
            "allowed_origins": json.loads(row["allowed_origins_json"]),
            "publication_count": row["publication_count"],
            "active_link_count": row["active_link_count"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    @staticmethod
    def _portal_publication_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "portal_id": row["portal_id"],
            "owner_id": row["owner_id"], "resource_type": row["resource_type"],
            "resource_id": row["resource_id"], "title": row["title"],
            "position": row["position"], "visible": bool(row["visible"]),
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    @staticmethod
    def _portal_access_link_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "portal_id": row["portal_id"],
            "owner_id": row["owner_id"], "label": row["label"],
            "expires_at": row["expires_at"], "max_views": row["max_views"],
            "view_count": row["view_count"], "revoked": bool(row["revoked"]),
            "last_viewed_at": row["last_viewed_at"], "created_at": row["created_at"],
        }

    @staticmethod
    def _dashboard_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "owner_id": row["owner_id"], "name": row["name"],
            "item_count": row["item_count"], "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _dashboard_item_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "dashboard_id": row["dashboard_id"],
            "saved_report_id": row["saved_report_id"], "saved_report_name": row["saved_report_name"],
            "workspace_id": row["workspace_id"], "workspace_filename": row["workspace_filename"],
            "mode": row["mode"], "filters": json.loads(row["filters_json"]),
            "position": row["position"], "snapshot": json.loads(row["snapshot_json"]),
            "last_status": row["last_status"], "last_error": row["last_error"],
            "refreshed_at": row["refreshed_at"], "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _executive_snapshot_row(row: sqlite3.Row,
                                include_payload: bool) -> dict[str, Any]:
        payload = json.loads(row["payload_json"])
        readiness = payload.get("readiness", {})
        constraint = payload.get("constraint", {})
        result = {
            "id": row["id"], "owner_id": row["owner_id"], "name": row["name"],
            "created_at": row["created_at"],
            "primary_constraint": constraint.get("primary", "Not determined"),
            "completed_analyses": readiness.get("completed_analyses", 0),
            "total_analyses": readiness.get("total_analyses", 0),
            "coverage_percent": readiness.get("coverage_percent", 0),
            "review_status": row["review_status"], "reviewed_by": row["reviewed_by"],
            "review_note": row["review_note"], "reviewed_at": row["reviewed_at"],
            "approved_at": row["approved_at"],
            "origin_schedule_id": row["origin_schedule_id"],
        }
        if include_payload:
            result["payload"] = payload
        return result

    @staticmethod
    def _executive_schedule_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "owner_id": row["owner_id"], "name": row["name"],
            "cadence": row["cadence"], "time_of_day": row["time_of_day"],
            "timezone": row["timezone"], "weekday": row["weekday"],
            "day_of_month": row["day_of_month"], "enabled": bool(row["enabled"]),
            "recipient": row["recipient"], "public_base_url": row["public_base_url"],
            "expires_in_days": row["expires_in_days"], "max_downloads": row["max_downloads"],
            "approval_required": bool(row["approval_required"]),
            "next_run_at": row["next_run_at"], "last_run_at": row["last_run_at"],
            "last_status": row["last_status"], "last_error": row["last_error"],
            "run_count": row["run_count"], "latest_snapshot_id": row["latest_snapshot_id"],
            "latest_delivery_id": row["latest_delivery_id"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    @staticmethod
    def _executive_delivery_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "schedule_id": row["schedule_id"],
            "snapshot_id": row["snapshot_id"], "owner_id": row["owner_id"],
            "artifact_path": row["artifact_path"], "filename": row["filename"],
            "expires_at": row["expires_at"], "max_downloads": row["max_downloads"],
            "download_count": row["download_count"], "revoked": bool(row["revoked"]),
            "created_at": row["created_at"], "last_download_at": row["last_download_at"],
        }

    @staticmethod
    def _monthly_close_cycle_row(row: sqlite3.Row) -> dict[str, Any]:
        required = int(row["required_count"] or 0)
        complete = int(row["completed_required"] or 0)
        return {
            "id": row["id"], "owner_id": row["owner_id"], "period": row["period"],
            "name": row["name"], "financial_workspace_id": row["financial_workspace_id"],
            "executive_snapshot_id": row["executive_snapshot_id"], "status": row["status"],
            "notes": row["notes"], "created_by": row["created_by"],
            "reviewer_id": row["reviewer_id"], "approver_id": row["approver_id"],
            "submitted_at": row["submitted_at"], "approved_at": row["approved_at"],
            "closed_at": row["closed_at"], "task_count": int(row["task_count"] or 0),
            "required_count": required, "completed_required": complete,
            "failed_required": int(row["failed_required"] or 0),
            "progress_percent": round(100 * complete / required, 1) if required else 0,
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    @staticmethod
    def _monthly_close_task_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "cycle_id": row["cycle_id"], "task_key": row["task_key"],
            "category": row["category"], "title": row["title"],
            "description": row["description"], "kind": row["kind"],
            "required": bool(row["required"]), "status": row["status"],
            "evidence": row["evidence"], "completed_by": row["completed_by"],
            "completed_at": row["completed_at"], "updated_at": row["updated_at"],
        }
