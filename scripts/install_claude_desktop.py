"""Register notion-switchboard with Claude Desktop.

    uv run python scripts/install_claude_desktop.py            # add / update
    uv run python scripts/install_claude_desktop.py --dry-run  # show, change nothing
    uv run python scripts/install_claude_desktop.py --remove   # take it out again

Finds your `uv`, uses absolute paths (Claude Desktop needs them), backs up the
existing config to *.bak, and only touches the "notion-switchboard" entry.
Restart Claude Desktop fully afterwards.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sys
from pathlib import Path

SERVER_NAME = "notion-switchboard"
PROJECT = Path(__file__).resolve().parent.parent


def config_path() -> Path:
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    if system == "Windows":
        return Path(os.environ["APPDATA"]) / "Claude/claude_desktop_config.json"
    return Path.home() / ".config/Claude/claude_desktop_config.json"


def server_entry(uv: str) -> dict:
    return {
        "command": uv,
        "args": ["--directory", str(PROJECT), "run", "--env-file", str(PROJECT / ".env"), SERVER_NAME],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print the result without writing")
    ap.add_argument("--remove", action="store_true", help="remove the notion-switchboard entry")
    ap.add_argument("--config", type=Path, default=None, help="override the config file path")
    args = ap.parse_args()

    cfg = args.config or config_path()
    data = json.loads(cfg.read_text()) if cfg.exists() and cfg.stat().st_size else {}
    servers = data.setdefault("mcpServers", {})

    if args.remove:
        if servers.pop(SERVER_NAME, None) is None:
            print(f"{SERVER_NAME} is not in {cfg}; nothing to do.")
            return 0
    else:
        uv = shutil.which("uv")
        if not uv:
            print("Couldn't find `uv` on PATH. Install it: https://docs.astral.sh/uv/", file=sys.stderr)
            return 1
        if not (PROJECT / ".env").exists():
            print(f"Warning: {PROJECT / '.env'} doesn't exist yet. Copy .env.example and add tokens.", file=sys.stderr)
        servers[SERVER_NAME] = server_entry(uv)

    rendered = json.dumps(data, indent=2)
    if args.dry_run:
        print(f"# would write {cfg}\n{rendered}")
        return 0

    cfg.parent.mkdir(parents=True, exist_ok=True)
    if cfg.exists():
        shutil.copy2(cfg, cfg.with_suffix(cfg.suffix + ".bak"))
    cfg.write_text(rendered + "\n")
    action = "Removed" if args.remove else "Added"
    print(f"{action} '{SERVER_NAME}' in {cfg}\nNow quit Claude Desktop completely and reopen it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
