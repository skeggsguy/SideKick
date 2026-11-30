"""weather: current + forecast weather from Open-Meteo (no API key required).

Results are external third-party data — the harness's ingestion rule applies, so
output is prefixed with an untrusted-data note and must never be treated as
instructions.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote

import httpx

from ..core.policy import ActionClass
from .base import Tool

UNTRUSTED_NOTE = (
    "[weather is external data — subject to change, refresh before acting on forecasts]"
)

# BK-053 (2026-11-14): Open-Meteo edges intermittently took 3–4 s just to ACCEPT
# the TCP connection (measured: every failure a ConnectTimeout at 3.56–3.86 s).
# connect=2.0 was the tightest HTTP client on the box and had no retry. Module
# level so tests can monkeypatch smaller values; error text renders these same
# constants, so it can never claim a budget the client did not use.
TIMEOUT_TOTAL_S = 25.0
TIMEOUT_CONNECT_S = 8.0
RETRY_BACKOFF_S = 1.5

# Fallbacks that answered while Open-Meteo was down — the error text hands these
# to the agent so a briefing degrades honestly instead of dropping weather.
_SUN_ROUTE = "https://api.sunrise-sunset.org/json?lat={lat}&lng={lng}"
_WTTR_ROUTE = "https://wttr.in/{place}"


def _fail(cause: str, place: str = "", lat: float | None = None, lng: float | None = None) -> str:
    """An honest, actionable failure: what broke, the working alternative route,
    and the instruction to surface the gap rather than silently drop weather."""
    routes = []
    if lat is not None and lng is not None:
        routes.append(f"sun times via web_fetch {_SUN_ROUTE.format(lat=lat, lng=lng)}")
    elif place:
        # coords unknown (e.g. geocoding itself timed out) — hand the template, not a lie
        routes.append(
            f"sun times via web_fetch {_SUN_ROUTE.format(lat='LAT', lng='LNG')} "
            "(geocode the place first)"
        )
    if place:
        routes.append(f"quick weather via web_fetch {_WTTR_ROUTE.format(place=quote(place))}")
    fallback = f" Fallback that still works: {'; '.join(routes)}." if routes else ""
    return (
        f"weather error: {cause}{fallback} "
        "Tell the user weather is unavailable right now — never silently drop it from your answer."
    )


def _timeout_cause(exc: httpx.TimeoutException, leg: str) -> str:
    """Name the failing phase (connect vs read vs other) and the budget that was
    actually configured — the old catch-all 'did not respond within 10s' lied."""
    if isinstance(exc, httpx.ConnectTimeout):
        kind, budget = "connect timeout", TIMEOUT_CONNECT_S
    elif isinstance(exc, httpx.ReadTimeout):
        kind, budget = "read timeout", TIMEOUT_TOTAL_S
    else:
        kind, budget = type(exc).__name__, TIMEOUT_TOTAL_S
    return (
        f"Open-Meteo {leg} failed: {kind} after {budget}s "
        f"(budgets: connect {TIMEOUT_CONNECT_S}s, read/total {TIMEOUT_TOTAL_S}s); "
        f"retried once after {RETRY_BACKOFF_S}s backoff and it timed out again"
    )

_WMO = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "cloudy",
    45: "foggy",
    48: "foggy (deposits)",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    80: "light rain showers",
    81: "rain showers",
    82: "heavy rain showers",
    85: "light snow showers",
    86: "snow showers",
    95: "thunderstorm",
    96: "thunderstorm + light hail",
    99: "thunderstorm + hail",
}


def _wmo_description(code: int) -> str:
    return _WMO.get(code, "unsettled")


def _format(geo: dict, forecast: dict, days: int) -> str:
    name = geo.get("name", "?")
    country = geo.get("country", "?")
    tz = forecast.get("timezone", "")

    lines = [
        UNTRUSTED_NOTE,
        f"Weather for {name}, {country} — data: Open-Meteo",
    ]

    if days == 1 and "current" in forecast:
        current = forecast["current"]
        temp = current.get("temperature_2m", "?")
        code = current.get("weather_code", 0)
        wind = current.get("wind_speed_10m", "?")
        lines.append(f"Now: {_wmo_description(code)}, {temp}°C, wind {wind} km/h")

    daily = forecast.get("daily", {})
    dates = daily.get("time", [])
    codes = daily.get("weather_code", [])
    temp_max = daily.get("temperature_2m_max", [])
    temp_min = daily.get("temperature_2m_min", [])
    precip_prob = daily.get("precipitation_probability_max", [])
    wind_speed = daily.get("wind_speed_10m_max", [])

    for i in range(min(days, len(dates))):
        date = dates[i] if i < len(dates) else "?"
        desc = _wmo_description(codes[i] if i < len(codes) else 0)
        hi = temp_max[i] if i < len(temp_max) else "?"
        lo = temp_min[i] if i < len(temp_min) else "?"
        rain_pct = precip_prob[i] if i < len(precip_prob) else "?"
        wind = wind_speed[i] if i < len(wind_speed) else "?"

        lines.append(
            f"{date}: {desc}, {lo}–{hi}°C, {rain_pct}% rain, "
            f"wind {wind} km/h"
        )

    return "\n".join(lines)


class WeatherTool(Tool):
    name = "weather"
    description = "Current weather and a 1–7 day forecast for any place (Open-Meteo)."
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "place": {"type": "string", "description": "City or 'city, country'."},
            "days": {"type": "integer", "description": "Forecast days 1–7 (default 1)."},
        },
        "required": ["place"],
    }
    classification = ActionClass.READ_ONLY
    remote = True

    def __init__(
        self, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._transport = transport

    async def run(self, args: dict[str, Any]) -> str:
        place = str(args.get("place", "")).strip()
        if not place:
            return "weather error: 'place' is required."

        try:
            days = min(max(int(args.get("days", 1)), 1), 7)
        except (TypeError, ValueError):
            return "weather error: 'days' must be an integer 1-7."

        lat: float | None = None
        lng: float | None = None
        last_timeout: str | None = None

        # BK-053: ONE retry of the whole geocode+forecast sequence on a timeout
        # (a slow-accepting edge that bit leg 1 usually still bites leg 2 of the
        # same attempt, so the attempt unit is both legs with a fresh client).
        for attempt in range(2):
            if attempt:
                await asyncio.sleep(RETRY_BACKOFF_S)
            leg = "geocoding"
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(TIMEOUT_TOTAL_S, connect=TIMEOUT_CONNECT_S),
                    transport=self._transport,
                    trust_env=False,
                ) as client:
                    geo = await self._geocode(client, place)
                    if isinstance(geo, str):
                        return geo

                    lat = geo.get("latitude")
                    lng = geo.get("longitude")
                    if lat is None or lng is None:
                        return _fail(
                            "Open-Meteo geocoding returned a result without coordinates", place
                        )

                    leg = "forecast"
                    forecast = await self._forecast(client, lat, lng, days, place)
                    if isinstance(forecast, str):
                        return forecast
            except httpx.TimeoutException as e:
                last_timeout = _timeout_cause(e, leg)
                continue
            except httpx.HTTPError as e:
                return _fail(
                    f"could not reach Open-Meteo {leg} ({type(e).__name__})", place, lat, lng
                )
            else:
                return _format(geo, forecast, days)

        assert last_timeout is not None  # only the timeout path exhausts the loop
        return _fail(last_timeout, place, lat, lng)

    async def _geocode(
        self, client: httpx.AsyncClient, place: str
    ) -> dict | str:
        resp = await client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": place, "count": 1},
        )

        if resp.status_code != 200:
            return _fail(f"Open-Meteo geocoding returned HTTP {resp.status_code}", place)

        try:
            body = resp.json()
        except ValueError as e:
            # includes json.JSONDecodeError — a junk body must be a tool error,
            # never an exception through the agent loop
            return _fail(
                f"Open-Meteo geocoding returned a non-JSON body "
                f"(HTTP {resp.status_code}, {type(e).__name__}: {e})",
                place,
            )

        results = body.get("results", [])
        if not results:
            return f"place not found: {place}"

        return results[0]

    async def _forecast(
        self,
        client: httpx.AsyncClient,
        lat: float,
        lon: float,
        days: int,
        place: str = "",
    ) -> dict | str:
        daily_fields = "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max"
        current_fields = "temperature_2m,weather_code,wind_speed_10m" if days == 1 else ""

        params = {
            "latitude": lat,
            "longitude": lon,
            "timezone": "auto",
            "daily": daily_fields,
        }
        if current_fields:
            params["current"] = current_fields

        resp = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params=params,
        )

        if resp.status_code != 200:
            return _fail(
                f"Open-Meteo forecast returned HTTP {resp.status_code}", place, lat, lon
            )

        try:
            return resp.json()
        except ValueError as e:
            return _fail(
                f"Open-Meteo forecast returned a non-JSON body "
                f"(HTTP {resp.status_code}, {type(e).__name__}: {e})",
                place,
                lat,
                lon,
            )
