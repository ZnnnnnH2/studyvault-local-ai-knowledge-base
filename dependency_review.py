"""Check the course vocabulary for observed functional-dependency counterexamples."""
from itertools import groupby
from operator import itemgetter

from fastapi import APIRouter, Query

from local_read_snapshot import read_current
from vocabulary import normalize_term


def revision(db):
    return dict(db.execute("SELECT revision,last_point_id FROM dependency_revision WHERE singleton=1").fetchone())


def report(db, limit=None, offset=0, anchor=None, mark=None, latest=False):
    version = revision(db)
    if latest:
        mark = version["last_point_id"]
    db.create_function("sv_term_key", 1, normalize_term, deterministic=True)
    rows = db.execute("""SELECT sv_term_key(k.point_name) name_key,k.point_id,k.point_name,k.course_id,c.course_name
        FROM knowledge_point k JOIN course c USING(course_id) ORDER BY name_key,c.course_name,k.point_id""")
    count = names = conflicts = 0
    examples, current_page = [], []
    requested_page = anchor_page = recent = None
    current_offset = anchor_offset = 0
    requested_offset = offset // limit * limit if limit else 0
    for name_key, group in groupby(rows, itemgetter("name_key")):
        records = [{"point_id": r["point_id"], "point_name": r["point_name"], "course_id": r["course_id"],
                    "course_name": r["course_name"]} for r in group]
        names += 1
        count += len(records)
        if len({r["course_id"] for r in records}) == 1:
            if len(examples) < 5:
                examples.append(records[0])
            continue
        if len({r["point_name"] for r in records}) > 1:
            for record in records:
                record["comparison_name"] = name_key
        if limit and conflicts % limit == 0:
            current_page, current_offset = [], conflicts
        if current_offset == requested_offset:
            requested_page = current_page
        current_page.append(records)
        if anchor is not None and any(r["point_id"] == anchor for r in records):
            anchor_page, anchor_offset = current_page, current_offset
        if mark is not None and any(r["point_id"] == mark for r in records):
            recent = records
        conflicts += 1
    if anchor_page is not None:
        page, position = anchor_page, anchor_offset
    elif requested_page is not None:
        page, position = requested_page, requested_offset
    else:
        page, position = current_page, current_offset
    return {**version, "dependency": "知识点名称 → 课程", "sample_count": count, "distinct_names": names,
            "conflict_count": conflicts, "conflicts": page, "examples": examples, "offset": position, "limit": limit,
            "recent_conflict": recent, "holds_in_sample": not conflicts if names else None}


def create_router(backend):
    router = APIRouter()

    @router.get("/dependencies")
    def dependencies(limit: int | None = Query(None, ge=1, le=100), offset: int = Query(0, ge=0),
                     anchor: int | None = Query(None, gt=0), mark: int | None = Query(None, gt=0), latest: bool = False):
        return read_current(backend, lambda db: report(db, limit, offset, anchor, mark, latest), "词库正在更新，请重新检验依赖")

    @router.get("/dependencies/revision")
    def current_revision():
        with backend.connect() as db:
            return revision(db)

    return router
