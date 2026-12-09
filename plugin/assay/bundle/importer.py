"""`assay import`: a bundle into this database, project by project, without overwriting anything.

`import_bundle(svc, file, mapping, dry_run, decisions_path)`:
1. the decisions file (if any) must name this bundle's sha256;
2. a bundle project already imported (a non-carried `imports` row for this bundle, its source project uid and its
   target project; for a project mapped to 'new', in any project) is skipped as `already_imported`. When every
   project is, nothing else happens. Several bundle projects may go into one target project;
3. an archived target refuses, with the archive trigger's message (before the plan's own check);
4. the preflight, in one transaction that is rolled back (staging creates the bundle's unmatched users, so nothing it
   did survives): the bundle staged once, then per bundle project, under a savepoint, the staging narrowed to that
   project (`merge_apply.only_project`) and planned; the decisions checked (unknown conflict ids refuse; for a real
   import, so does a conflict without a decision) and each project summarised;
5. a dry run saves the summary as an `import_preview` artifact in each target project that exists, in a separate
   short transaction, and stops;
6. a real import then runs **one transaction per bundle project**: REPEATABLE READ, `lock table projects` (as
   restore), the already-imported check again, `merge_apply.begin_project` (archived check, guards bypass), the
   bundle staged again (its sha must still be the one checked above), narrowed to the project and planned again (the
   target may have changed since the preview), applied (`merge_apply.apply_plan`), the staging schema dropped,
   commit. A failure rolls back that project only (staging included) and is raised as `Invalid` naming the projects
   committed before it (their results on `.result`); a re-run skips them.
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
    """{"into", "pid", "at"} when this bundle project (its source project uid) was already imported by this database:
    into `dst`, or (dst 'new') into any project. Rows carried in by an import (another database's history) never
    count."""
    scope, args = ("", []) if dst == NEW else (" and p.key = %s", [dst])
    r = conn.execute(f"""select p.key, p.id::text as pid, i.applied_at from imports i
                         join projects p on p.id = i.project_id
                         where i.bundle_sha = %s and i.source_project_uid = %s::uuid and not i.carried{scope}
                         order by i.applied_at, p.key limit 1""",
                     [sha, str(project["uid"]), *args]).fetchone()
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
        # a project already imported maps onto the project it went into
        effective = {**mapping, **{k: d["into"] for k, d in done.items()}}
        _check_mapping(conn, staging.Staging("", sha, m, projects), effective)

    result = {"bundle_sha": sha, "dry_run": dry_run, "projects": [], "preview_artifacts": []}
    skipped = {k: _skipped(k, mapping[k], d) for k, d in done.items()}
    if not pending:
        result["projects"] = [skipped[p["key"]] for p in projects]
        return result

    # the preflight: one plan per bundle project (its own part of the staging, under a savepoint); nothing it does
    # survives (staging, the users it creates)
    targets, previews, rows, known, open_rows = {}, {}, {}, set(), []
    with svc.db.connect() as conn:
        full = staging.stage(conn, file)
        order = merge_apply.project_order(conn, full, [p["key"] for p in pending])
        renames = merge_apply.bundle_renames(conn, full, effective)
        for p in pending:
            conn.execute("savepoint one_project")
            st = merge_apply.only_project(conn, full, p["key"], renames)
            plan = build_plan(conn, st, {p["key"]: effective[p["key"]]})
            groups = merge_apply.rows_by_project(conn, st, plan)
            targets[p["key"]] = pid, _key = _target(plan, st.projects[0])
            rows[p["key"]] = groups.get(pid, []) + groups.get(None, [])
            known |= {r.conflict_id for r in plan.rows if r.action == "conflict"}
            open_rows += groups.get(pid, [])
            previews[p["key"]] = merge_apply.summary(rows[p["key"]], decisions)
            conn.execute("rollback to savepoint one_project")
        unknown = merge_apply.check_decisions(known, decisions, open_rows, strict=not done, real=not dry_run)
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

    # projects already imported first, then the others in dependency order (by key where they are independent)
    result["projects"] = [skipped[p["key"]] for p in projects if p["key"] in skipped]
    by_key = {p["key"]: p for p in pending}
    for p in (by_key[k] for k in order):
        dst = effective[p["key"]]
        try:
            with svc.db.connect() as conn:
                conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                conn.execute("lock table projects in share row exclusive mode")
                again = _already_imported(conn, sha, p, dst)
                if again:  # another import of this bundle got there first
                    effective[p["key"]] = again["into"]
                    result["projects"].append(_skipped(p["key"], mapping[p["key"]], again))
                    continue
                merge_apply.begin_project(conn, None if dst == NEW else dst)
                st = staging.stage(conn, file)
                if st.bundle_sha != sha:
                    raise Invalid(f"the bundle file {file} changed during the import (sha256 {st.bundle_sha}, not "
                                  f"{sha}, which the decisions and the already-imported check used)")
                # the other projects' ids as the whole bundle's plan gives them now (deterministic: what the
                # projects applied before this one wrote), so pointers across bundle projects follow them
                renames = merge_apply.bundle_renames(conn, st, effective)
                st = merge_apply.only_project(conn, st, p["key"], renames)
                plan = build_plan(conn, st, {p["key"]: dst})
                out = merge_apply.apply_plan(svc, conn, st, plan, decisions, project=p["key"], bundle_file=file)
                staging.drop(conn, st)
        except (Invalid, psycopg.errors.Error) as exc:
            if isinstance(exc, psycopg.OperationalError):
                raise
            raise _stopped(exc, p["key"], dst, result) from None
        effective[p["key"]] = out["dst"]
        result["projects"].append({"src": p["key"], "status": "applied", **out})
    return result


def _skipped(src: str, dst: str, done: dict) -> dict:
    if dst == NEW:
        detail = f"mapping {src}=new ignored: already imported into {done['into']} on {done['at']}"
    else:
        detail = f"already imported into {done['into']} on {done['at']}"
    return {"src": src, "dst": done["into"], "status": "already_imported", "already_imported_at": done["at"],
            "detail": detail}


def _stopped(exc: Exception, src: str, dst: str, result: dict) -> Invalid:
    """The refusal of one project's transaction, naming the projects committed before it; `.result` carries their
    results."""
    if isinstance(exc, psycopg.errors.Error):
        msg = "import refused by the database: " + ((exc.diag.message_primary if exc.diag else None) or str(exc))
    else:
        msg = str(exc)
    committed = [f"{r['src']} -> {r['dst']}" for r in result["projects"] if r["status"] == "applied"]
    stay = (f"projects imported before it stay imported: {', '.join(committed)}" if committed
            else "no project of this bundle was imported before it")
    into = f"{src} (new)" if dst == NEW else dst
    err = Invalid(f"{msg}; nothing was imported into {into} ({stay})")
    err.result = result
    return err
