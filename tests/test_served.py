"""Served-model resolution (served.py): the local lane wires to whatever the
server reports in /v1/models — qwen3.8-flash-next, inkling, or anything new —
with HARNESS_LOCAL_MODEL as the fallback when the server can't be read.
Offline — the probe is monkeypatched; no network."""

from __future__ import annotations

import json

import pytest

import harness.providers.served as served
from harness.composition import _providers


# -- the /v1/models parse ------------------------------------------------------


def test_parse_models_takes_the_first_id():
    data = {"data": [{"id": "inkling", "name": "unused"}, {"id": "other"}]}
    assert served._parse_models(data) == "inkling"


def test_parse_models_falls_back_to_the_name_field():
    assert served._parse_models({"data": [{"name": "qwen3.8-flash-next"}]}) == "qwen3.8-flash-next"


def test_parse_models_survives_garbage():
    assert served._parse_models({}) is None
    assert served._parse_models({"data": []}) is None
    assert served._parse_models({"data": [{"id": ""}]}) is None
    assert served._parse_models("not-json") is None
    assert served._parse_models(None) is None


# -- resolve_local_model ---------------------------------------------------------


def test_served_model_wins_over_env(monkeypatch, capsys):
    monkeypatch.setattr(served, "_probe_served_model", lambda *a, **k: "qwen3.8-flash-next")
    model = served.resolve_local_model("http://127.0.0.1:8080", "inkling", "inkling")
    assert model == "qwen3.8-flash-next"
    assert "HARNESS_LOCAL_MODEL='inkling'" in capsys.readouterr().err


def test_probe_failure_falls_back_to_env(monkeypatch, capsys):
    monkeypatch.setattr(served, "_probe_served_model", lambda *a, **k: None)
    model = served.resolve_local_model("http://127.0.0.1:8080", "qwen3.8-flash-next", "inkling")
    assert model == "qwen3.8-flash-next"
    assert "HARNESS_LOCAL_MODEL='qwen3.8-flash-next'" in capsys.readouterr().err


def test_probe_failure_falls_back_to_the_default(monkeypatch, capsys):
    monkeypatch.setattr(served, "_probe_served_model", lambda *a, **k: None)
    model = served.resolve_local_model("http://127.0.0.1:8080", None, "inkling")
    assert model == "inkling"
    assert "default model 'inkling'" in capsys.readouterr().err


def test_probe_never_raises(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("server is on fire")

    monkeypatch.setattr(served.urllib.request, "urlopen", boom)
    assert served._probe_served_model("http://127.0.0.1:8080") is None


# -- the tolerant match (served name -> config entry) ----------------------------

# Both shipped models map the four harness levels the same way (effort.json).
_FOUR = {"low": "low", "medium": "medium", "high": "high", "max": "xhigh"}


def test_tolerant_match_accepts_a_full_gguf_path(monkeypatch, tmp_path):
    """A GGUF-path /v1/models reported by a qwen server still matches the
    canonical config key — substring, so the full path contains it."""
    cfg = tmp_path / "effort.json"
    cfg.write_text(json.dumps({"models": {"qwen3.8-flash-next": _FOUR}}))
    monkeypatch.setattr("harness.providers.efforts._CONFIG", cfg)
    monkeypatch.setattr("harness.providers.efforts._cache", {})
    from harness.providers.efforts import resolve_levels

    levels = resolve_levels(
        "/Volumes/models/unsloth/Qwen3.8-Flash-Next-UD-Q4_K_XL/"
        "Qwen3.8-Flash-Next-UD-Q4_K_XL.gguf"
    )
    assert levels == _FOUR


def test_tolerant_match_is_ambiguous_loudly(monkeypatch, tmp_path):
    cfg = tmp_path / "effort.json"
    cfg.write_text(json.dumps({"models": {"inkling": _FOUR, "inkling-mini": _FOUR}}))
    monkeypatch.setattr("harness.providers.efforts._CONFIG", cfg)
    monkeypatch.setattr("harness.providers.efforts._cache", {})
    from harness.providers.efforts import resolve_levels

    with pytest.raises(ValueError, match="no unique entry"):
        resolve_levels("inkling-mini.gguf")


# -- composition: served wins ------------------------------------------------------


def test_composition_prefers_the_served_model_over_env(monkeypatch, clean_env):
    monkeypatch.setenv("HARNESS_LOCAL_MODEL", "inkling")
    monkeypatch.setattr(served, "_probe_served_model", lambda *a, **k: "qwen3.8-flash-next")
    main, utility, compaction, model = _providers()
    assert model == "qwen3.8-flash-next"
    assert main.model == model and compaction.model == model
    # The utility lane (HARNESS_UTILITY=server, the default) names the same
    # served model on the wire.
    assert utility.model == model


def test_composition_uses_the_wire_model_name(monkeypatch, clean_env):
    """The wire model name is whatever the server reports — for a full GGUF
    path that's the path; the effort mapping is what the tolerant match does."""
    monkeypatch.setattr(
        served,
        "_probe_served_model",
        lambda *a, **k: "/Volumes/x/Qwen3.8-Flash-Next-UD-Q4_K_XL.gguf",
    )
    main, _, _, model = _providers()
    assert model.endswith("Qwen3.8-Flash-Next-UD-Q4_K_XL.gguf")
    assert main._levels == _FOUR


@pytest.fixture
def clean_env(monkeypatch):
    for name in (
        "HARNESS_LOCAL_URL",
        "HARNESS_LOCAL_MODEL",
        "HARNESS_APPLE_FM",
        "HARNESS_UTILITY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HARNESS_LOCAL_URL", "http://127.0.0.1:8080")
    return monkeypatch
