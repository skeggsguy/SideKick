"""HARNESS_UTILITY: the one switch that picks the utility jobs' backend
(triage, approval prediction, chat titles, memory extraction). Decision
2026-11-24: server (default) | apple, read in ONE factory (local_lane.py,
re-exported by composition), no fallback; a bad value stops startup; the
retired HARNESS_APPLE_FM only earns a stderr note."""

from __future__ import annotations

import pytest

from harness import composition
from harness.providers.apple_fm import AppleFMProvider
from harness.providers.server_utility import ServerUtility


@pytest.fixture
def env(monkeypatch):
    for name in ("HARNESS_UTILITY", "HARNESS_APPLE_FM", "HARNESS_LOCAL_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HARNESS_LOCAL_URL", "http://127.0.0.1:8080")
    monkeypatch.setattr(composition, "_warned_retired", set())
    return monkeypatch


def test_default_is_the_server_utility_lane(env):
    utility = composition.utility_provider("inkling")
    assert isinstance(utility, ServerUtility)
    assert utility.base_url == "http://127.0.0.1:8080"
    assert utility.model == "inkling"


@pytest.mark.parametrize("value", ["server", " Server ", ""])
def test_server_value(env, value):
    env.setenv("HARNESS_UTILITY", value)
    assert isinstance(composition.utility_provider("inkling"), ServerUtility)


@pytest.mark.parametrize("value", ["apple", "APPLE"])
def test_apple_value_builds_the_on_device_model(env, value):
    env.setenv("HARNESS_UTILITY", value)
    assert isinstance(composition.utility_provider("inkling"), AppleFMProvider)


@pytest.mark.parametrize("value", ["off", "ollama", "server,apple"])
def test_unknown_value_raises(env, value):
    """Bad config stops agentd at startup (like effort.json) — never a quiet
    fallback to either backend."""
    env.setenv("HARNESS_UTILITY", value)
    with pytest.raises(ValueError, match="HARNESS_UTILITY.*server\\|apple"):
        composition.utility_provider("inkling")


def test_server_without_a_local_url_raises(env):
    env.delenv("HARNESS_LOCAL_URL")
    with pytest.raises(ValueError, match="HARNESS_LOCAL_URL"):
        composition.utility_provider("inkling")


def test_each_call_is_a_fresh_instance(env):
    """last_error is per instance: agentd's three sites must not share one."""
    assert composition.utility_provider("inkling") is not composition.utility_provider("inkling")


def test_server_lane_thinks_at_the_utility_areas_mapped_effort(env, monkeypatch):
    """effort.json areas.utility (shipped: low), translated to the served
    model's template vocabulary by the factory — never a raw harness level."""
    from harness.providers import efforts

    import harness.local_lane as local_lane

    assert composition.utility_provider("inkling").reasoning_effort == "low"
    shipped = efforts.area_efforts()
    monkeypatch.setattr(local_lane, "area_efforts", lambda: {**shipped, "utility": "max"})
    # max is xhigh in inkling's template vocabulary (effort.json models map).
    assert composition.utility_provider("inkling").reasoning_effort == "xhigh"


def test_an_unmapped_served_model_fails_the_server_lane(env):
    """Like the main lane: a served model with no effort.json entry is a
    config error at startup, not a silent pass-through."""
    with pytest.raises(ValueError, match="effort.json"):
        composition.utility_provider("some-new-model")


def test_providers_small_tier_follows_the_switch(env):
    _, utility, _, model = composition._providers()
    assert isinstance(utility, ServerUtility) and utility.model == model
    env.setenv("HARNESS_UTILITY", "apple")
    _, utility, _, _ = composition._providers()
    assert isinstance(utility, AppleFMProvider)


def test_providers_rejects_a_bad_switch(env):
    env.setenv("HARNESS_UTILITY", "cloud")
    with pytest.raises(ValueError, match="HARNESS_UTILITY"):
        composition._providers()


def test_build_agent_extractor_rides_the_switch(env, tmp_path):
    """The memory extractor (interactive turns) gets the switch's backend."""
    from types import SimpleNamespace

    agent, _ = composition.build_agent(memory=SimpleNamespace())
    assert isinstance(agent.memory_extractor.provider, ServerUtility)


@pytest.mark.parametrize("value", ["off", "on"])
def test_retired_apple_fm_env_notes_once_and_changes_nothing(env, capsys, value):
    """Both entrypoints build _providers at startup (agentd: the catalog
    agent), which carries the one-per-process retired-env note."""
    env.setenv("HARNESS_APPLE_FM", value)
    _, utility, _, _ = composition._providers()
    assert isinstance(utility, ServerUtility)
    err = capsys.readouterr().err
    assert "HARNESS_APPLE_FM is retired — ignored; use HARNESS_UTILITY=server|apple" in err
    composition._providers()
    assert "retired" not in capsys.readouterr().err


def test_no_retired_note_when_unset(env, capsys):
    composition._providers()
    assert "retired" not in capsys.readouterr().err
