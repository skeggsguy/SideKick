"""Test weather tool with mocked Open-Meteo responses."""

import asyncio
from types import SimpleNamespace

import pytest
import httpx
from unittest.mock import patch

from harness.tools import weather as weather_mod
from harness.tools.weather import WeatherTool, _format


@pytest.fixture
def tool():
    """WeatherTool with a mock transport."""
    return WeatherTool()


def mock_response(json_data, status_code=200):
    """Helper to create a mock httpx.Response with JSON content."""
    import json
    return httpx.Response(
        status_code=status_code,
        content=json.dumps(json_data).encode("utf-8"),
        headers={"content-type": "application/json"},
    )


@pytest.mark.asyncio
async def test_weather_place_resolution(tool):
    """Geocode resolution and formatting."""
    geocode_data = {
        "results": [
            {
                "name": "Paris",
                "country": "France",
                "latitude": 48.8566,
                "longitude": 2.3522,
            }
        ]
    }
    forecast_data = {
        "timezone": "Europe/Paris",
        "daily": {
            "time": ["2026-07-08"],
            "weather_code": [2],
            "temperature_2m_max": [28],
            "temperature_2m_min": [16],
            "precipitation_probability_max": [10],
            "wind_speed_10m_max": [8],
        },
    }

    class MockTransport(httpx.AsyncBaseTransport):
        def __init__(self):
            self.call_count = 0

        async def handle_async_request(self, request):
            self.call_count += 1
            if "geocoding-api" in request.url.host:
                return mock_response(geocode_data)
            else:
                return mock_response(forecast_data)

    transport = MockTransport()
    tool_with_transport = WeatherTool(transport=transport)
    result = await tool_with_transport.run({"place": "Paris"})

    assert "Paris" in result
    assert "France" in result
    assert "partly cloudy" in result
    assert transport.call_count == 2


@pytest.mark.asyncio
async def test_weather_place_not_found(tool):
    """No results from geocode."""

    class MockTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return mock_response({"results": []})

    transport = MockTransport()
    tool_with_transport = WeatherTool(transport=transport)
    result = await tool_with_transport.run({"place": "Xyzzy"})

    assert "place not found: Xyzzy" in result


@pytest.mark.asyncio
async def test_weather_query_params_no_smuggling(tool):
    """Query params never f-string interpolated (& = smuggling test)."""

    class MockTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            # Verify the 'name' param is intact, never split by & or =
            assert request.url.params.get("name") == "City & Country=1"
            return mock_response({"results": []})

    transport = MockTransport()
    tool_with_transport = WeatherTool(transport=transport)
    result = await tool_with_transport.run({"place": "City & Country=1"})

    # Should not crash or smuggle params
    assert "place not found" in result


@pytest.mark.asyncio
async def test_weather_days_clamped(tool):
    """Days clamped to 1–7."""
    geocode_data = {"results": [{"name": "NYC", "country": "US", "latitude": 40.7128, "longitude": -74.0060}]}
    forecast_data = {
        "timezone": "America/New_York",
        "daily": {
            "time": ["2026-07-08", "2026-07-09", "2026-07-10"] * 3,
            "weather_code": [0] * 9,
            "temperature_2m_max": [25] * 9,
            "temperature_2m_min": [15] * 9,
            "precipitation_probability_max": [0] * 9,
            "wind_speed_10m_max": [5] * 9,
        },
    }

    class MockTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if "geocoding-api" in request.url.host:
                return mock_response(geocode_data)
            else:
                return mock_response(forecast_data)

    transport = MockTransport()
    tool_with_transport = WeatherTool(transport=transport)

    # Request 100 days, should clamp to 7
    result = await tool_with_transport.run({"place": "NYC", "days": 100})
    lines = result.split("\n")
    forecast_lines = [l for l in lines if "–" in l and "°C" in l]  # Date lines
    assert len(forecast_lines) == 7

    # Request 0 days, should clamp to 1
    result = await tool_with_transport.run({"place": "NYC", "days": 0})
    lines = result.split("\n")
    forecast_lines = [l for l in lines if "–" in l and "°C" in l]
    assert len(forecast_lines) == 1


@pytest.mark.asyncio
async def test_weather_current_when_days_1(tool):
    """Current weather only appears when days == 1."""
    geocode_data = {"results": [{"name": "NYC", "country": "US", "latitude": 40.7128, "longitude": -74.0060}]}
    forecast_data = {
        "timezone": "America/New_York",
        "current": {"temperature_2m": 22, "weather_code": 1, "wind_speed_10m": 5},
        "daily": {
            "time": ["2026-07-08", "2026-07-09"],
            "weather_code": [2, 3],
            "temperature_2m_max": [25, 26],
            "temperature_2m_min": [15, 16],
            "precipitation_probability_max": [10, 20],
            "wind_speed_10m_max": [5, 6],
        },
    }

    class MockTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if "geocoding-api" in request.url.host:
                return mock_response(geocode_data)
            else:
                return mock_response(forecast_data)

    transport = MockTransport()
    tool_with_transport = WeatherTool(transport=transport)

    # days=1: should include "Now:" line
    result = await tool_with_transport.run({"place": "NYC", "days": 1})
    assert "Now:" in result
    assert "22°C" in result

    # days=2: should NOT include "Now:" line (current only when days==1)
    result = await tool_with_transport.run({"place": "NYC", "days": 2})
    assert "Now:" not in result


@pytest.mark.asyncio
async def test_weather_wmo_codes(tool):
    """WMO code mapping."""
    geocode_data = {"results": [{"name": "Test", "country": "TC", "latitude": 0, "longitude": 0}]}
    forecast_data = {
        "timezone": "UTC",
        "daily": {
            "time": ["2026-07-08"],
            "weather_code": [99],  # Thunderstorm + hail
            "temperature_2m_max": [25],
            "temperature_2m_min": [15],
            "precipitation_probability_max": [100],
            "wind_speed_10m_max": [50],
        },
    }

    class MockTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if "geocoding-api" in request.url.host:
                return mock_response(geocode_data)
            else:
                return mock_response(forecast_data)

    transport = MockTransport()
    tool_with_transport = WeatherTool(transport=transport)
    result = await tool_with_transport.run({"place": "Test"})

    assert "thunderstorm + hail" in result.lower()

    # Unknown code should map to "unsettled"
    forecast_data["daily"]["weather_code"] = [9999]

    result = await tool_with_transport.run({"place": "Test"})
    assert "unsettled" in result


@pytest.mark.asyncio
async def test_weather_timeout(tool, monkeypatch):
    """Timeout returns friendly string."""
    # BK-053 added a retry backoff sleep; zero it so this stays a fast test.
    # raising=False: the constant only exists from BK-053 on.
    monkeypatch.setattr(weather_mod, "RETRY_BACKOFF_S", 0.0, raising=False)

    class MockTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise httpx.TimeoutException("timeout")

    transport = MockTransport()
    tool_with_transport = WeatherTool(transport=transport)
    result = await tool_with_transport.run({"place": "Test"})

    assert "error" in result.lower()
    assert "10s" in result or "timeout" in result.lower()


@pytest.mark.asyncio
async def test_weather_untrusted_note(tool):
    """Output carries untrusted data prefix."""
    geocode_data = {"results": [{"name": "Test", "country": "TC", "latitude": 0, "longitude": 0}]}
    forecast_data = {
        "timezone": "UTC",
        "daily": {
            "time": ["2026-07-08"],
            "weather_code": [0],
            "temperature_2m_max": [25],
            "temperature_2m_min": [15],
            "precipitation_probability_max": [0],
            "wind_speed_10m_max": [5],
        },
    }

    class MockTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if "geocoding-api" in request.url.host:
                return mock_response(geocode_data)
            else:
                return mock_response(forecast_data)

    transport = MockTransport()
    tool_with_transport = WeatherTool(transport=transport)
    result = await tool_with_transport.run({"place": "Test"})

    assert "[weather is external data" in result


@pytest.mark.asyncio
async def test_weather_required_place(tool):
    """Missing place returns error string."""
    result = await tool.run({})
    assert "error" in result.lower()
    assert "place" in result.lower()

    result = await tool.run({"place": ""})
    assert "error" in result.lower()


# --- BK-053: slow-upstream resilience + honest errors -----------------------
#
# Measured failure profile (audit_log/run_events, 2026-11-13/14): every weather
# call failed in 3.56-3.86 s — geocode fine (~1.6 s), forecast hit a ConnectTimeout
# because the Open-Meteo edge was slow to ACCEPT the connection and the tool's
# connect budget was 2.0 s. The old "did not respond within 10s" text was false.

_GEO = {
    "results": [
        {"name": "Paris", "country": "France", "latitude": 48.8566, "longitude": 2.3522}
    ]
}
_FC = {
    "timezone": "Europe/Paris",
    "current": {"temperature_2m": 21, "weather_code": 2, "wind_speed_10m": 12},
    "daily": {
        "time": ["2026-11-14"],
        "weather_code": [2],
        "temperature_2m_max": [21],
        "temperature_2m_min": [12],
        "precipitation_probability_max": [5],
        "wind_speed_10m_max": [14],
    },
}


def _slow_openmeto(accept_delay_s: float):
    """Fake Open-Meteo whose forecast edge takes ``accept_delay_s`` to accept.

    A MockTransport bypasses httpcore, so httpx never enforces the client's
    connect timeout on it — the fake does the enforcing instead: it reads the
    client's ACTUAL connect budget from ``request.extensions["timeout"]``
    (httpx stamps it for every transport) and raises ConnectTimeout when the
    accept delay exceeds that budget. That is exactly what the real slow edge
    did to a connect=2.0 client. Geocoding answers instantly, matching the
    measured profile (geocode OK, forecast ConnectTimeout). The delay is
    compared, not wall-clock slept, to keep the test fast; a small real sleep
    keeps the await path genuine.
    """

    class SlowForecastTransport(httpx.AsyncBaseTransport):
        def __init__(self):
            self.calls = []

        async def handle_async_request(self, request):
            self.calls.append(request.url.host)
            if "geocoding-api" in request.url.host:
                return mock_response(_GEO)
            budget = request.extensions["timeout"]["connect"]
            if accept_delay_s > budget:
                raise httpx.ConnectTimeout(
                    f"simulated: forecast edge accepted after {accept_delay_s}s, "
                    f"past the client's connect budget of {budget}s"
                )
            await asyncio.sleep(0.01)
            return mock_response(_FC)

    return SlowForecastTransport()


@pytest.mark.asyncio
async def test_weather_slow_upstream_survives_raised_connect_budget():
    """BK-053 core (red->green proof): a 3.5 s slow-to-accept forecast edge must
    not kill the tool. Pre-fix connect=2.0 -> ConnectTimeout -> error (RED);
    post-fix connect=8.0 -> the forecast comes back (GREEN)."""
    transport = _slow_openmeto(accept_delay_s=3.5)
    result = await WeatherTool(transport=transport).run({"place": "Paris"})

    assert "Paris" in result and "partly cloudy" in result, (
        "the 3.5s slow-accept edge killed the call: the connect budget is still "
        f"below the measured BK-053 delay — got: {result!r}"
    )
    # geocode + forecast, single attempt — a surviving edge needs no retry
    assert len(transport.calls) == 2


@pytest.mark.asyncio
async def test_weather_timeout_retries_once_and_succeeds(monkeypatch):
    """One backoff retry on TimeoutException, both legs as one unit: the first
    attempt's geocode times out; the fresh attempt succeeds."""
    monkeypatch.setattr(weather_mod, "RETRY_BACKOFF_S", 0.0)

    class FlakyTransport(httpx.AsyncBaseTransport):
        def __init__(self):
            self.calls = []

        async def handle_async_request(self, request):
            self.calls.append("g" if "geocoding-api" in request.url.host else "f")
            if len(self.calls) == 1:
                raise httpx.ConnectTimeout("simulated first-attempt timeout")
            if "geocoding-api" in request.url.host:
                return mock_response(_GEO)
            return mock_response(_FC)

    transport = FlakyTransport()
    result = await WeatherTool(transport=transport).run({"place": "Paris"})

    assert "Paris" in result and "partly cloudy" in result
    # attempt 1: g (timeout); attempt 2: g + f — exactly one retry
    assert transport.calls == ["g", "g", "f"]


@pytest.mark.asyncio
async def test_weather_retry_sleeps_the_configured_backoff(monkeypatch):
    """The one retry is spaced by RETRY_BACKOFF_S — a retry storm at 0 s is not
    the plan, and the other tests zero the constant so nothing else pins it."""
    monkeypatch.setattr(weather_mod, "RETRY_BACKOFF_S", 0.75)

    sleeps: list[float] = []

    async def _record(seconds):
        sleeps.append(seconds)

    # weather.py only uses asyncio.sleep; a scoped stub keeps the real module
    # untouched for httpx and the event loop.
    monkeypatch.setattr(weather_mod, "asyncio", SimpleNamespace(sleep=_record))

    class FlakyTransport(httpx.AsyncBaseTransport):
        def __init__(self):
            self.calls = 0

        async def handle_async_request(self, request):
            self.calls += 1
            if self.calls == 1:
                raise httpx.ConnectTimeout("simulated first-attempt timeout")
            if "geocoding-api" in request.url.host:
                return mock_response(_GEO)
            return mock_response(_FC)

    result = await WeatherTool(transport=FlakyTransport()).run({"place": "Paris"})

    assert "Paris" in result
    assert sleeps == [0.75], f"exactly one backoff of the configured length: {sleeps}"


@pytest.mark.asyncio
async def test_weather_timeout_error_names_phase_budget_and_fallback(monkeypatch):
    """Persistent connect timeouts: the error names the failing phase (connect),
    the REAL connect budget, the retry, the working fallback routes, and the
    degraded-briefing instruction — and no longer claims a false 10s."""
    monkeypatch.setattr(weather_mod, "RETRY_BACKOFF_S", 0.0)

    class AlwaysConnectTimeout(httpx.AsyncBaseTransport):
        def __init__(self):
            self.calls = 0

        async def handle_async_request(self, request):
            self.calls += 1
            raise httpx.ConnectTimeout("simulated: edge never accepted")

    transport = AlwaysConnectTimeout()
    result = await WeatherTool(transport=transport).run({"place": "Paris"})

    low = result.lower()
    assert "error" in low
    assert "connect" in low, f"error must name the failing phase: {result!r}"
    assert str(weather_mod.TIMEOUT_CONNECT_S) in result, (
        f"error must state the real connect budget: {result!r}"
    )
    assert "retried" in low, f"error must be honest about the retry: {result!r}"
    assert "sunrise-sunset.org" in result, f"fallback route missing: {result!r}"
    assert "wttr.in" in result, f"fallback route missing: {result!r}"
    assert "tell the user" in low and "unavailable" in low, (
        f"briefing must degrade honestly, never drop weather silently: {result!r}"
    )
    assert "10s" not in result, f"the false '10s' claim must be gone: {result!r}"
    # exactly one retry: 2 geocode attempts, no more
    assert transport.calls == 2


@pytest.mark.asyncio
async def test_weather_read_timeout_error_names_read_budget(monkeypatch):
    """A read timeout (connected, never answered) is named as READ and states the
    read/total budget, not the connect budget's label."""
    monkeypatch.setattr(weather_mod, "RETRY_BACKOFF_S", 0.0)

    class AlwaysReadTimeout(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if "geocoding-api" in request.url.host:
                return mock_response(_GEO)
            raise httpx.ReadTimeout("simulated: connected, never answered")

    transport = AlwaysReadTimeout()
    result = await WeatherTool(transport=transport).run({"place": "Paris"})

    low = result.lower()
    assert "read" in low, f"error must name the read phase: {result!r}"
    assert str(weather_mod.TIMEOUT_TOTAL_S) in result, (
        f"error must state the read/total budget: {result!r}"
    )
    # geocoding succeeded, so the sun route can be handed concretely
    assert "lat=48.8566&lng=2.3522" in result, (
        f"concrete fallback coordinates expected after a successful geocode: {result!r}"
    )


@pytest.mark.asyncio
async def test_weather_error_text_tracks_patched_timeouts(monkeypatch):
    """The error states the timeout the client ACTUALLY used: patching the
    module constant changes the number in the text (constants are read at call
    time — that is why they exist)."""
    monkeypatch.setattr(weather_mod, "RETRY_BACKOFF_S", 0.0)
    monkeypatch.setattr(weather_mod, "TIMEOUT_CONNECT_S", 3.25)

    class AlwaysConnectTimeout(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise httpx.ConnectTimeout("simulated")

    result = await WeatherTool(transport=AlwaysConnectTimeout()).run({"place": "Paris"})
    assert "3.25" in result, f"error text must render the live budget: {result!r}"


@pytest.mark.asyncio
async def test_weather_http_status_error_is_actionable():
    """An upstream 5xx names the status and carries the same fallback +
    degraded-briefing guidance as the timeout errors — with NO retry: the plan
    retries TimeoutException only, so a hard status must not double the call."""

    class BadGateway(httpx.AsyncBaseTransport):
        def __init__(self):
            self.calls = 0

        async def handle_async_request(self, request):
            self.calls += 1
            return httpx.Response(502, text="bad gateway")

    transport = BadGateway()
    result = await WeatherTool(transport=transport).run({"place": "Paris"})

    assert "502" in result
    low = result.lower()
    assert "wttr.in" in result and "tell the user" in low and "unavailable" in low
    assert transport.calls == 1, f"a non-timeout status must not be retried: {transport.calls}"


@pytest.mark.asyncio
async def test_weather_transport_error_is_actionable():
    """A DNS/connect refusal (ConnectError, NOT a timeout) names the failing leg
    and still carries the fallback + degraded-briefing guidance — and is not
    retried, because only TimeoutException earns the one retry."""

    class Refused(httpx.AsyncBaseTransport):
        def __init__(self):
            self.calls = 0

        async def handle_async_request(self, request):
            self.calls += 1
            raise httpx.ConnectError("simulated: connection refused")

    transport = Refused()
    result = await WeatherTool(transport=transport).run({"place": "Paris"})

    low = result.lower()
    assert "error" in low
    assert "geocoding" in low, f"error must name the failing leg: {result!r}"
    assert "ConnectError" in result, f"error must name the failure: {result!r}"
    assert "wttr.in" in result and "tell the user" in low and "unavailable" in low
    assert transport.calls == 1, (
        f"a non-timeout transport error must not be retried: {transport.calls}"
    )


@pytest.mark.asyncio
async def test_weather_geocode_without_coordinates_returns_tool_error():
    """A geocode hit with no latitude/longitude must be a clean tool error, not
    a KeyError through the agent loop (the third latent edge BK-053 closed)."""

    class NoCoords(httpx.AsyncBaseTransport):
        def __init__(self):
            self.calls = 0

        async def handle_async_request(self, request):
            self.calls += 1
            return mock_response(
                {"results": [{"name": "Paris", "country": "France"}]}
            )

    transport = NoCoords()
    result = await WeatherTool(transport=transport).run({"place": "Paris"})

    low = result.lower()
    assert "error" in low and "coordinates" in low, f"clean coords error expected: {result!r}"
    assert "wttr.in" in result, f"fallback route missing: {result!r}"
    assert transport.calls == 1, "the forecast leg must not run without coordinates"


@pytest.mark.asyncio
async def test_weather_bad_days_returns_tool_error():
    """days="x" must return a clean tool error, never raise ValueError."""

    class ShouldNotBeCalled(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):  # pragma: no cover
            raise AssertionError("transport must not be reached for bad days")

    result = await WeatherTool(transport=ShouldNotBeCalled()).run(
        {"place": "Paris", "days": "x"}
    )
    low = result.lower()
    assert "error" in low and "days" in low, f"clean days error expected: {result!r}"


@pytest.mark.asyncio
async def test_weather_non_json_body_returns_tool_error():
    """A 200 with a non-JSON body (captive portal / proxy junk) must return a
    clean tool error, never raise json.JSONDecodeError."""

    class HtmlLiar(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return httpx.Response(
                200, text="<html>Sorry.</html>", headers={"content-type": "application/json"}
            )

    result = await WeatherTool(transport=HtmlLiar()).run({"place": "Paris"})
    low = result.lower()
    assert "error" in low and "json" in low, f"clean JSON error expected: {result!r}"
