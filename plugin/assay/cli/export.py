from assay import export_md
from assay.cli import arg, command
from assay.cli._common import backend

OUT_ARG = arg("--out", help="folder to write to (default ~/.assay/exports/)")


def _result(res) -> dict:
    return {"path": str(res.path), "files": [str(f) for f in res.files], "masked": res.masked}


@command("export", "md", help="Export a document as Markdown (kind: artifact, run, execution, questions, session, "
                              "test, tests). Secrets are masked and listed",
         args=[arg("kind", choices=list(export_md.KINDS)),
               arg("ref", nargs="?", help="artifact/test/execution/session key, or run id; for `tests` a session key"),
               arg("--version", type=int, help="artifact or test version (default: newest, for a test the newest "
                                               "approved)"), OUT_ARG,
               arg("--project", help="tests: every test of this project, written to <out>/<project>/tests/"),
               arg("--area", help="tests: the tests of this area"),
               arg("--with-evidence", action="store_true", help="copy a run's screenshots to assets/ and link them")])
def md(args):
    return _result(export_md.export(backend(), args.kind, args.ref, args.version, args.out, args.with_evidence,
                                    project=args.project, area=args.area))


@command("artifact", "export", help="Export an artifact version as Markdown, with its references",
         args=[arg("key"), arg("--version", type=int), OUT_ARG])
def artifact_export(args):
    return _result(export_md.export(backend(), "artifact", args.key, args.version, args.out))
