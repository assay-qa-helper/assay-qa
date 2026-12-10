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

import re
import tempfile
from datetime import date
from pathlib import Path

import psycopg

from assay.bundle import merge_apply, staging
from assay.bundle.merge_plan import NEW, _check_mapping, build_plan
from assay.bundle.restore import verify_and_open
from assay.errors import Invalid, NotFound, QAError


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


def _archive_merged(svc, conn, project: dict, dst: str, destinations) -> dict | None:
    """Same-database merge: the bundle project's own copy in this database (same uid, another project than the one it
    was imported into) is archived, in the import's transaction. Never a project that is a destination of this import
    or that any import wrote into (a live copy). None when there is no such project or it is archived already."""
    old = conn.execute("""select p.id, p.key, p.archived_at from projects p
                          where p.uid = %s::uuid and p.key <> all(%s)
                            and not exists (select 1 from imports i where i.project_id = p.id and not i.carried)""",
                       (str(project["uid"]), [dst, *destinations])).fetchone()
    if old is None or old["archived_at"] is not None:
        return None
    note = f"merged into {dst} on {date.today().isoformat()}"
    conn.execute("""update projects set archived_at = now(), archived_by = %s, archive_note = %s where id = %s""",
                 (svc.actor.id, note, old["id"]))
    return {"archived": old["key"], "note": note}


def import_bundle(svc, file, mapping: dict[str, str], dry_run: bool = False, decisions_path=None,
                  archive_merged: bool = True, after_project=None, conflict_hint: str | None = None) -> dict:
    """`archive_merged`: archive the bundle projects' own copies in this database (a same-database merge).
    `after_project(project_result)`: called right after an applied project's transaction committed.
    `conflict_hint`: the refusal for a real import with conflicts without a decision, in place of the usual one."""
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
        try:
            unknown = merge_apply.check_decisions(known, decisions, open_rows, strict=not done, real=not dry_run)
        except merge_apply.NeedsDecision:
            if conflict_hint:
                raise Invalid(conflict_hint) from None
            raise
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
                        **merge_apply.artifact_rows(rows[p["key"]])}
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
                if archive_merged:
                    arch = _archive_merged(svc, conn, p, out["dst"], list(effective.values()))
                    if arch:
                        out["source_archive"] = arch
                staging.drop(conn, st)
        except Exception as exc:
            stopped = _stopped(exc, p["key"], dst, result)
            if stopped is exc:
                raise
            raise stopped from None
        effective[p["key"]] = out["dst"]
        result["projects"].append({"src": p["key"], "status": "applied", **out})
        if after_project:
            after_project(result["projects"][-1])
    return result


def parse_mapping(maps: list[str] | None) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for m in maps or []:
        src, sep, dst = m.partition("=")
        if not sep or not src.strip() or not dst.strip():
            raise Invalid(f"--map {m!r} must be SRC=DST (DST an existing project key, or 'new')")
        if src.strip() in mapping:
            raise Invalid(f"--map names {src.strip()} twice")
        mapping[src.strip()] = dst.strip()
    return mapping


def into_mapping(svc, file, into: str) -> dict[str, str]:
    """`--into-project KEY` for a bundle of exactly one project."""
    file = Path(file)
    if not file.is_file():
        raise NotFound(f"bundle {file} does not exist")
    with svc.db.connect() as conn:
        with verify_and_open(conn, file) as (_bundle, m):
            keys = sorted(str(p["key"]) for p in m["projects"])
    if len(keys) != 1:
        raise Invalid(f"--into-project is for a bundle of one project; {file} holds {len(keys)} "
                      f"({', '.join(keys)}): use --map SRC=DST for each")
    return {keys[0]: into}


def import_from(svc, which: str, mapping: dict[str, str], dry_run: bool = False, decisions_path=None) -> dict:
    """`assay import --from local|previous`: the mapped projects of the other database are backed up to a temporary
    bundle, imported, and (not for a dry run) archived there, each in its own transaction. A failure to archive does
    not undo the import."""
    from assay import dbswitch
    from assay.bundle.backup import backup
    from assay.service import Service

    if decisions_path:
        raise Invalid(_file_route(mapping, "conflict decisions are not supported, --from cannot carry them"))
    other = dbswitch.open_other(which)
    src = Service.for_local_user(other, svc.actor.name)
    target = dbswitch.redact(svc.db.uri)
    earlier_run: dict[str, dict] = {}  # mapped projects an earlier run of this command imported and archived
    with other.connect() as conn:
        for key in mapping:
            r = conn.execute("select archived_at, archive_note from projects where key = %s", (key,)).fetchone()
            if r is None:
                raise NotFound(f"project {key} does not exist in the {which} database")
            if r["archived_at"] is not None:
                note = r["archive_note"] or ""
                m = re.match(rf"imported into {re.escape(target)} (\S+) on \S+$", note)
                if m is None:
                    raise Invalid(f"project {key} is archived in the {which} database ({note or 'no note'}): "
                                  "it was imported already, or was retired")
                earlier_run[key] = {"src": key, "dst": m.group(1), "status": "already_imported",
                                    "detail": f"already imported by an earlier run ({note})"}
        mapping = {k: v for k, v in mapping.items() if k not in earlier_run}
        if not mapping:
            return {"bundle_sha": None, "dry_run": dry_run, "projects": [earlier_run[k] for k in sorted(earlier_run)],
                    "preview_artifacts": [], "from": which, **({} if dry_run else {"source_archive": []})}
        uids = {r["key"]: r["uid"] for r in conn.execute(
            "select key, uid from projects where key = any(%s)", (sorted(mapping),)).fetchall()}
    # a source project this database already took in (by file, or by an earlier run) must not come in again as a new
    # project; mapped onto an existing project the normal import brings in only what is new
    with svc.db.connect() as conn:
        for key, uid in uids.items():
            if mapping[key] != NEW:
                continue
            earlier = conn.execute("""select p.key, i.applied_at from imports i join projects p on p.id = i.project_id
                                      where i.source_project_uid = %s::uuid and not i.carried
                                      order by i.applied_at, p.key""", (str(uid),)).fetchall()
            if earlier:
                seen = ", ".join(f"{r['key']} on {r['applied_at'].date().isoformat()}" for r in earlier)
                first = earlier[0]["key"]
                raise Invalid(f"{key} was already imported into {seen}; map it there to bring in newer work: "
                              f"--map {key}={first}" + (f" (or any of: {', '.join(r['key'] for r in earlier)})"
                                                        if len({r['key'] for r in earlier}) > 1 else ""))
    with tempfile.TemporaryDirectory(prefix="assay-import-") as tmp:
        file = Path(tmp) / "from.assay"
        backup(src, file, sorted(mapping), False)
        today = date.today().isoformat()
        failures: list[dict] = []

        def archive_source(p: dict) -> None:
            """Right after the project's own transaction committed: a stop later never leaves it unarchived."""
            note = f"imported into {target} {p['dst']} on {today}"
            try:
                src.archive_project(p["src"], note)
                p["source_archived"] = note
            except Exception as exc:  # the import stays applied whatever the source did; the others go on
                failures.append({"project": p["src"], "failed": str(exc),
                                 "hint": f"assay db use previous && assay project archive {p['src']} --note \"{note}\""})

        hint = _file_route(mapping, "conflicts need decisions, which --from cannot carry")
        try:
            result = import_bundle(svc, file, mapping, dry_run, None, archive_merged=False,
                                   after_project=None if dry_run else archive_source, conflict_hint=hint)
        except Exception as exc:  # the projects committed before the failure keep their source archive report
            partial = getattr(exc, "result", None)
            if isinstance(partial, dict) and not dry_run:
                partial["projects"] = [*earlier_run.values(), *partial["projects"]]
                partial["source_archive"] = failures
            raise
    result["projects"] = [*earlier_run.values(), *result["projects"]]
    result["from"] = which
    if not dry_run:
        result["source_archive"] = failures
    return result


def _file_route(mapping: dict[str, str], why: str) -> str:
    s, d = next(iter(sorted(mapping.items())), ("SRC", "DST"))
    return (f"{why}; go by file: export the source (assay db use previous && assay backup --project {s} --out "
            f"{s}.assay), switch back (assay db use previous), preview to get the conflict ids and the bundle sha "
            f"(assay import {s}.assay --map {s}={d} --dry-run), write decisions.json from them, then import "
            f"(assay import {s}.assay --map {s}={d} --decisions decisions.json) and archive {s} in the source "
            f"database by hand")


def _skipped(src: str, dst: str, done: dict) -> dict:
    if dst == NEW:
        detail = f"mapping {src}=new ignored: already imported into {done['into']} on {done['at']}"
    else:
        detail = f"already imported into {done['into']} on {done['at']}"
    return {"src": src, "dst": done["into"], "status": "already_imported", "already_imported_at": done["at"],
            "detail": detail}


def _stopped(exc: Exception, src: str, dst: str, result: dict) -> Exception:
    """The failure of one project's transaction, carrying the results of the projects committed before it on `.result`.
    A refusal (`Invalid`) or a database error becomes an `Invalid` naming them; any other error (NotFound, a lost
    connection, a bug) is returned as it is, its own type kept, with the list added to the message of an Assay error."""
    committed = [f"{r['src']} -> {r['dst']}" for r in result["projects"] if r["status"] == "applied"]
    stay = (f"projects imported before it stay imported: {', '.join(committed)}" if committed
            else "no project of this bundle was imported before it")
    if isinstance(exc, psycopg.OperationalError) or not isinstance(exc, (Invalid, psycopg.errors.Error)):
        if isinstance(exc, QAError):
            exc.message = f"{exc.message} ({stay})"
            exc.args = (exc.message,)
        exc.result = result
        return exc
    if isinstance(exc, psycopg.errors.Error):
        msg = "import refused by the database: " + ((exc.diag.message_primary if exc.diag else None) or str(exc))
    else:
        msg = str(exc)
    into = f"{src} (new)" if dst == NEW else dst
    err = Invalid(f"{msg}; nothing was imported into {into} ({stay})")
    err.result = result
    return err
