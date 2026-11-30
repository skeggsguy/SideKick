"""What the local server actually serves — the served model decides the wiring.

The harness is wired to whatever the server on HARNESS_LOCAL_URL reports in
/v1/models — qwen3.8-flash-next, inkling, or anything new — not to the name
in .env: the effort mapping (effort.json), the wire model name and the
startup log all follow what's served, so the harness works unchanged on either
model. HARNESS_LOCAL_MODEL remains the documented fallback (and the answer
when the server can't be read).

Detection is best-effort and NEVER raises: a down/unreadable /v1/models falls
back to the configured name with a stderr note (startup must not hard-fail
on a slow probe), never silently — the note is where the mismatch is seen.
"""

from __future__ import annotations

import json
import sys
import urllib.request

_PROBE_TIMEOUT_S = 5.0


def _parse_models(data) -> str | None:
    """The first model's id in the JSON the server returned, or None. llama.cpp
    reports `id` (or `name`) per model entry, either as a short alias or the
    full GGUF path — the caller matches tolerantly, so this only needs the id."""
    try:
        models = data.get("data") or []
    except AttributeError:
        return None
    for m in models:
        if isinstance(m, dict):
            name = m.get("id") or m.get("name")
            if name:
                return str(name)
    return None


def _probe_served_model(base_url: str, timeout: float = _PROBE_TIMEOUT_S) -> str | None:
    try:
        with urllib.request.urlopen(
            f"{base_url.rstrip('/')}/v1/models", timeout=timeout
        ) as resp:
            return _parse_models(json.loads(resp.read()))
    except Exception:
        return None


def resolve_local_model(base_url: str, explicit: str | None, default: str) -> str:
    """The model the local lane wires itself to: what the server serves if it
    answers, else the configured name (else the default). The served one wins
    over HARNESS_LOCAL_MODEL — that's the whole point of wiring by detection."""
    served = _probe_served_model(base_url)
    if served:
        if explicit and explicit != served:
            print(
                f"HARNESS_LOCAL_MODEL={explicit!r} but {base_url} serves "
                f"{served!r} — using the served model",
                file=sys.stderr,
            )
        return served
    if explicit:
        print(
            f"Could not read /v1/models from {base_url} — using "
            f"HARNESS_LOCAL_MODEL={explicit!r} (effort mapping may mismatch "
            f"whatever is actually served)",
            file=sys.stderr,
        )
        return explicit
    print(
        f"Could not read /v1/models from {base_url} — using default model "
        f"{default!r} (effort mapping may mismatch whatever is served)",
        file=sys.stderr,
    )
    return default
