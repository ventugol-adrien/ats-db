import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError
from ats_models import application_from_row

from ats_db import cli, db
from ats_db.jobs import delete_job, insert_job, read_job, update_job
from ats_db.resumes import (
    delete_resume,
    get_orphaned_resumes,
    get_successful_resumes,
    insert_resume,
    read_resume,
    update_resume,
)


class CrudTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "records.sqlite3"
        db.close_connection()
        patcher = patch.object(db, "DB", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(db.close_connection)
        conn, _ = db.get_connection()
        db.ensure_schema(conn)
        db.close_connection()

    def job(self, **extras: object) -> dict[str, object]:
        return {
            "company": "Example",
            "title": "Engineer",
            "description": "Build APIs",
            "keywords": {"technologies": ["Python"]},
            **extras,
        }

    def resume(self, **extras: object) -> dict[str, object]:
        return {
            "technologies": {"backend": ["Python"]},
            "skills": [["SQLite"]],
            "positions": [{
                "company": "Example",
                "title": "Engineer",
                "dates": "2024",
                "responsibilities": "Build APIs",
                "contributions": [{"headline": "Built an API", "details": ["Tested"]}],
            }],
            "awards": [{"title": "Award", "description": "Details"}],
            "projects": [{"headline": "Project", "link": "https://example.com"}],
            **extras,
        }

    def row(self, table: str) -> dict[str, object]:
        if table not in {"jobs", "resumes"}:
            raise ValueError(table)
        with sqlite3.connect(self.path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(f"SELECT * FROM {table}").fetchone()
            self.assertIsNotNone(row)
            return dict(row)

    def assert_closed(self) -> None:
        self.assertIsNone(db.CONNECTION)
        self.assertIsNone(db.CURSOR)

    def test_initialization_is_repeatable_and_closes_connection(self) -> None:
        db.read_record("jobs", "missing")
        self.assert_closed()
        with sqlite3.connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)

    def test_job_round_trip_with_generated_metadata(self) -> None:
        job_id = insert_job(self.job())
        self.assert_closed()
        row = self.row("jobs")
        self.assertEqual(job_id, row["id"])
        self.assertRegex(row["id"], r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
        self.assertIsInstance(row["entry_date"], str)
        self.assertIsInstance(row["modified_date"], str)
        self.assertIsInstance(row["keywords"], str)
        self.assertEqual(json.loads(row["keywords"])["technologies"], ["Python"])
        self.assertNotIn("item_json", row)
        record = read_job(row["id"])
        self.assertEqual(record.id, row["id"])
        self.assertEqual(record.entry_date, row["entry_date"])
        self.assertEqual(record.keywords.technologies, ["Python"])
        self.assert_closed()

    def test_resume_round_trip_with_nested_values_and_defaults(self) -> None:
        resume_id = insert_resume(self.resume())
        row = self.row("resumes")
        self.assertEqual(resume_id, row["id"])
        self.assertRegex(row["id"], r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
        self.assertEqual(row["successful"], 0)
        self.assertIsInstance(row["positions"], str)
        self.assertEqual(json.loads(row["skills"]), [["SQLite"]])
        record = read_resume(row["id"])
        self.assertEqual(record.id, row["id"])
        self.assertEqual(record.successful, 0)
        self.assertEqual(record.technologies.backend, ["Python"])
        self.assertEqual(record.positions[0].contributions[0].headline, "Built an API")
        self.assert_closed()

    def test_resume_listings_apply_default_and_requested_pagination(self) -> None:
        for index in range(3):
            insert_resume(
                self.resume(
                    id=f"resume-{index}",
                    successful=True,
                )
            )

        self.assertEqual(
            [resume.id for resume in get_orphaned_resumes()],
            ["resume-0", "resume-1", "resume-2"],
        )
        self.assertEqual(
            [resume.id for resume in get_successful_resumes(2, 1)],
            ["resume-1"],
        )
        self.assertEqual(
            [resume.id for resume in get_successful_resumes(page_size=2)],
            ["resume-0", "resume-1"],
        )

    def test_insert_returns_explicit_text_ids(self) -> None:
        self.assertEqual(insert_job(self.job(id="job-explicit")), "job-explicit")
        self.assertEqual(
            insert_resume(self.resume(id="resume-explicit", job="job-explicit")),
            "resume-explicit",
        )

    def test_explicit_null_id_remains_null(self) -> None:
        self.assertIsNone(insert_job(self.job(id=None)))
        self.assertIsNone(self.row("jobs")["id"])

    def test_metadata_updates_need_no_json_copies(self) -> None:
        insert_job(self.job(id="job-1", modified_date="2000-01-01"))
        insert_resume(self.resume(id="resume-1", modified_date="2000-01-01"))
        with sqlite3.connect(self.path) as conn:
            conn.execute("UPDATE jobs SET title = title WHERE id = 'job-1'")
            conn.execute(
                "UPDATE resumes SET responsibilities = responsibilities "
                "WHERE id = 'resume-1'"
            )
        for table, read in (("jobs", read_job), ("resumes", read_resume)):
            with self.subTest(table=table):
                row = self.row(table)
                self.assertNotIn("item_json", row)
                self.assertNotEqual(row["modified_date"], "2000-01-01")
                record = read(row["id"])
                self.assertEqual(record.modified_date, row["modified_date"])

    def test_application_view_needs_no_json_metadata_copies(self) -> None:
        insert_job(self.job(id="job-1"))
        insert_resume(self.resume(id="resume-1", job="job-1"))
        with sqlite3.connect(self.path) as conn:
            conn.row_factory = sqlite3.Row
            row = dict(conn.execute("SELECT * FROM applications").fetchone())
        application = application_from_row(row)
        self.assertEqual(application.job_item.id, "job-1")
        self.assertEqual(application.resume_item.id, "resume-1")
        self.assertEqual(application.resume_item.successful, 0)

    def test_sql_content_updates_are_authoritative(self) -> None:
        insert_job(self.job(id="job-1"))
        with sqlite3.connect(self.path) as conn:
            conn.execute("UPDATE jobs SET title = 'Different' WHERE id = 'job-1'")
        self.assertEqual(read_job("job-1").title, "Different")

    def test_explicit_metadata_and_defaults_are_preserved(self) -> None:
        insert_resume(self.resume(
            id="resume-1", entry_date="2024-01-01", successful=True,
            basis_for_resumes=["original"],
        ))
        row = self.row("resumes")
        self.assertEqual(row["id"], "resume-1")
        self.assertEqual(row["entry_date"], "2024-01-01")
        self.assertEqual(row["successful"], 1)
        record = read_resume("resume-1")
        self.assertEqual(record.basis_for_resumes, ["original"])
        self.assertEqual(record.successful, 1)

    def test_explicit_null_does_not_activate_default(self) -> None:
        insert_resume(self.resume(id="resume-1", successful=None))
        self.assertIsNone(self.row("resumes")["successful"])
        self.assertIsNone(read_resume("resume-1").successful)

    def test_missing_records_raise_lookup_error(self) -> None:
        for read in (read_job, read_resume):
            with self.subTest(read=read), self.assertRaises(LookupError):
                read("missing")
            self.assert_closed()

    def test_low_level_missing_record_returns_none(self) -> None:
        self.assertIsNone(db.read_record("jobs", "missing"))
        self.assert_closed()

    def test_foreign_keys_block_orphans_and_referenced_job_deletion(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            insert_resume(self.resume(id="orphan", job="missing"))
        self.assert_closed()
        self.assertIsNone(db.read_record("resumes", "orphan"))
        insert_job(self.job(id="job-1"))
        insert_resume(self.resume(id="resume-1", job="job-1"))
        with self.assertRaises(sqlite3.IntegrityError):
            delete_job("job-1")
        self.assert_closed()
        self.assertEqual(read_job("job-1").id, "job-1")
        delete_resume("resume-1")
        delete_job("job-1")
        self.assertIsNone(db.read_record("jobs", "job-1"))
        self.assertIsNone(db.read_record("resumes", "resume-1"))

    def test_foreign_keys_enabled_on_each_connection(self) -> None:
        for _ in range(2):
            conn, _ = db.get_connection()
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            db.close_connection()

    def test_invalid_table_identifiers_are_rejected(self) -> None:
        for table in ("jobs; DROP TABLE resumes; --", "unknown"):
            for operation in (
                lambda: db.read_record(table, "id"),
                lambda: db.insert_record(table, {"keywords": "{}"}),
                lambda: db.delete_record(table, "id"),
            ):
                with self.subTest(table=table), self.assertRaises(ValueError):
                    operation()
                self.assert_closed()

    def test_invalid_columns_and_empty_records_are_rejected(self) -> None:
        for record in (
            {},
            {"keywords": "{}", "unknown": "value"},
            {"keywords": "{}", 'id") VALUES (?); --': "value"},
            {"item_json": "{}"},
        ):
            with self.subTest(record=record), self.assertRaises(ValueError):
                db.insert_record("jobs", record)
            self.assert_closed()

    def test_extra_payload_fields_are_rejected(self) -> None:
        extra = 'custom"); DROP TABLE jobs; --'
        with self.assertRaisesRegex(ValueError, "SQL columns"):
            insert_job(self.job(id="job-1", **{extra: {"kept": True}}))
        self.assertIsNone(db.read_record("jobs", "job-1"))

    def test_nested_json_extra_fields_are_preserved(self) -> None:
        insert_resume(self.resume(
            id="resume-1",
            technologies={"backend": ["Python"], "custom": {"kept": True}},
        ))
        record = read_resume("resume-1")
        self.assertEqual(record.technologies.model_extra["custom"], {"kept": True})

    def test_record_ids_are_parameterized(self) -> None:
        insert_job(self.job(id="job-1"))
        malicious_id = "' OR 1=1 --"
        self.assertIsNone(db.read_record("jobs", malicious_id))
        with self.assertRaises(LookupError):
            delete_job(malicious_id)
        self.assertEqual(read_job("job-1").id, "job-1")

    def test_invalid_content_is_rejected_before_insert(self) -> None:
        with self.assertRaises(ValidationError):
            insert_job(self.job(title=123))
        with self.assertRaises(ValidationError):
            insert_resume(self.resume(skills=123))
        with sqlite3.connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM resumes").fetchone()[0], 0)

    def test_failed_insert_rolls_back_and_connection_can_be_reused(self) -> None:
        insert_job(self.job(id="job-1"))
        with self.assertRaises(sqlite3.IntegrityError):
            insert_job(self.job(id="job-1"))
        self.assert_closed()
        insert_job(self.job(id="job-2"))
        self.assertEqual(read_job("job-2").id, "job-2")

    def test_invalid_json_payload_is_rejected_by_database(self) -> None:
        with self.assertRaises(sqlite3.DatabaseError):
            db.insert_record("jobs", {"keywords": "[]"})
        self.assert_closed()

    def test_json_provenance_scalars_round_trip(self) -> None:
        for index, value in enumerate(("source-id", 42, False, ["original"], {"id": "source"})):
            resume_id = f"resume-{index}"
            insert_resume(self.resume(id=resume_id, basis_for_resumes=value))
            self.assertEqual(read_resume(resume_id).basis_for_resumes, value)

    def test_resume_update_persists_nested_paths_and_metadata(self) -> None:
        insert_resume(self.resume(id="resume-1", modified_date="2000-01-01"))
        before = self.row("resumes")
        update_resume("resume-1", [
            (["positions", 0, "contributions", 0, "headline"], "Updated"),
            (["technologies", "backend", 0], "Go"),
            (["skills", 0, 0], "PostgreSQL"),
            (["contact", "custom"], {"visible": True}),
            (["successful"], True),
            (["responsibilities"], None),
        ])
        self.assert_closed()
        record = read_resume("resume-1")
        self.assertEqual(record.positions[0].contributions[0].headline, "Updated")
        self.assertEqual(record.technologies.backend, ["Go"])
        self.assertEqual(record.skills, [["PostgreSQL"]])
        self.assertEqual(record.contact.model_extra["custom"], {"visible": True})
        self.assertEqual(record.successful, 1)
        self.assertIsNone(record.responsibilities)
        after = self.row("resumes")
        self.assertNotEqual(after["modified_date"], before["modified_date"])
        for column in ("id", "entry_date", "awards", "projects", "education"):
            self.assertEqual(after[column], before[column])

    def test_job_update_supports_sequential_changes_and_null_sections(self) -> None:
        insert_job(self.job(id="job-1", keywords=None))
        keywords = {"technologies": ["Python"]}
        update_job("job-1", [
            (["title"], "Senior Engineer"),
            (["keywords"], keywords),
            (["keywords", "technologies", 0], "Go"),
        ])
        self.assertEqual(keywords, {"technologies": ["Python"]})
        self.assertEqual(read_job("job-1").title, "Senior Engineer")
        self.assertEqual(read_job("job-1").keywords.technologies, ["Go"])
        self.assert_closed()

    def test_record_update_rejects_invalid_paths_without_writing(self) -> None:
        insert_resume(self.resume(id="resume-1"))
        before = self.row("resumes")
        for path in (
            [], ["unknown"], ['id" = NULL; --'], [0], [True],
            ["positions", "0"], ["positions", 99],
            ["positions", 0, "missing", "value"],
            ["responsibilities", "value"],
        ):
            with self.subTest(path=path), self.assertRaises((ValueError, TypeError, IndexError, AttributeError)):
                update_resume("resume-1", [
                    (["responsibilities"], "Must roll back"), (path, "invalid"),
                ])
            self.assertEqual(self.row("resumes"), before)
            self.assert_closed()
        with self.assertRaises(ValueError):
            update_resume("resume-1", [])

    def test_record_update_validates_content_and_rolls_back_foreign_keys(self) -> None:
        insert_resume(self.resume(id="resume-1"))
        before = self.row("resumes")
        for path, value, error in (
            (["skills", 0, 0], 123, ValidationError),
            (["successful"], "yes", ValidationError),
            (["job"], "missing", sqlite3.IntegrityError),
        ):
            with self.subTest(path=path), self.assertRaises(error):
                update_resume("resume-1", [
                    (["responsibilities"], "Must roll back"), (path, value),
                ])
            self.assertEqual(self.row("resumes"), before)
            self.assert_closed()
        update_resume("resume-1", [(["successful"], True)])
        self.assertEqual(read_resume("resume-1").successful, 1)

    def test_record_update_missing_and_invalid_tables(self) -> None:
        for update in (update_resume, update_job):
            with self.subTest(update=update), self.assertRaises(LookupError):
                update("missing", [(["id"], "new-id")])
            self.assert_closed()
        with self.assertRaises(ValueError):
            db.update_record("unknown", "missing", {"title": "Updated"})
        self.assert_closed()

    def test_record_update_preserves_untouched_json_encodings(self) -> None:
        db.insert_record("resumes", {
            "id": "resume-1", "skills": '[ "Python" ]',
            "awards": '[["Award", "Details"]]', "positions": None,
        })
        before = self.row("resumes")
        update_resume("resume-1", [(["successful"], True)])
        after = self.row("resumes")
        for column in ("skills", "awards", "positions"):
            self.assertEqual(after[column], before[column])

    def test_record_update_parameterizes_values_and_ids(self) -> None:
        insert_job(self.job(id="job-1"))
        title = 'Updated", description = NULL; --'
        db.update_record("jobs", "job-1", {"title": title})
        self.assertEqual(read_job("job-1").title, title)
        with self.assertRaises(LookupError):
            db.update_record("jobs", "' OR 1=1 --", {"title": "Changed"})
        self.assertEqual(read_job("job-1").title, title)

    def test_record_update_id_still_refreshes_timestamp(self) -> None:
        insert_job(self.job(id="job-1", modified_date="2000-01-01"))
        update_job("job-1", [(["id"], "job-2")])
        self.assertIsNone(db.read_record("jobs", "job-1"))
        self.assertEqual(read_job("job-2").id, "job-2")
        self.assertNotEqual(read_job("job-2").modified_date, "2000-01-01")

    def test_record_update_does_not_create_intermediate_containers(self) -> None:
        insert_job(self.job(id="job-1", keywords=None))
        before = self.row("jobs")
        with self.assertRaises(TypeError):
            update_job("job-1", [(["keywords", "technologies", 0], "Go")])
        self.assertEqual(self.row("jobs"), before)
        self.assert_closed()

    def test_read_returns_independent_models_without_writing(self) -> None:
        insert_resume(self.resume(id="resume-1"))
        insert_job(self.job(id="job-1"))
        for table, read, record_id, path, value in (
            ("resumes", read_resume, "resume-1", ["skills", 0, 0], "Go"),
            ("jobs", read_job, "job-1", ["title"], "Senior Engineer"),
        ):
            with self.subTest(table=table):
                before = self.row(table)
                record = read(record_id)
                original = record[path]
                record[path] = value
                self.assertEqual(record[path], value)
                self.assertEqual(read(record_id)[path], original)
                self.assertEqual(self.row(table), before)
                self.assert_closed()

    def test_low_level_update_rejects_empty_and_unknown_columns(self) -> None:
        insert_job(self.job(id="job-1"))
        before = self.row("jobs")
        for updates in ({}, {"unknown": "value"}, {'id" = NULL; --': "value"}):
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                db.update_record("jobs", "job-1", updates)
            self.assertEqual(self.row("jobs"), before)
            self.assert_closed()

    def test_cli_patch_persists_nested_updates_from_argument_and_stdin(self) -> None:
        for name, insert, read, payload, path in (
            ("jobs", insert_job, read_job, self.job(), ["keywords", "technologies", 0]),
            ("resumes", insert_resume, read_resume, self.resume(), ["technologies", "backend", 0]),
        ):
            for from_stdin in (False, True):
                with self.subTest(name=name, from_stdin=from_stdin):
                    record_id = f"{name}-{from_stdin}"
                    insert({**payload, "id": record_id})
                    updates = json.dumps([[path, "Python3"]])
                    argv = [name, "patch", record_id]
                    if not from_stdin:
                        argv.append(updates)
                    with (
                        patch("sys.argv", argv),
                        patch("sys.stdin", io.StringIO(updates)),
                    ):
                        getattr(cli, name)()
                    self.assertEqual(read(record_id)[path], "Python3")
                    self.assert_closed()


if __name__ == "__main__":
    unittest.main()
