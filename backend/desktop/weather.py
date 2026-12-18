from __future__ import annotations

from typing import Any

import httpx

from ..network import NetworkPolicyError, PinnedHTTPTransport, validate_outbound_url

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

WEATHER_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Rime fog", 51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Rain showers", 81: "Rain showers", 82: "Heavy showers", 85: "Snow showers", 86: "Snow showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail",
}


async def forecast(
    location: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    location = (location or "").strip()
    if not 2 <= len(location) <= 120:
        raise ValueError("Location must contain 2–120 characters.")
    request_transport = transport
    if request_transport is None:
        try:
            targets = [await validate_outbound_url(url) for url in (GEOCODING_URL, FORECAST_URL)]
            request_transport = PinnedHTTPTransport(targets)
        except NetworkPolicyError as exc:
            raise httpx.HTTPError("The weather service network policy rejected the connection.") from exc
    async with httpx.AsyncClient(
        timeout=20,
        follow_redirects=False,
        trust_env=False,
        transport=request_transport,
    ) as client:
        geo_response = await client.get(
            GEOCODING_URL,
            params={"name": location, "count": 1, "language": "en", "format": "json"},
        )
        geo_response.raise_for_status()
        geo_results = geo_response.json().get("results") or []
        if not geo_results:
            raise ValueError(f"No location matched '{location}'.")
        place = geo_results[0]
        response = await client.get(
            FORECAST_URL,
            params={
                "latitude": place["latitude"],
                "longitude": place["longitude"],
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": "auto",
                "forecast_days": 3,
            },
        )
        response.raise_for_status()
        data = response.json()
    current = data.get("current") or {}
    daily = data.get("daily") or {}
    days = []
    for index, date in enumerate(daily.get("time") or []):
        code = daily.get("weather_code", [None] * len(daily["time"]))[index]
        days.append({
            "date": date,
            "code": code,
            "summary": WEATHER_CODES.get(code, "Unknown"),
            "high": daily.get("temperature_2m_max", [None])[index],
            "low": daily.get("temperature_2m_min", [None])[index],
            "precipitation_probability": daily.get("precipitation_probability_max", [None])[index],
        })
    code = current.get("weather_code")
    return {
        "location": ", ".join(str(place.get(key)) for key in ("name", "admin1", "country") if place.get(key)),
        "latitude": place["latitude"],
        "longitude": place["longitude"],
        "timezone": data.get("timezone"),
        "current": {
            "time": current.get("time"),
            "temperature": current.get("temperature_2m"),
            "apparent_temperature": current.get("apparent_temperature"),
            "humidity": current.get("relative_humidity_2m"),
            "wind_speed": current.get("wind_speed_10m"),
            "code": code,
            "summary": WEATHER_CODES.get(code, "Unknown"),
        },
        "units": data.get("current_units") or {},
        "daily": days,
        "source": "Open-Meteo · no API key",
    }
