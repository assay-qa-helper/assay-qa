"""How the CLI reaches the service. Stage 1: LocalBackend (in-process service + local Postgres).
Stage 2 adds RemoteBackend implementing the same Backend protocol over HTTP."""
from __future__ import annotations

import getpass
from typing import Protocol, runtime_checkable

from assay.service import Service
from assay.storage.db import Database


@runtime_checkable
class Backend(Protocol):
    def create_project(self, key, name, settings): ...
    def get_project(self, key): ...
    def update_project_settings(self, key, base_version, settings): ...
    def add_source(self, project, kind, title, content, origin, metadata=None): ...
    def get_source(self, id): ...
    def search(self, project, query, limit=20): ...
    def record_step(self, run_id, step, status, actual="", reason="", expected=None, credential_alias=None): ...


def get_backend(cfg: dict) -> Service:
    db = Database.open(cfg)
    user = cfg.get("user") or {}
    name = user.get("name") or getpass.getuser()
    return Service.for_local_user(db, name, user.get("email"))
