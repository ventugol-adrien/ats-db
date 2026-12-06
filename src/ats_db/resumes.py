from collections.abc import Mapping

from ats_models import (
    Resume,
    ResumeRecord,
    parse_resume_payload,
    resume_from_row,
    resume_to_row,
)

from ats_db.db import (
    Updates,
    read_record,
    insert_record,
    delete_record,
    update_record,
    count_records,
    paginated,
    query,
)


def read_resume(resume_id: str) -> ResumeRecord:
    row = read_record("resumes", resume_id)
    if row is None:
        raise LookupError(f"Resume not found: {resume_id!r}")
    return resume_from_row(row)


def insert_resume(resume: Mapping[str, object]) -> str | None:
    payload = Resume.model_validate(dict(resume)).model_dump(mode="json")
    record = parse_resume_payload(payload)
    row = resume_to_row(record).model_dump(
        exclude={"id", "entry_date", "modified_date", "successful"} - payload.keys()
    )
    new_id = insert_record("resumes", row)
    return new_id


def delete_resume(resume_id: str) -> None:
    delete_record("resumes", resume_id)


def update_resume(resume_id: str, updates: Updates) -> None:
    if not updates:
        raise ValueError("Cannot update with an empty record")
    record = read_resume(resume_id)
    for path, value in updates:
        record[path] = value
    ResumeRecord.model_validate(record.model_dump(warnings=False))
    columns = {path[0] for path, _ in updates if isinstance(path[0], str)}
    row = resume_to_row(record).model_dump(include=columns)
    update_record("resumes", resume_id, row)


def count_resumes() -> int:
    return count_records("resumes")


@paginated(1, 20)
def get_resumes(page_size: int, offset: int) -> list[ResumeRecord]:
    sql = """
    SELECT * FROM resumes
    ORDER BY entry_date DESC
    LIMIT ? OFFSET ?
    """
    rows = query(sql, (page_size, offset))
    return [resume_from_row(row) for row in rows]


@paginated(1, 20)
def get_orphaned_resumes(page_size: int, offset: int) -> list[ResumeRecord]:
    sql = """
    SELECT * FROM resumes
    WHERE job IS NULL
    ORDER BY entry_date DESC
    LIMIT ? OFFSET ?
    """
    rows = query(sql, (page_size, offset))
    return [resume_from_row(row) for row in rows]


@paginated(1, 20)
def get_successful_resumes(page_size: int, offset: int) -> list[ResumeRecord]:
    sql = """
    SELECT * FROM resumes
    WHERE successful = 1
    ORDER BY entry_date DESC
    LIMIT ? OFFSET ?
    """
    rows = query(sql, (page_size, offset))
    return [resume_from_row(row) for row in rows]
