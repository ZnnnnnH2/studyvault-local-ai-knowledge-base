"""Bounded transfer views and counts for a multi-file import job."""
from __future__ import annotations


def candidate_status(candidate):
    return "UNALIGNED" if candidate.get("needs_alignment") else candidate["status"]


def candidate_page(candidates, offset, limit, status="", query=""):
    needle = query.casefold().strip()
    matches = (row for row in candidates
               if (not status or candidate_status(row) == status)
               and (not needle or needle in row["file_name"].casefold() or needle in row.get("title", "").casefold()))
    page, total = [], 0
    for row in matches:
        if total >= offset and (limit is None or len(page) < limit):
            page.append({k: v for k, v in row.items() if k != "parsed" and not k.startswith("_")})
        total += 1
    return {"candidates": page, "total": total, "offset": offset}


def reset_counts(task, candidates, retained=()):
    files = {}
    for index in task["_selection"]:
        row = candidates[index]
        file = files.setdefault(row["file_index"], {"file_index":row["file_index"], "file_name":row.get("archive_name",row["file_name"]),
                                "total":0, "processed":0, "imported":0, "skipped":0, "failed":0})
        file["total"] += 1
    task.update(processed=0, imported=0, skipped=0, failed=0, updated=0, added_messages=0, results=[],
                cancel_requested=False, current_file="", current_title="", current_file_index=None, _files=files)
    for outcome in retained:
        add_outcome(task, outcome)


def add_outcome(task, outcome):
    counter = {"SUCCESS":"imported", "SKIPPED":"skipped", "FAILED":"failed"}[outcome["status"]]
    task[counter] += 1
    task["processed"] += 1
    file = task["_files"][outcome["file_index"]]
    file[counter] += 1
    file["processed"] += 1
    task["added_messages"] += outcome.get("messages", 0)
    if outcome.get("result_code") == "UPDATED":
        task["updated"] += 1
    task["results"].append(outcome)


def public_task(task, compact):
    data = {k:v for k,v in task.items() if not k.startswith("_") and k not in {"database","results"}}
    # Outcomes are immutable after insertion. Return a new list while the job
    # lock is held. A poll from the UI needs only the last few visible rows.
    data["results"] = list(task["results"][-5:] if compact else task["results"])
    data["files"] = [dict(row) for row in task["_files"].values()]
    data["retryable"] = task["status"] in {"cancelled", "completed"} and (task["failed"] > 0 or task["processed"] < task["total"])
    return data
