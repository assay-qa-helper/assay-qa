"""The domain service: the only code that enforces Assay's rules."""
from __future__ import annotations

from assay.models import User
from assay.service.agent_runs import AgentRunsMixin
from assay.service.anomalies import AnomaliesMixin
from assay.service.areas import AreasMixin
from assay.service.artifacts import ArtifactsMixin
from assay.service.bugs import BugsMixin
from assay.service.coverage import CoverageMixin
from assay.service.credentials import CredentialsMixin
from assay.service.executions import ExecutionsMixin
from assay.service.exploration import ExplorationMixin
from assay.service.flags import FlagsMixin
from assay.service.frontier import FrontierMixin
from assay.service.kbcheck import KbCheckMixin
from assay.service.knowledge import KnowledgeMixin
from assay.service.pairmarks import PairMarksMixin
from assay.service.projects import ProjectsMixin
from assay.service.questions import QuestionsMixin
from assay.service.refs import RefsMixin
from assay.service.reset import ResetMixin
from assay.service.review import ReviewMixin
from assay.service.runs import RunsMixin
from assay.service.sets import SetsPlansMixin
from assay.service.sessions import SessionsMixin
from assay.service.sources import SourcesMixin
from assay.service.test_reviews import TestReviewsMixin
from assay.service.tests import TestsMixin
from assay.service.tm_links import TmLinksMixin
from assay.service.trials import TrialsMixin
from assay.storage.db import Database


class Service(ProjectsMixin, SourcesMixin, KnowledgeMixin, QuestionsMixin, TestsMixin, RunsMixin, SessionsMixin,
              AreasMixin, AgentRunsMixin, ExplorationMixin, FrontierMixin, ReviewMixin, CoverageMixin,
              SetsPlansMixin, ExecutionsMixin, ResetMixin, BugsMixin, TrialsMixin, RefsMixin,
              CredentialsMixin, ArtifactsMixin, KbCheckMixin, FlagsMixin, PairMarksMixin,
              TmLinksMixin, TestReviewsMixin, AnomaliesMixin):
    @classmethod
    def for_local_user(cls, db: Database, name: str, email: str | None = None) -> "Service":
        with db.connect() as conn:
            row = conn.execute("select * from users where is_local and name = %s", (name,)).fetchone()
            if not row:
                row = conn.execute("""insert into users (name, email, is_local) values (%s, %s, true)
                                      on conflict (name) where is_local do update set email = coalesce(excluded.email, users.email)
                                      returning *""", (name, email)).fetchone()
        return cls(db, User(row["id"], row["name"], row["email"]))
