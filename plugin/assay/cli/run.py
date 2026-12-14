from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, read_text
from assay.service.runs import EVIDENCE_KINDS


@command("run", "start", help="Start a run of an approved test version",
         args=[arg("key"), arg("--version", type=int, required=True), arg("--env", required=True),
               arg("--method", default="agent_browser"), arg("--driver"),
               arg("--trial", action="store_true", help="trial run of a draft (never an official result)"),
               arg("--execution", help="the execution this run belongs to (its `execution` gate must be approved)"),
               arg("--round", help="the trial round this trial run belongs to (from `assay trial start`)"),
               arg("--agent-run", help="the agent run this record comes from (subagents only)")])
def start(args):
    from assay.errors import Invalid

    kind = "trial" if args.trial else "official"
    if args.trial and not args.round:
        raise Invalid("a trial run belongs to a trial round: assay trial start --env <env> --test <key> … gives its "
                      "key; then add --round <key>")
    from assay.cli.env import require

    svc = backend()
    test = svc.get_test(args.key, args.version)
    require(test.project_key, args.env, "trial" if args.trial else "run", test.areas, svc)
    run = svc.start_run(args.key, args.version, args.env, args.method, args.driver, kind, args.execution,
                        trial_round=args.round, agent_run_id=args.agent_run,
                        apps=_apps_used(svc, test, args.env, args.driver))
    return {"run": run.to_dict()}


def _apps_used(svc, test, env: str, driver: str | None) -> dict:
    """{app: {driver, machine_kind, …}} for the apps the test's steps act on: where each one was. The app's address
    in this environment (`url`, or a desktop client's `build` and `server`) is the team's, from the project. `os` is
    this computer's system, only for an app that ran on it. Never a machine's own name or address: those are
    personal."""
    from assay import apps, config
    from assay.cli.env import show_env
    from assay.cli.flow import _platform
    from assay.errors import QAError

    settings = svc.get_project(test.project_key).settings or {}
    default = apps.default_app(settings)
    used = sorted({s.app or default for s in test.steps})
    try:
        addresses = show_env(svc, test.project_key, env)["apps"]
    except QAError:
        addresses = {}
    out = {}
    for app in used:
        machine = config.machine_for(test.project_key, env, app)
        kind = "local" if machine == "local" else (config.machines().get(machine) or {}).get("kind", "unknown")
        app_driver = driver if app == default and driver else apps.effective_driver(config.load(), settings, app)
        out[app] = {"driver": app_driver, "machine_kind": kind}
        if kind == "local":
            out[app]["os"] = _platform()
        out[app].update({k: v for k, v in (addresses.get(app) or {}).items() if k in ("url", "build", "server") and v})
    return out


@command("run", "evidence", help="Attach a file (screenshot, snapshot, log) to a running run",
         args=[arg("run_id"), arg("file"), arg("--label", required=True), arg("--step", type=int),
               arg("--kind", choices=EVIDENCE_KINDS)])
def evidence(args):
    return {"evidence": backend().add_evidence(args.run_id, args.file, args.label, args.step, args.kind).to_dict()}


@command("run", "step", help="Record one step's result: status, expected/actual, reason, credential",
         args=[arg("run_id"), arg("n", type=int), arg("--status", required=True), arg("--expected"),
               arg("--actual-file"), arg("--actual", default=""), arg("--reason", default=""),
               arg("--credential"), arg("--data-note", default=""),
               arg("--capture", action="store_true",
                   help="Assay takes and attaches the step's evidence from the Playwright CLI session first "
                        "(screenshot, network list; page HTML with evidence.steps full or on a failure; snapshot "
                        "and console errors on a failure)"),
               arg("--session", help="the Playwright CLI browser session (with --capture)"),
               arg("--label", default="", help="what the step's evidence shows (with --capture)")])
def step_(args):
    from assay.errors import Invalid

    actual = read_text(args.actual_file) if args.actual_file else args.actual
    svc = backend()
    attached, missing = [], []
    if args.capture:
        from assay import capture

        if not args.session:
            raise Invalid("--capture needs --session <the Playwright CLI browser session>")
        files, missing = capture.capture_step(args.run_id, args.session, args.n, args.status, args.label,
                                              svc.run_evidence_settings(args.run_id))
        for f in files:
            attached.append(svc.add_evidence(args.run_id, f.path, f.label, args.n, f.kind).to_dict())
    elif args.session or args.label:
        raise Invalid("--session and --label go with --capture")
    st = svc.record_step(args.run_id, args.n, args.status, actual, args.reason, args.expected,
                         args.credential, args.data_note)
    out = {"step": st.to_dict()}
    if args.capture:
        out["evidence"] = [{"kind": e["kind"], "label": e["label"]} for e in attached]
        if missing:
            out["not_captured"] = missing
    return out


@command("run", "video", help="Say whether the run's video is started or unavailable (needed before step 1)",
         args=[arg("run_id"), arg("state", choices=("started", "unavailable")), arg("--reason", default="")])
def video(args):
    return {"run": backend().set_run_video(args.run_id, args.state, args.reason).to_dict()}


@command("run", "finish", help="Finish a run: pass|fail|blocked|data_issue (official) or runnable|mismatch|not_runnable|data_issue (trial)",
         args=[arg("run_id"), arg("--verdict", required=True), arg("--actual-file", required=True),
               arg("--observation", action="append", default=[])])
def finish(args):
    run = backend().finish_run(args.run_id, read_text(args.actual_file), args.verdict, args.observation)
    return {"run": run.to_dict()}


@command("run", "void", help="Void a finished run with a reason: it stops counting but stays visible (main session only)",
         args=[arg("run_id"), arg("--reason", required=True), arg("--replaced-by")])
def void(args):
    return {"run": backend().void_run(args.run_id, args.reason, args.replaced_by).to_dict()}


@command("run", "show", help="Show a run with its pinned test version and evidence", args=[arg("run_id")])
def show(args):
    return {"run": backend().get_run(args.run_id).to_dict()}


@command("run", "list", help="List runs (official by default)",
         args=[PROJECT_ARG, arg("--test"), arg("--kind", default="official", choices=["official", "trial", "all"])])
def list_(args):
    kind = None if args.kind == "all" else args.kind
    return {"runs": [r.to_dict() for r in backend().list_runs(args.test, args.project, kind)]}


@command("run", "network", help="Turn the driver's raw network files into redacted network evidence (deletes the raw files)",
         args=[arg("run_id"), arg("--dir", required=True), arg("--keep-raw", action="store_true"),
               arg("--cli-session", help="Playwright CLI session: Assay fetches each request's details itself"),
               arg("--list-indexes", action="store_true", help="only print the request numbers to fetch (MCP driver)"),
               arg("--scripts", action="store_true",
                   help="only put the two capture scripts of the Playwright MCP driver into --dir and print their paths")])
def network_(args):
    import json
    import shutil
    import tempfile
    from pathlib import Path

    from assay import network

    folder = Path(args.dir).expanduser()
    if args.scripts:
        folder.mkdir(parents=True, exist_ok=True)
        return {"scripts": [str(shutil.copy(src, folder / src.name)) for src in network.capture_scripts()]}
    if args.list_indexes:
        lists = sorted(folder.glob("step-*.txt"))
        return {"indexes": sorted({row[0] for f in lists
                                   for row in network.parse_list(f.read_text(encoding="utf-8", errors="replace"))})}
    if args.cli_session:
        network.fetch_with_cli(folder, args.cli_session)
    svc = backend()
    run = svc.get_run(args.run_id)
    total = len(svc.get_test(run.test_key, run.test_version).steps)
    capture = folder / network.CAPTURE_FILE
    if capture.is_file():  # Playwright MCP: the whole run in one file, bodies included
        try:
            entries = json.loads(capture.read_text(encoding="utf-8", errors="replace"))
        except ValueError as exc:
            from assay.errors import Invalid
            raise Invalid(f"{capture} is not the capture's JSON: {exc}") from None
        data = network.build_capture(entries, svc.run_step_times(args.run_id),
                                     since=run.created_at, total_steps=total)
    else:
        data = network.build(folder, total_steps=total)
    label = (f"network: {data['count']} requests, {data['failed']} failed"
             f"{network.missing_label(data['missing_steps'])}")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "network.json"
        out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        ev = svc.add_evidence(args.run_id, out, label, kind="network")
    if not args.keep_raw:
        shutil.rmtree(folder, ignore_errors=True)
    return {"evidence": ev.to_dict(), "requests": data["count"], "failed": data["failed"],
            "missing_steps": data["missing_steps"]}


@command("run", "bugs", help="Link bugs to a run by hand: add <link-or-key>… [--step n] [--note …] | remove <key> | list "
                             "(the run's verdict never changes; main session only for add and remove)",
         args=[arg("run_id"), arg("action", choices=["add", "remove", "list"]), arg("values", nargs="*"),
               arg("--step", type=int), arg("--note")])
def bugs_(args):
    from assay import connectors
    from assay.errors import Invalid

    svc = backend()
    if args.action == "add":
        if not args.values:
            raise Invalid("give one or more bug links or keys")
        project = svc.get_project(svc.get_test(svc.get_run(args.run_id).test_key).project_key)
        results = svc.link_run_bugs(args.run_id, args.values, args.step, args.note, connectors.summary_lookup(project))
        return {"results": results, "bugs": svc.run_bugs(args.run_id)}
    if args.action == "remove":
        if len(args.values) != 1:
            raise Invalid("give the one bug key to unlink")
        return {"removed": svc.unlink_run_bug(args.run_id, args.values[0]), "bugs": svc.run_bugs(args.run_id)}
    return {"bugs": svc.run_bugs(args.run_id)}
