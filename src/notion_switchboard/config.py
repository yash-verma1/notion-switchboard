"""Workspace registry: friendly names -> Notion tokens (+ write permission).

  NOTION_TOKEN_<NAME>=secret   -> a workspace called <name> (lowercased)
  NOTION_WRITE_<NAME>=1        -> allow write tools for that workspace
  NOTION_ALLOW_DESTRUCTIVE_<NAME>=1 -> also allow move, archive and replace-content
                                   (needs NOTION_WRITE_<NAME>=1 as well)

Writes are OFF unless explicitly enabled per workspace. Claude only ever sees
the names; tokens never leave this process.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

TOKEN_PREFIX = "NOTION_TOKEN_"
WRITE_PREFIX = "NOTION_WRITE_"
DESTRUCTIVE_PREFIX = "NOTION_ALLOW_DESTRUCTIVE_"
_TRUTHY = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Workspace:
    name: str
    # repr=False so a token can't leak into logs via print(workspace) or a traceback.
    token: str = field(repr=False)
    writable: bool = False
    destructive: bool = False


def load_workspaces(environ: Mapping[str, str] | None = None) -> dict[str, Workspace]:
    env = os.environ if environ is None else environ
    workspaces: dict[str, Workspace] = {}
    for key, value in env.items():
        if not key.startswith(TOKEN_PREFIX):
            continue
        suffix = key.removeprefix(TOKEN_PREFIX)
        token = value.strip()
        if not suffix or not token:  # skip blanks, e.g. an unfilled line copied from .env.example
            continue
        writable = env.get(WRITE_PREFIX + suffix, "").strip().lower() in _TRUTHY
        destructive = env.get(DESTRUCTIVE_PREFIX + suffix, "").strip().lower() in _TRUTHY
        name = suffix.lower()
        workspaces[name] = Workspace(name=name, token=token, writable=writable, destructive=destructive)
    return dict(sorted(workspaces.items()))
