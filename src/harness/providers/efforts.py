"""Effort config: the harness's level vocabulary, the level each area of the
harness runs at, the thinking budget, and each served model's level mapping —
one file, ``effort.json`` next to this module, so whoever runs the harness
manages all of it in one place::

    {
      "areas": {"chat": "high", "cron": "max", "watch": "medium", "compaction": "low", "utility": "low"},
      "thinking_budget": 50000,
      "models": {"<model>": {"low": "...", "medium": "...", "high": "...", "max": "..."}}
    }

- ``areas`` speak the harness levels (low | medium | high | max), never a
  model's template vocabulary. There is NO default area: every turn names its
  area, so each one must be set — a missing area is a config error.
- ``thinking_budget`` is the local lane's thinking cap in tokens.
- ``models`` maps the four levels to whatever levels each served model's chat
  template accepts. Add one entry per model when you add it; an unmapped local
  model fails loudly at provider construction, not silently at the template.

Every accessor validates what it reads and raises ValueError naming this file
and the expected shape: a bad config stops startup, never passes through.
"""

from __future__ import annotations

import json
from pathlib import Path

#: The fixed level vocabulary the picker, /api/chat, the areas and the Sonnet
#: opt-in speak.
UI_EFFORTS = ("low", "medium", "high", "max")

#: The areas of the harness that call the model, each with its own level
#: (utility = the server utility lane's jobs: triage, prediction, titles,
#: extraction).
AREAS = ("chat", "cron", "watch", "compaction", "utility")

_CONFIG = Path(__file__).parent / "effort.json"

#: Cached parsed config, keyed by absolute path — the file is tiny and read
#: once per process; tests monkeypatch _CONFIG freely.
_cache: dict[str, dict[str, object]] = {}

_LEVELS = ", ".join(UI_EFFORTS)
_LEVELS_SHAPE = '{"low": "...", "medium": "...", "high": "...", "max": "..."}'
_AREAS_SHAPE = (
    '"areas": {"chat": "<level>", "cron": "<level>", "watch": "<level>", '
    f'"compaction": "<level>", "utility": "<level>"}}, each <level> one of {_LEVELS}'
)


def _raw_config() -> dict[str, object]:
    key = str(_CONFIG)
    if key not in _cache:
        config = json.loads(_CONFIG.read_text())
        if not isinstance(config, dict):
            raise ValueError(
                f'{_CONFIG} must be a JSON object with "areas", '
                '"thinking_budget" and "models"'
            )
        _cache[key] = config
    return _cache[key]


def _models() -> dict[str, object]:
    models = _raw_config().get("models")
    if not isinstance(models, dict):
        raise ValueError(
            f'{_CONFIG} has no "models" object — expected '
            f'"models": {{"<model>": {_LEVELS_SHAPE}}}'
        )
    return models


def _match_entry(config: dict[str, object], model: str) -> str | None:
    """The config entry this served name belongs to, or None. Keys match
    exactly (case-insensitive), then by unambiguous substring — a GGUF path
    contains the canonical key, and a short alias is contained by it."""
    key = model.strip().lower()
    for k in config:
        if k.strip().lower() == key:
            return k
    matches = {k for k in config if key in k.lower() or k.lower() in key}
    return next(iter(matches)) if len(matches) == 1 else None


def resolve_levels(model: str) -> dict[str, str]:
    """The model's {low, medium, high, max} -> template-level mapping. Raises
    ValueError (with the config's location and expected shape) when the entry
    is missing or ambiguous, or any level is unset — a deploy with a gap is a
    config change, not a silent pass-through."""
    models = _models()
    key = _match_entry(models, model)
    levels = models.get(key) if key else None
    if not isinstance(levels, dict):
        raise ValueError(
            f"model {model!r} has no unique entry in {_CONFIG} → models — add "
            f'"{model}": {_LEVELS_SHAPE} mapping the harness levels to this '
            "model's template efforts"
        )
    missing = [e for e in UI_EFFORTS if not isinstance(levels.get(e), str)]
    if missing:
        raise ValueError(
            f"model {model!r} has no {missing[0]!r} level in {_CONFIG} — the "
            "entry must map all of low, medium, high and max"
        )
    return {e: levels[e] for e in UI_EFFORTS}


def mapped_effort(model: str, effort: str) -> str:
    """Map a harness-level effort (low|medium|high|max) to the template-level
    string the served model actually accepts."""
    if effort not in UI_EFFORTS:
        raise ValueError(f"unknown effort {effort!r} — expected one of {_LEVELS}")
    return resolve_levels(model)[effort]


def area_efforts() -> dict[str, str]:
    """The level each area runs at, {chat, cron, watch, compaction, utility} -> level.
    Every one must be set to a harness level and nothing else may be — there is
    no catch-all area, and an extra key (a "default", a typo) would otherwise
    be silently ignored."""
    areas = _raw_config().get("areas")
    if not isinstance(areas, dict):
        raise ValueError(f'{_CONFIG} has no "areas" object — expected {_AREAS_SHAPE}')
    unknown = [a for a in areas if a not in AREAS]
    if unknown:
        raise ValueError(
            f"{_CONFIG} → areas has an unknown area {unknown[0]!r} — the areas "
            f"are exactly {', '.join(AREAS)} (no default area); expected {_AREAS_SHAPE}"
        )
    for area in AREAS:
        if area not in areas:
            raise ValueError(
                f"{_CONFIG} → areas has no {area!r} level — there is no default "
                f"area, every one must be set; expected {_AREAS_SHAPE}"
            )
        level = areas[area]
        if not isinstance(level, str) or level not in UI_EFFORTS:
            raise ValueError(
                f"{_CONFIG} → areas.{area} is {level!r}, not a harness level — "
                f"expected one of {_LEVELS} (the models map translates them)"
            )
    return {a: areas[a] for a in AREAS}  # type: ignore[misc]


def thinking_budget() -> int:
    """The local lane's thinking budget in tokens: a positive int."""
    config = _raw_config()
    budget = config.get("thinking_budget")
    # bool is an int subclass; a JSON 50000.0 parses as float — refuse both.
    if isinstance(budget, bool) or not isinstance(budget, int) or budget <= 0:
        got = repr(budget) if "thinking_budget" in config else "missing"
        raise ValueError(
            f'{_CONFIG} → "thinking_budget" is {got} — expected a positive whole '
            'number of tokens, e.g. "thinking_budget": 50000'
        )
    return budget
