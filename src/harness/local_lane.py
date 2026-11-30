"""What the local lane wires to — part of the composition root (composition.py
re-exports both functions; agentd imports them from there): the served local
model, and the utility jobs' backend.

The utility backends (decision 2026-11-24): ONE switch, HARNESS_UTILITY, read
only in utility_provider; no fallback — the chosen backend down means the
utilities (triage, approval prediction, chat titles, memory extraction) are
down, and each caller degrades on its own terms. The retired HARNESS_APPLE_FM
earns composition's one-per-process stderr note (_warn_retired_env).
"""

from __future__ import annotations

import os
import sys

from .providers.anthropic_provider import DEFAULT_LOCAL_MODEL
from .providers.apple_fm import AppleFMProvider
from .providers.efforts import area_efforts, mapped_effort
from .providers.served import resolve_local_model
from .providers.server_utility import ServerUtility

UTILITY_BACKENDS = ("server", "apple")
DEFAULT_UTILITY = "server"


def utility_provider(model: str) -> ServerUtility | AppleFMProvider:
    """The utility jobs' backend — the ONE place HARNESS_UTILITY is read and
    the one place either backend is built (a fresh instance per call:
    last_error is per instance). `server` (default): the llama server's
    utility lane on HARNESS_LOCAL_URL (`model` is the served model, resolved
    once by the caller via local_model()); `apple`: the on-device Apple
    Foundation Model. Any other value raises — bad config stops agentd at
    startup, like effort.json."""
    raw = os.environ.get("HARNESS_UTILITY", "")
    choice = raw.strip().lower() or DEFAULT_UTILITY
    if choice == "server":
        local_url = os.environ.get("HARNESS_LOCAL_URL")
        if not local_url:
            raise ValueError(
                "HARNESS_UTILITY=server needs HARNESS_LOCAL_URL (the llama "
                "server whose utility lane runs the helpers)"
            )
        # effort.json → areas.utility, in the served model's vocabulary; a
        # bad config raises here, at startup.
        effort = mapped_effort(model, area_efforts()["utility"])
        return ServerUtility(local_url, model, reasoning_effort=effort)
    if choice == "apple":
        return AppleFMProvider()
    raise ValueError(
        f"HARNESS_UTILITY={raw!r} is not one of {'|'.join(UTILITY_BACKENDS)}"
    )


def local_model() -> str:
    """The served local model (see resolve_local_model) — exits with guidance
    when HARNESS_LOCAL_URL is unset: the harness runs fully local."""
    local_url = os.environ.get("HARNESS_LOCAL_URL")
    if not local_url:
        sys.exit(
            "HARNESS_LOCAL_URL is not set — the harness runs fully local. "
            "Point it at your Anthropic-compatible llama.cpp server, e.g. "
            "HARNESS_LOCAL_URL=http://127.0.0.1:8080 in .env "
            "(docs/macos-host.md has the Mac mini setup)."
        )
    # The served model wins — the .env name is the fallback (see served.py).
    return resolve_local_model(
        local_url, os.environ.get("HARNESS_LOCAL_MODEL"), DEFAULT_LOCAL_MODEL
    )
