"""Secrets providers and scrubbing. Secret values are never printed, logged or put in errors."""
from __future__ import annotations

import html
import os
import urllib.parse
from typing import Protocol

from assay import config

REDACTED = "[redacted secret]"
MIN_SCRUB_LENGTH = 4


class SecretsProvider(Protocol):
    def get(self, alias: str) -> str | None: ...

    def set(self, alias: str, value: str) -> None: ...

    def delete(self, alias: str) -> None: ...

    def aliases(self) -> list[str]: ...


class FileProvider:
    """secrets.yml (mode 0600) plus ASSAY_SECRET_* environment overrides, as config has always done."""

    def get(self, alias: str) -> str | None:
        return config.secret(alias)

    def set(self, alias: str, value: str) -> None:
        config.set_secret(alias, value)

    def delete(self, alias: str) -> None:
        config.delete_secret(alias)

    def aliases(self) -> list[str]:
        return config.secret_aliases()


_PROVIDERS = {"file": FileProvider}


def provider() -> SecretsProvider:
    name = config.load()["secrets"]["provider"]
    return _PROVIDERS[name]()


def known_values() -> list[str]:
    """Every stored secret value and ASSAY_SECRET_* env value of 4+ characters, longest first, distinct."""
    prov = provider()
    values: set[str] = set()
    for alias in prov.aliases():
        value = prov.get(alias)
        if value:
            values.add(value)
    for name, value in os.environ.items():
        if name.startswith("ASSAY_SECRET_") and value:
            values.add(value)
    return sorted((v for v in values if len(v) >= MIN_SCRUB_LENGTH), key=lambda v: (-len(v), v))


def scrub(text: str | None) -> str | None:
    """Replace every known secret value, and its HTML-escaped and URL-encoded forms, in text."""
    if not text:
        return text
    forms: set[str] = set()
    for value in known_values():
        forms.update((value, html.escape(value), urllib.parse.quote(value, safe=""),
                      urllib.parse.quote_plus(value)))
    for form in sorted(forms, key=lambda f: (-len(f), f)):
        if form:
            text = text.replace(form, REDACTED)
    return text
