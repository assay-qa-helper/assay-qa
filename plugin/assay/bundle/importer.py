"""`assay import`: a bundle into this database, project by project, without overwriting anything.

`import_bundle(svc, file, mapping, dry_run, decisions_path)`:
1. the decisions file (if any) must name this bundle's sha256;
2. a bundle project already imported (an `imports` row for this bundle and its target project; for a project mapped
   to 'new', one for this bundle and the source project's uid) is skipped as `already_imported`. When every project
   is, nothing else happens;
3. an archived target refuses, with the archive trigger's message (before the plan's own check);
4. the preflight: stage and plan in one transaction that is rolled back (staging creates the bundle's unmatched users,
   so nothing it did survives), check the decisions (unknown conflict ids refuse; for a real import, so does a
   conflict without a decision) and summarise per project;
5. a dry run saves the summary as an `import_preview` artifact in each target project that exists, in a separate
   short transaction, and stops;
6. a real import then runs **one transaction per target project**: REPEATABLE READ, `lock table projects` (as
   restore), the already-imported check again, `merge_apply.begin_project` (archived check, guards bypass), the
   bundle staged and the plan built again (the target may have changed since the preview), that project's part
   applied (`merge_apply.apply_plan`), the staging schema dropped, commit. A failure rolls back that project only
   (staging included); the projects committed before it stay imported, and a re-run skips them.
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import psycopg

from assay.bundle import merge_apply, staging
from assay.bundle.merge_plan import NEW, _check_mapping, build_plan
from assay.bundle.restore import verify_and_open
from assay.errors import Invalid, NotFound


def _already_imported(conn, sha: str, project: dict, dst: str) -> dict | None:
    """{"into", "pid", "at"} when this bundle project was already imported: into `dst`, or (dst 'new') anywhere it
    was imported from this source project."""
    if dst == NEW:
        sql, arg = "i.source_project_uid = %s::uuid", str(project["uid"])
    else:
        sql, arg = "p.key = %s", dst
    r = conn.execute(f"""select p.key, p.id::text as pid, i.applied_at from imports i
                         join projects p on p.id = i.project_id
                         where i.bundle_sha = %s and {sql} order by i.applied_at, p.key limit 1""",
                     (sha, arg)).fetchone()
    return {"into": r["key"], "pid": r["pid"], "at": r["applied_at"].isoformat()} if r else None


def _refuse_archived(conn, dst: str) -> None:
    if dst == NEW:
        return
    p = conn.execute("select key, archived_at, archive_note from projects where key = %s", (dst,)).fetchone()
    if p is not None and p["archived_at"] is not None:
        raise Invalid(merge_apply.archived_message(p["key"], p["archive_note"]))


def _target(plan, project: dict) -> tuple[str, str]:
    """(target project id, target key) of a bundle project in a plan (a new project's planned ones)."""
    row = next(r for r in plan.rows if r.table == "projects" and r.id == str(project["id"]))
    return row.target_id, row.detail["key"]


def _db_refused(exc: psycopg.errors.Error, what: str) -> Invalid:
    msg = (exc.diag.message_primary if exc.diag else None) or str(exc)
    return Invalid(f"import refused by the database, {what}: {msg}")


def import_bundle(svc, file, mapping: dict[str, str], dry_run: bool = False, decisions_path=None) -> dict:
    file = Path(file)
    if not file.is_file():
        raise NotFound(f"bundle {file} does not exist")
    sha = staging._file_sha(file)
    decisions = merge_apply.load_decisions(decisions_path, sha) if decisions_path else {}

    with svc.db.connect() as conn:
        with verify_and_open(conn, file) as (_bundle, m):
            projects = sorted(m["projects"], key=lambda p: str(p["key"]))
        mapping = dict(mapping)
        done = {p["key"]: d for p in projects
                if p["key"] in mapping and (d := _already_imported(conn, sha, p, mapping[p["key"]]))}
        pending = [p for p in projects if p["key"] not in done]
        for p in pending:
            if p["key"] in mapping:
                _refuse_archived(conn, mapping[p["key"]])
        # what the plan maps: a project already imported maps onto the project it went into
        effective = {**mapping, **{k: d["into"] for k, d in done.items()}}
        _check_mapping(conn, staging.Staging("", sha, m, projects), effective)

    result = {"bundle_sha": sha, "dry_run": dry_run, "projects": [], "preview_artifacts": []}
    skipped = {k: {"src": k, "dst": d["into"], "status": "already_imported", "already_imported_at": d["at"]}
               for k, d in done.items()}
    if not pending:
        result["projects"] = [skipped[p["key"]] for p in projects]
        return result

    # the preflight: nothing it does survives (staging, users it creates)
    with svc.db.connect() as conn:
        st = staging.stage(conn, file)
        plan = build_plan(conn, st, effective)
        groups = merge_apply.rows_by_project(conn, st, plan)
        targets = {p["key"]: _target(plan, next(s for s in st.projects if s["key"] == p["key"])) for p in pending}
        open_rows = [r for p in pending for r in groups.get(targets[p["key"]][0], [])]
        unknown = merge_apply.check_decisions(plan, decisions, open_rows, strict=not done, real=not dry_run)
        previews = {p["key"]: merge_apply.summary(groups.get(targets[p["key"]][0], []) + groups.get(None, []),
                                                  decisions) for p in pending}
        rows = {p["key"]: groups.get(targets[p["key"]][0], []) + groups.get(None, []) for p in pending}
        conn.rollback()
    if unknown:
        result["decisions_not_used"] = unknown

    if dry_run:
        with svc.db.connect() as conn:
            for p in pending:
                pid, key = targets[p["key"]]
                if mapping[p["key"]] == NEW:
                    continue  # the project does not exist yet: nowhere to keep a preview
                s = previews[p["key"]]
                data = {"bundle_sha": sha, "source_project": {"key": p["key"], "uid": p["uid"]}, "project": key,
                        "mapping": mapping[p["key"]], **s, "decisions": decisions,
                        "rows": [asdict(r) for r in rows[p["key"]]]}
                title = f"Import preview: {p['key']} into {key}"
                result["preview_artifacts"].append(svc._write_import_artifact(
                    conn, pid, "import_preview", title, merge_apply.body_md(title, key, s), data))
        for p in projects:
            result["projects"].append(skipped.get(p["key"]) or {
                "src": p["key"], "dst": targets[p["key"]][1], "status": "preview", **previews[p["key"]]})
        return result

    for p in projects:
        if p["key"] in skipped:
            result["projects"].append(skipped[p["key"]])
            continue
        dst = effective[p["key"]]
        try:
            with svc.db.connect() as conn:
                conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                conn.execute("lock table projects in share row exclusive mode")
                again = _already_imported(conn, sha, p, dst)
                if again:  # another import of this bundle got there first
                    result["projects"].append({"src": p["key"], "dst": again["into"], "status": "already_imported",
                                               "already_imported_at": again["at"]})
                    continue
                merge_apply.begin_project(conn, None if dst == NEW else dst)
                st = staging.stage(conn, file)
                plan = build_plan(conn, st, effective)
                out = merge_apply.apply_plan(svc, conn, st, plan, decisions, project=p["key"], bundle_file=file)
                staging.drop(conn, st)
        except psycopg.errors.Error as exc:
            if isinstance(exc, psycopg.OperationalError):
                raise
            raise _db_refused(exc, f"nothing was imported into {dst} (projects imported before it stay)") from None
        effective[p["key"]] = out["dst"]  # later plans map this project onto what it became
        result["projects"].append({"src": p["key"], "status": "applied", **out})
    return result
