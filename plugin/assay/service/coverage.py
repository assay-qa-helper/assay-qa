"""Coverage of an area: every control and option the explorer inventoried, and the tests that mention it."""
from __future__ import annotations

import re

from assay.service.base import ServiceBase


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (text or "").lower())).strip()


class CoverageMixin(ServiceBase):
    def coverage_area(self, area_key: str) -> dict:
        """A mechanical first check, not a verdict: an option counts as covered when a current, non-retired test
        of the area names it (title, preconditions or steps). The designer and reviewer judge the rest."""
        area = self.get_area(area_key)
        tests = [t for t in self.list_tests(area.project_key, area=area_key) if t.status != "retired"]
        texts = {t.key: _norm(" ".join([t.title, t.preconditions] + [f"{s.action} {s.expected}" for s in t.steps]))
                 for t in tests}
        rows = []
        for page in self.list_knowledge(area.project_key, type="page", area=area_key):
            for c in (page.structured or {}).get("controls") or []:
                options = c.get("options") or [None]
                for option in options:
                    needle = _norm(option if option else c["name"])
                    hits = [k for k, txt in texts.items() if needle and re.search(rf"\b{re.escape(needle)}\b", txt)]
                    rows.append({"page": page.title, "control": c["name"], "kind": c["kind"], "option": option,
                                 "effects": c.get("effects"), "tests": hits})
        return {"area": area.key, "rows": rows, "uncovered": [r for r in rows if not r["tests"]],
                "tests": sorted(texts)}
