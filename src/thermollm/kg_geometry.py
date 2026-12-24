"""Geometry derived from EnergyPlus 24.1 surface coordinates (metres)."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

Vec = tuple[float, float, float]


def vertices(record: dict) -> list[Vec]:
    if "vertices" in record:
        return [tuple(float(p[f"vertex_{axis}_coordinate"]) for axis in "xyz")
                for p in record["vertices"]]
    return [tuple(float(record[f"vertex_{i}_{axis}_coordinate"]) for axis in "xyz")
            for i in range(1, int(record.get("number_of_vertices", 0)) + 1)]


def rotate(v: Vec, clockwise: float) -> Vec:
    theta = math.radians(clockwise)
    c, s = math.cos(theta), math.sin(theta)
    x, y, z = v
    return (c*x+s*y, -s*x+c*y, z)


def world_vertices(record: dict, zone: dict, building_north: float,
                   coordinate_system: str) -> list[Vec]:
    points = vertices(record)
    if coordinate_system.casefold() == "world":
        return points
    if coordinate_system.casefold() != "relative":
        raise ValueError(f"Unsupported coordinate system: {coordinate_system}")
    origin = tuple(float(zone.get(f"{axis}_origin", 0)) for axis in "xyz")
    return [rotate(tuple(a+b for a, b in zip(
        rotate(p, float(zone.get("direction_of_relative_north", 0))), origin)),
        building_north) for p in points]


def subtract(a: Vec, b: Vec) -> Vec:
    return tuple(x-y for x, y in zip(a, b))


def cross(a: Vec, b: Vec) -> Vec:
    return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])


def dot(a: Vec, b: Vec) -> float:
    return sum(x*y for x, y in zip(a, b))


def bearing(v: Vec) -> float | None:
    if math.hypot(v[0], v[1]) < 1e-9:
        return None
    return math.degrees(math.atan2(v[0], v[1])) % 360


@dataclass(frozen=True)
class Polygon:
    area: float
    centroid: Vec
    normal: Vec
    azimuth: float | None
    tilt: float


def polygon(points: Sequence[Vec], clockwise: bool = False) -> Polygon:
    if len(points) < 3:
        raise ValueError("A surface requires at least three vertices")
    origin = points[0]
    vectors = [cross(subtract(points[i], origin), subtract(points[i+1], origin))
               for i in range(1, len(points)-1)]
    normal_sum = tuple(sum(v[j] for v in vectors) for j in range(3))
    length = math.sqrt(dot(normal_sum, normal_sum))
    if length < 1e-9:
        raise ValueError("Degenerate surface")
    n = tuple(t/length for t in normal_sum)
    if any(abs(dot(subtract(p, origin), n)) > 1e-5 for p in points):
        raise ValueError("Non-planar surface")
    weights = [dot(v, n)/2 for v in vectors]
    area = sum(weights)
    centroid = tuple(sum(w*(origin[j]+points[i+1][j]+points[i+2][j])/3
                         for i,w in enumerate(weights))/area for j in range(3))
    if clockwise:
        n = tuple(-x for x in n)
    return Polygon(area, centroid, n, bearing(n),
                   math.degrees(math.acos(max(-1, min(1, n[2])))))
