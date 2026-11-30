"""Scratch agentd for the real-model multi-chat check (`realmodel3.py`). Same daemon as `uv run agentd`
EXCEPT the MCP manager is built with ZERO servers (servers.toml has no env/config off-switch), so no
Gmail/Calendar/Drive/MS365 process is ever spawned. Env (set by the caller, never from a .env — the worktree
has none): HARNESS_DB_PATH under scratch/, HARNESS_PORT != 8787, HARNESS_LOCAL_URL, HARNESS_GMAIL_WATCHER=off,
HARNESS_DB_BACKUP=off, HARNESS_STT=off. `uv run python tests/fixtures/smoothness/realmodel_agentd.py`."""
import os
import sys

assert os.environ.get("HARNESS_PORT") not in (None, "8787"), "scratch daemon must not use 8787"
assert "scratch" in os.environ.get("HARNESS_DB_PATH", ""), "scratch DB path required"

from harness.gateway import agentd  # noqa: E402
from harness.mcp import manager as mcp_manager  # noqa: E402

mcp_manager.MCPManager.from_config = classmethod(lambda cls, path=None: cls([]))
if __name__ == "__main__":
    print(f"[scratch agentd] pid={os.getpid()} MCP servers: 0", file=sys.stderr, flush=True)
    agentd.main()
