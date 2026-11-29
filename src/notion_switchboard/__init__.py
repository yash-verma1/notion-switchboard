"""notion-switchboard: one MCP server, many Notion workspaces."""

from __future__ import annotations

import logging
import sys

from .config import load_workspaces
from .notion import Switchboard
from .server import build_server


def main() -> None:
    # stdio transport: stdout carries the protocol, so ALL logging goes to stderr.
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("notion_switchboard")

    workspaces = load_workspaces()
    if workspaces:
        log.info("Loaded workspaces: %s", ", ".join(workspaces))
    else:
        log.warning("No NOTION_TOKEN_<NAME> variables set; list_workspaces will be empty.")

    build_server(Switchboard(workspaces)).run("stdio")
