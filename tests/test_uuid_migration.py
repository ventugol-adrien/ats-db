import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import RFC_4122, UUID

from scripts import _migrate_db, migrate_uuid_ids


JOB_ID = "0123456789abcdef0123456789abcdef"
RESUME_ID = "fedcba9876543210fedcba9876543210"
BASIS_ID = "11111111-1111-4111-8111-111111111111"


class UuidMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "records.sqlite3"
        self.backup = self.path.with_name(self.path.name + ".before-uuid-ids.sqlite3")
        schema = migrate_uuid_ids.SCHEMA.read_text(encoding="utf-8")
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript(schema)
            for table in ("jobs", "resumes"):
                canonical = conn.execute(f"PRAGMA table_info({table})").fetchone()[4]
                schema = schema.replace(f"({canonical})", "(lower(hex(randomblob(16))))")
        self.path.unlink()
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript(schema)
            conn.execute(
                "INSERT INTO jobs (id, modified_date, description, resume, keywords) "
                "VALUES (?, ?, ?, ?, ?)",
                (JOB_ID, "2000-01-01", RESUME_ID, RESUME_ID, '{ "custom": ["kept"] }'),
            )
            conn.execute(
                "INSERT INTO resumes (id, modified_date, job, basis_for_resumes) "
                "VALUES (?, ?, ?, ?)",
                (RESUME_ID, "2001-01-01", JOB_ID, json.dumps([
                    BASIS_ID, RESUME_ID,
                    {RESUME_ID: {"basis": RESUME_ID, "unrelated": "unchanged"}},
                ])),
            )
            conn.execute("INSERT INTO resumes (id) VALUES (?)", (BASIS_ID,))

    def snapshot(self, path: Path) -> dict:
        with closing(sqlite3.connect(path)) as conn:
            return {
                table: conn.execute(
                    f"SELECT rowid, * FROM {table} ORDER BY rowid"
                ).fetchall()
                for table in ("jobs", "resumes")
            }

    def definitions(self, path: Path) -> list:
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute(
                "SELECT type, name, sql FROM sqlite_schema ORDER BY type, name"
            ).fetchall()

    def test_ids_references_defaults_and_exact_backup(self) -> None:
        before = self.snapshot(self.path)
        definitions = self.definitions(self.path)
        self.assertEqual(migrate_uuid_ids.migrate_database(self.path), self.backup)
        self.assertEqual(self.snapshot(self.backup), before)
        self.assertEqual(self.definitions(self.backup), definitions)
        with closing(sqlite3.connect(self.path)) as conn:
            conn.row_factory = sqlite3.Row
            job = dict(conn.execute("SELECT * FROM jobs").fetchone())
            resume = dict(conn.execute("SELECT * FROM resumes ORDER BY rowid").fetchone())
            self.assertEqual(job["id"], str(UUID(JOB_ID)))
            self.assertEqual(UUID(job["id"]).hex, JOB_ID)
            self.assertEqual(resume["id"], str(UUID(RESUME_ID)))
            self.assertEqual(UUID(resume["id"]).hex, RESUME_ID)
            self.assertEqual(job["resume"], resume["id"])
            self.assertEqual(resume["job"], job["id"])
            self.assertEqual(json.loads(resume["basis_for_resumes"]), [
                BASIS_ID, resume["id"],
                {resume["id"]: {"basis": resume["id"], "unrelated": "unchanged"}},
            ])
            self.assertEqual(job["description"], RESUME_ID)
            self.assertEqual(job["keywords"], '{ "custom": ["kept"] }')
            self.assertEqual(job["modified_date"], "2000-01-01")
            self.assertEqual(resume["modified_date"], "2001-01-01")
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            application = conn.execute("SELECT * FROM applications").fetchone()
            self.assertEqual(application["job_id"], job["id"])
            self.assertEqual(application["resume_id"], resume["id"])
            for table in ("jobs", "resumes"):
                generated = conn.execute(
                    f"INSERT INTO {table} DEFAULT VALUES RETURNING id"
                ).fetchone()[0]
                self.assertEqual(str(UUID(generated)), generated)
                self.assertEqual(UUID(generated).version, 4)
                self.assertEqual(UUID(generated).variant, RFC_4122)

    def test_no_op_rerun_does_not_overwrite_backup(self) -> None:
        migrate_uuid_ids.migrate_database(self.path)
        before = self.snapshot(self.path)
        backup = self.backup.read_bytes()
        self.assertIsNone(migrate_uuid_ids.migrate_database(self.path))
        self.assertEqual(self.snapshot(self.path), before)
        self.assertEqual(self.backup.read_bytes(), backup)

    def test_noncanonical_ids_on_current_schema_are_still_migrated(self) -> None:
        migrate_uuid_ids.migrate_database(self.path)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("INSERT INTO jobs (id) VALUES (?)", ("2" * 32,))
        backup = self.path.with_name("second-backup.sqlite3")
        self.assertEqual(migrate_uuid_ids.migrate_database(self.path, backup), backup)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM jobs WHERE id = ?", (str(UUID("2" * 32)),),
            ).fetchone())

    def test_invalid_or_null_id_aborts_without_changes(self) -> None:
        for value in ("not-a-uuid", None):
            with self.subTest(value=value):
                with closing(sqlite3.connect(self.path)) as conn, conn:
                    conn.execute("INSERT INTO resumes (id) VALUES (?)", (value,))
                before = self.snapshot(self.path)
                with self.assertRaises(_migrate_db.MigrationError):
                    migrate_uuid_ids.migrate_database(self.path)
                self.assertEqual(self.snapshot(self.path), before)
                self.assertFalse(self.backup.exists())
                with closing(sqlite3.connect(self.path)) as conn, conn:
                    conn.execute("DELETE FROM resumes WHERE id IS ?", (value,))

    def test_canonical_collision_aborts_without_changes(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("INSERT INTO jobs (id) VALUES (?)", (str(UUID(JOB_ID)),))
        before = self.snapshot(self.path)
        with self.assertRaisesRegex(_migrate_db.MigrationError, "collide"):
            migrate_uuid_ids.migrate_database(self.path)
        self.assertEqual(self.snapshot(self.path), before)
        self.assertFalse(self.backup.exists())

    def test_json_key_collision_aborts_without_changes(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE resumes SET basis_for_resumes = ? WHERE id = ?", (
                json.dumps({RESUME_ID: "a", str(UUID(RESUME_ID)): "b"}), RESUME_ID,
            ))
        before = self.snapshot(self.path)
        with self.assertRaisesRegex(_migrate_db.MigrationError, "collide"):
            migrate_uuid_ids.migrate_database(self.path)
        self.assertEqual(self.snapshot(self.path), before)
        self.assertFalse(self.backup.exists())

    def test_failure_after_backup_rolls_back_rows_and_schema(self) -> None:
        before = self.snapshot(self.path)
        definitions = self.definitions(self.path)
        with (
            patch("scripts._migrate_db._check_database", side_effect=[
                None, _migrate_db.MigrationError("final check failed"),
            ]),
            self.assertRaisesRegex(_migrate_db.MigrationError, "final check failed"),
        ):
            migrate_uuid_ids.migrate_database(self.path)
        self.assertEqual(self.snapshot(self.path), before)
        self.assertEqual(self.definitions(self.path), definitions)
        self.assertEqual(self.snapshot(self.backup), before)

    def test_existing_backup_is_never_overwritten(self) -> None:
        self.backup.write_bytes(b"existing")
        before = self.snapshot(self.path)
        with self.assertRaises(FileExistsError):
            migrate_uuid_ids.migrate_database(self.path)
        self.assertEqual(self.snapshot(self.path), before)
        self.assertEqual(self.backup.read_bytes(), b"existing")

    def test_custom_indexes_triggers_and_views_survive_without_firing(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript("""
                CREATE TABLE audit (id TEXT);
                CREATE INDEX custom_job_title ON jobs(title);
                CREATE TRIGGER custom_job_audit AFTER UPDATE ON jobs
                BEGIN INSERT INTO audit VALUES (NEW.id); END;
                CREATE VIEW custom_job_ids AS SELECT id FROM jobs;
            """)
        migrate_uuid_ids.migrate_database(self.path)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.assertEqual(conn.execute("SELECT * FROM audit").fetchall(), [])
            self.assertEqual(conn.execute("SELECT * FROM custom_job_ids").fetchall(),
                             [(str(UUID(JOB_ID)),)])
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'custom_job_title'",
            ).fetchone())
            conn.execute("UPDATE jobs SET title = 'Updated'")
            audit = conn.execute("SELECT * FROM audit").fetchall()
            self.assertTrue(audit)
            self.assertTrue(all(row == (str(UUID(JOB_ID)),) for row in audit))

    def test_external_foreign_keys_cannot_be_silently_orphaned(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("CREATE TABLE external (job TEXT REFERENCES jobs(id))")
            conn.execute("INSERT INTO external VALUES (?)", (JOB_ID,))
        before = self.snapshot(self.path)
        with self.assertRaisesRegex(_migrate_db.MigrationError, "Foreign-key"):
            migrate_uuid_ids.migrate_database(self.path)
        self.assertEqual(self.snapshot(self.path), before)
        self.assertEqual(self.snapshot(self.backup), before)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT * FROM external").fetchall(), [(JOB_ID,)])

    def test_standalone_cli(self) -> None:
        result = subprocess.run(
            [sys.executable, str(Path(migrate_uuid_ids.__file__)), str(self.path)],
            text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("UUID migration complete", result.stdout)
        self.assertTrue(self.backup.exists())


if __name__ == "__main__":
    unittest.main()
