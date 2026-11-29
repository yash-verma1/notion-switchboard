"""Workspace registry: friendly names -> Notion tokens.

Any environment variable named NOTION_TOKEN_<NAME> becomes a workspace called
<name> (lowercased). NOTION_TOKEN_PRODUCT -> "product". Claude only ever sees
the names; tokens never leave this process.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

TOKEN_PREFIX = "NOTION_TOKEN_"


@dataclass(frozen=True)
class Workspace:
    name: str
    # repr=False so a token can't leak into logs via print(workspace) or a traceback.
    token: str = field(repr=False)


def load_workspaces(environ: Mapping[str, str] | None = None) -> dict[str, Workspace]:
    env = os.environ if environ is None else environ
    workspaces: dict[str, Workspace] = {}
    for key, value in env.items():
        if not key.startswith(TOKEN_PREFIX):
            continue
        name = key.removeprefix(TOKEN_PREFIX).lower()
        token = value.strip()
        if name and token:  # skip blanks, e.g. an unfilled line copied from .env.example
            workspaces[name] = Workspace(name=name, token=token)
    return dict(sorted(workspaces.items()))
