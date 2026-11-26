"""PyYAML from the venv, or the vendored copy when hooks run on a bare python3."""
from __future__ import annotations

try:
    import yaml  # noqa: F401
except ImportError:  # pragma: no cover - exercised only without the venv
    import sys
    from pathlib import Path

    sys.path.append(str(Path(__file__).resolve().parent / "_vendor"))
    import yaml  # noqa: F401,E402
