import argparse, sys, os
import json
from pydantic import JsonValue, TypeAdapter
from ats_db.db import Updates
from ats_db.resumes import (
    read_resume,
    insert_resume,
    delete_resume,
    update_resume,
    get_resumes,
)
from ats_db.jobs import read_job, insert_job, delete_job, update_job, get_jobs


def _input_payload() -> dict[str, object]:
    data = json.loads(sys.argv[2]) if len(sys.argv) > 2 else json.load(sys.stdin)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data


def _updates_payload() -> Updates:
    payload = sys.argv[3] if len(sys.argv) > 3 else sys.stdin.read()
    data = TypeAdapter(Updates | dict[str, JsonValue]).validate_json(
        payload, strict=True
    )
    if isinstance(data, dict):
        return [([key], value) for key, value in data.items()]
    return data


def jobs():
    if sys.argv[1] == "put":
        job_data = _input_payload()
        print(insert_job(job_data))
    elif sys.argv[1] == "patch":
        updates = _updates_payload()
        update_job(sys.argv[2], updates)
    elif sys.argv[1] == "purge":
        print(delete_job(sys.argv[2]))
    elif sys.argv[1] == "list":
        print(get_jobs(page_size=20, offset=0))
    else:
        print(read_job(sys.argv[1]).model_dump_json())


def resumes():
    if sys.argv[1] == "put":
        resume_data = _input_payload()
        print(insert_resume(resume_data))
    elif sys.argv[1] == "patch":
        updates = _updates_payload()
        update_resume(sys.argv[2], updates)
    elif sys.argv[1] == "purge":
        print(delete_resume(sys.argv[2]))
    elif sys.argv[1] == "list":
        print(get_resumes(page_size=20, offset=0))
    else:
        print(read_resume(sys.argv[1]).model_dump_json())
