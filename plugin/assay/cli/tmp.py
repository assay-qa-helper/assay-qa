import os
import re
import secrets
import string

from assay import paths
from assay.cli import arg, command
from assay.errors import Invalid

_PREFIX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_ALPHABET = string.ascii_letters + string.digits


@command("tmp", "file",
         help="Create an empty, private (0600) file with a unique name in Assay's tmp directory and print its path: "
              "<tmp>/PREFIX-<6 characters>. PREFIX is letters, digits, '.', '_' and '-' only.",
         args=[arg("prefix", help="the file name's prefix, e.g. pr-check-acme-web-42")])
def file(args):
    if not _PREFIX.match(args.prefix):
        raise Invalid("prefix must start with a letter or digit and hold only letters, digits, '.', '_' and '-'")
    directory = paths.tmp_dir()
    directory.mkdir(parents=True, exist_ok=True)
    while True:
        path = directory / f"{args.prefix}-{''.join(secrets.choice(_ALPHABET) for _ in range(6))}"
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            continue
        return {"_plain": str(path)}
