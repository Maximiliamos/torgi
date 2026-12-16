"""Pure GeoJSON geometry utilities for cadastral and geocoding providers.

Extracted from geo.py (BAT-308), preserving its public import surface and
coordinate-system heuristics. No network, database or provider-specific state.
"""

from __future__ import annotations

from typing import Any
import math


def centroid_from_geometry(geom: dict | None) -> tuple[float | None, float | None]:
    if not geom:
        return None, None

    coords = geom.get("coordinates")
    if not coords:
        return None, None

    if geom.get("type") in {"Polygon", "MultiPolygon"}:
        return _surface_point([coords] if geom["type"] == "Polygon" else coords)

    points = []

    def collect(obj):
        if isinstance(obj, list):
            if len(obj) >= 2 and all(isinstance(x, (int, float)) for x in obj[:2]):
                points.append(obj)
            else:
                for item in obj:
                    collect(item)

    collect(coords)

    if not points:
        return None, None

    lon = sum(p[0] for p in points) / len(points)
    lat = sum(p[1] for p in points) / len(points)

    return lat, lon


def to_geojson_geometry(geom: dict | None) -> dict | None:
    if not geom:
        return None

    if geom.get("type") and geom.get("coordinates"):
        return {
            "type": geom["type"],
            "coordinates": geom["coordinates"],
        }

    return None


def json_like_text(value: Any) -> str:
    return str(value)


def web_mercator_to_wgs84(x: float, y: float) -> tuple[float, float]:
    radius = 6378137.0
    lon = (x / radius) * 180.0 / math.pi
    lat = math.degrees(math.atan(math.sinh(y / radius)))
    return lon, lat


def geometry_to_wgs84(geom: dict | None) -> dict | None:
    if not geom:
        return None

    coords = geom.get("coordinates")
    if not coords:
        return to_geojson_geometry(geom)

    def convert(obj):
        if isinstance(obj, list):
            if len(obj) >= 2 and all(isinstance(x, (int, float)) for x in obj[:2]):
                x, y = float(obj[0]), float(obj[1])
                if abs(x) > 180 or abs(y) > 90:
                    return list(web_mercator_to_wgs84(x, y))
                return [x, y]
            return [convert(item) for item in obj]
        return obj

    return {
        "type": geom.get("type"),
        "coordinates": convert(coords),
    }


def _surface_point(polygons: Any) -> tuple[float | None, float | None]:
    """Scan between vertex levels. Subtract holes, choose the widest inner interval."""
    best = 0.0
    point: tuple[float | None, float | None] = (None, None)
    try:
        for polygon in polygons:
            if not polygon:
                return None, None
            rings = []
            levels = set()
            for ring in polygon:
                if len(ring) < 3:
                    return None, None
                vertices = []
                for pos in ring:
                    x, y = pos[:2]
                    if not all(type(v) in (int, float) and math.isfinite(v) for v in (x, y)):
                        return None, None
                    vertices.append((x, y))
                    levels.add(y)
                rings.append(list(zip(vertices, vertices[1:] + vertices[:1])))
            ys = sorted(levels)
            # Bound work for cadastral contours with thousands of vertices.
            gaps = sorted(zip(ys, ys[1:]), key=lambda pair: pair[1] - pair[0], reverse=True)
            for lo, hi in gaps[:32]:
                mid = (lo + hi) / 2
                if not lo < mid < hi:
                    continue
                spans: list[tuple[float, float]] = []
                for index, edges in enumerate(rings):
                    xs = sorted(x + (u - x) * (mid - y) / (v - y)
                                for (x, y), (u, v) in edges if (y < mid) != (v < mid))
                    if len(xs) % 2:
                        return None, None
                    pairs = list(zip(xs[::2], xs[1::2]))
                    if not index:
                        spans = pairs
                        continue
                    for a, b in pairs:
                        spans = [(l, r) for left, right in spans
                                 for l, r in ((left, min(right, a)), (max(left, b), right)) if l < r]
                for left, right in spans:
                    centre = (left + right) / 2
                    if right - left > best and left < centre < right:
                        point = mid, centre
                        best = right - left
    except (TypeError, ValueError, OverflowError, IndexError, KeyError):
        return None, None
    return point
