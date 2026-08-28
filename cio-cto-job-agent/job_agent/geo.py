"""Proximity model: turn a posting's location string into a travel tier.

The tiers encode the search's real constraint - how the role gets covered
week to week:

  commute         Portland ME <-> Dover NH <-> Boston. Day trip, sleep at home.
  drive_overnight Boston <-> Hartford band. Drive down, hotel, drive back.
  fly             Rest of the east coast. Flight + hotel, hybrid cadence.
  out_of_scope    Everything else.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Iterable

import yaml

from .models import Company, GeoMatch

EARTH_RADIUS_MI = 3958.8

TIER_ORDER = ["commute", "drive_overnight", "fly", "remote", "unknown", "out_of_scope"]

STATE_NAMES = {
    "maine": "me", "new hampshire": "nh", "vermont": "vt", "massachusetts": "ma",
    "rhode island": "ri", "connecticut": "ct", "new york": "ny", "new jersey": "nj",
    "pennsylvania": "pa", "delaware": "de", "maryland": "md",
    "district of columbia": "dc", "washington dc": "dc", "virginia": "va",
    "west virginia": "wv", "north carolina": "nc", "south carolina": "sc",
    "georgia": "ga", "florida": "fl", "ohio": "oh", "illinois": "il",
    "indiana": "in", "iowa": "ia", "michigan": "mi", "minnesota": "mn",
    "missouri": "mo", "nebraska": "ne", "wisconsin": "wi", "kentucky": "ky",
    "tennessee": "tn", "alabama": "al", "mississippi": "ms", "louisiana": "la",
    "arkansas": "ar", "oklahoma": "ok", "texas": "tx", "kansas": "ks",
    "colorado": "co", "arizona": "az", "utah": "ut", "nevada": "nv",
    "new mexico": "nm", "california": "ca", "oregon": "or", "washington": "wa",
    "idaho": "id", "montana": "mt", "wyoming": "wy", "north dakota": "nd",
    "south dakota": "sd", "alaska": "ak", "hawaii": "hi",
}
VALID_ABBREVS = set(STATE_NAMES.values())

REMOTE_PATTERNS = re.compile(
    r"\b(remote|work from home|wfh|virtual|telecommut\w*|anywhere)\b", re.I
)
HYBRID_PATTERNS = re.compile(r"\bhybrid\b", re.I)
SPLIT_PATTERN = re.compile(r"\s*(?:;|\||\bor\b|\band\b|/(?![a-z]{2}\b))\s*", re.I)
NOISE_TOKENS = {
    "united states", "united states of america", "usa", "us", "u s",
    "north america", "americas", "multiple locations", "various", "field",
    "onsite", "on site", "in office", "hybrid", "remote", "flexible",
}


def haversine_miles(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_MI * math.asin(min(1.0, math.sqrt(h)))


def _project(point: tuple[float, float], ref_lat: float) -> tuple[float, float]:
    """Equirectangular projection to miles; plenty accurate over a few hundred miles."""
    x = math.radians(point[1]) * math.cos(math.radians(ref_lat)) * EARTH_RADIUS_MI
    y = math.radians(point[0]) * EARTH_RADIUS_MI
    return x, y


def distance_to_segment_miles(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    ref_lat = (start[0] + end[0] + point[0]) / 3
    px, py = _project(point, ref_lat)
    ax, ay = _project(start, ref_lat)
    bx, by = _project(end, ref_lat)
    dx, dy = bx - ax, by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq == 0:
        return haversine_miles(point, start)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len_sq))
    cx, cy = ax + t * dx, ay + t * dy
    return math.hypot(px - cx, py - cy)


def distance_to_corridor_miles(
    point: tuple[float, float], corridor: Iterable[tuple[float, float]]
) -> float:
    nodes = list(corridor)
    if len(nodes) == 1:
        return haversine_miles(point, nodes[0])
    return min(
        distance_to_segment_miles(point, nodes[i], nodes[i + 1])
        for i in range(len(nodes) - 1)
    )


class GeoResolver:
    """Resolves free-text job locations against the travel model."""

    def __init__(self, gazetteer: dict[str, Any], travel: dict[str, Any]):
        self.cities: dict[str, tuple[float, float]] = {
            key.lower(): (float(v[0]), float(v[1]))
            for key, v in (gazetteer.get("cities") or {}).items()
        }
        self.state_centroids: dict[str, tuple[float, float]] = {
            key.lower(): (float(v[0]), float(v[1]))
            for key, v in (gazetteer.get("state_centroids") or {}).items()
        }
        self.travel = travel
        self.home = tuple(travel["home_anchor"])
        self.secondary = tuple(travel["secondary_anchor"])
        self.home_label = travel.get("home_label", "home")
        self.secondary_label = travel.get("secondary_label", "the second anchor")
        self.commute_corridor = [tuple(p) for p in travel["commute_corridor"]]
        self.overnight_corridor = [tuple(p) for p in travel["overnight_corridor"]]
        self.in_scope_states = {s.lower() for s in travel["in_scope_states"]}
        # city name -> [(state, coords)] for state-less lookups
        self._by_city: dict[str, list[tuple[str, tuple[float, float]]]] = {}
        for key, coords in self.cities.items():
            city, _, state = key.partition(",")
            self._by_city.setdefault(city.strip(), []).append((state.strip(), coords))

    # ------------------------------------------------------------------ parse

    @staticmethod
    def _clean(text: str) -> str:
        text = re.sub(r"\s+", " ", (text or "").replace("–", "-")).strip()
        # Workday/Taleo style "USA - CT - Hartford" or "US-MA-Boston"
        text = re.sub(r"^(?:usa?|united states)\s*-\s*", "", text, flags=re.I)
        return text

    def _candidate_segments(self, text: str) -> list[str]:
        parts = [p.strip() for p in SPLIT_PATTERN.split(text) if p and p.strip()]
        return parts or [text]

    def _lookup(self, segment: str) -> tuple[str, str, tuple[float, float], str] | None:
        """Return (city, state, coords, confidence) for one location fragment."""
        seg = segment.lower().strip(" .-")
        seg = re.sub(r"\b(u\.?s\.?a?\.?|united states(?: of america)?)\b", " ", seg)
        seg = re.sub(r"[()]", " ", seg)
        seg = re.sub(r"\s+", " ", seg).strip(" ,-")
        if not seg or seg in NOISE_TOKENS:
            return None

        state = ""
        for name, abbrev in STATE_NAMES.items():
            if re.search(rf"\b{re.escape(name)}\b", seg):
                state = abbrev
                break
        if not state:
            for token in re.findall(r"\b([a-z]{2})\b", seg):
                if token in VALID_ABBREVS:
                    state = token
                    break

        tokens = [t.strip() for t in re.split(r"[,\-]", seg) if t.strip()]
        # exact "city, st" hit
        if state:
            for token in tokens:
                key = f"{token}, {state}"
                if key in self.cities:
                    return token, state, self.cities[key], "high"
        # city name without a usable state
        for token in tokens:
            hits = self._by_city.get(token)
            if hits:
                if state:
                    for hit_state, coords in hits:
                        if hit_state == state:
                            return token, state, coords, "high"
                if len(hits) == 1:
                    return token, hits[0][0], hits[0][1], "medium"
                # ambiguous city name: prefer an in-scope state
                for hit_state, coords in hits:
                    if hit_state in self.in_scope_states:
                        return token, hit_state, coords, "low"
        if state and state in self.state_centroids:
            return "", state, self.state_centroids[state], "medium"
        if state:
            return "", state, (0.0, 0.0), "low"
        return None

    # ------------------------------------------------------------------ tiers

    def classify_point(self, coords: tuple[float, float], state: str) -> tuple[str, dict]:
        d_home = haversine_miles(coords, self.home)
        d_second = haversine_miles(coords, self.secondary)
        d_commute = distance_to_corridor_miles(coords, self.commute_corridor)
        d_overnight = distance_to_corridor_miles(coords, self.overnight_corridor)
        metrics = {
            "miles_from_home": round(d_home, 1),
            "miles_from_secondary": round(d_second, 1),
            "corridor_miles": round(min(d_commute, d_overnight), 1),
        }
        in_scope_state = (not state) or state in self.in_scope_states

        max_commute = self.travel.get("commute_max_drive_minutes")
        day_trip = (
            max_commute is None
            or self._drive_minutes(d_home) <= float(max_commute)
        )
        if (
            in_scope_state
            and d_commute <= self.travel["commute_corridor_miles"]
            and day_trip
        ):
            return "commute", metrics
        if in_scope_state and (
            d_overnight <= self.travel["overnight_corridor_miles"]
            or min(d_home, d_second) <= self.travel["overnight_max_miles"]
        ):
            return "drive_overnight", metrics
        if state and state in self.in_scope_states:
            return "fly", metrics
        if not state:
            return "unknown", metrics
        return "out_of_scope", metrics

    def _drive_minutes(self, miles: float) -> int:
        road = miles * float(self.travel.get("road_factor", 1.22))
        return int(round(road / float(self.travel.get("avg_mph", 52)) * 60))

    # ---------------------------------------------------------------- resolve

    def resolve(self, location_raw: str, company: Company | None = None) -> GeoMatch:
        text = self._clean(location_raw)
        is_remote = bool(REMOTE_PATTERNS.search(text))
        best: GeoMatch | None = None

        for segment in self._candidate_segments(text):
            hit = self._lookup(segment)
            if not hit:
                continue
            city, state, coords, confidence = hit
            tier, metrics = self.classify_point(coords, state)
            candidate = GeoMatch(
                tier=tier,
                label=self.travel["tier_labels"].get(tier, tier),
                city=city.title(),
                state=state.upper(),
                remote=is_remote,
                confidence=confidence,
                drive_minutes_home=self._drive_minutes(metrics["miles_from_home"]),
                drive_minutes_secondary=self._drive_minutes(metrics["miles_from_secondary"]),
                **metrics,
            )
            if best is None or TIER_ORDER.index(candidate.tier) < TIER_ORDER.index(best.tier):
                best = candidate

        if best is not None:
            if is_remote and best.tier == "out_of_scope":
                # "Remote - anywhere" postings that also name an out-of-scope office
                best.tier = "remote"
                best.label = self.travel["tier_labels"].get("remote", "Remote")
                best.confidence = "low"
            return best

        if is_remote:
            # No place named at all. Anchor the role to the employer's HQ so a
            # remote posting from a west-coast carrier does not slip through.
            if company and company.hq_state:
                state = company.hq_state.lower()
                if state not in self.in_scope_states:
                    return GeoMatch(
                        tier="out_of_scope",
                        label=self.travel["tier_labels"].get("out_of_scope", "Out of scope"),
                        city=company.hq_city,
                        state=company.hq_state.upper(),
                        remote=True,
                        confidence="low",
                    )
                coords = self.state_centroids.get(state)
                if coords:
                    tier, metrics = self.classify_point(coords, state)
                    return GeoMatch(
                        tier="remote" if tier != "out_of_scope" else "out_of_scope",
                        label=self.travel["tier_labels"].get("remote", "Remote"),
                        city=company.hq_city,
                        state=company.hq_state.upper(),
                        remote=True,
                        confidence="low",
                        drive_minutes_home=self._drive_minutes(metrics["miles_from_home"]),
                        drive_minutes_secondary=self._drive_minutes(metrics["miles_from_secondary"]),
                        **metrics,
                    )
            return GeoMatch(
                tier="remote",
                label=self.travel["tier_labels"].get("remote", "Remote"),
                remote=True,
                confidence="low",
            )

        return GeoMatch(tier="unknown", label="Location unclear - review", confidence="low")

    def is_hybrid_hint(self, text: str) -> bool:
        return bool(HYBRID_PATTERNS.search(text or ""))


def load_gazetteer(path: str | Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}
