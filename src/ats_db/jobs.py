from collections.abc import Mapping

from ats_models import (
    Job,
    JobRecord,
    job_from_row,
    job_to_row,
    parse_job_payload,
)

from ats_db.db import (
    Updates,
    paginated,
    read_record,
    insert_record,
    delete_record,
    update_record,
    query,
)


def read_job(job_id: str) -> JobRecord:
    row = read_record("jobs", job_id)
    if row is None:
        raise LookupError(f"Job not found: {job_id!r}")
    return job_from_row(row)


def insert_job(job: Mapping[str, object]) -> str | None:
    payload = Job.model_validate(dict(job)).model_dump(mode="json")
    record = parse_job_payload(payload)
    row = job_to_row(record).model_dump(
        exclude={"id", "entry_date", "modified_date"} - payload.keys()
    )
    return insert_record("jobs", row)


def delete_job(job_id: str) -> None:
    delete_record("jobs", job_id)


def update_job(job_id: str, updates: Updates) -> None:
    if not updates:
        raise ValueError("Cannot update with an empty record")
    record = read_job(job_id)
    for path, value in updates:
        record[path] = value
    JobRecord.model_validate(record.model_dump(warnings=False))
    columns = {path[0] for path, _ in updates if isinstance(path[0], str)}
    row = job_to_row(record).model_dump(include=columns)
    update_record("jobs", job_id, row)


@paginated(1, 20)
def get_jobs(page_size: int, offset: int) -> list[JobRecord]:
    sql = """
    SELECT * FROM jobs
    ORDER BY entry_date DESC
    LIMIT ? OFFSET ?
    """
    rows = query(sql, (page_size, offset))
    return [job_from_row(row) for row in rows]
