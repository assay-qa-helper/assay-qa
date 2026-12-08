from assay import export_md
from assay.cli import arg, command
from assay.cli._common import backend

OUT_ARG = arg("--out", help="folder to write to (default ~/.assay/exports/)")


def _result(res) -> dict:
    return {"path": str(res.path), "files": [str(f) for f in res.files], "masked": res.masked}


@command("export", "md", help="Export a document as Markdown (kind: artifact, run, execution, questions, session). "
                              "Secrets are masked and listed",
         args=[arg("kind", choices=list(export_md.KINDS)),
               arg("ref", help="artifact/execution/session key, or run id"),
               arg("--version", type=int, help="artifact version (default: newest)"), OUT_ARG,
               arg("--with-evidence", action="store_true", help="copy a run's screenshots to assets/ and link them")])
def md(args):
    return _result(export_md.export(backend(), args.kind, args.ref, args.version, args.out, args.with_evidence))


@command("artifact", "export", help="Export an artifact version as Markdown, with its references",
         args=[arg("key"), arg("--version", type=int), OUT_ARG])
def artifact_export(args):
    return _result(export_md.export(backend(), "artifact", args.key, args.version, args.out))
