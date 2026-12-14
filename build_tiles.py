#!/usr/bin/env python3
"""Builds static MTB trail tiles for the Alpha800 "MTB Trails" extension from OpenStreetMap extracts.

    python build_tiles.py OUT_DIR region1.osm.pbf [region2.osm.pbf ...]

Writes OUT_DIR/v1/<row>/<column>.json for every 0.02° square with at least one trail, and OUT_DIR/v1/coverage.json
listing the 0.25° cells the extracts cover (any highway starts there), so the extension can tell "no trails here" (404 inside a covered cell)
from "this area isn't built" (outside every cell).

Kept ways: highway=path|track|bridleway with an MTB grade or a name, plus cycleway|footway|steps with an MTB grade.
Tile format (compact JSON):
    {"v": 1, "w": [{"i": way id, "n": name or absent, "s": mtb:scale or -1, "m": mtb:scale:imba or -1,
                    "o": 1|-1|0 one-way for bikes, "x": 1 if no bikes, "h": highway,
                    "p": [lat0, lon0, dlat1, dlon1, ...] in microdegrees, deltas after the first point}]}
A way crossing tiles appears in each, cut to the part inside (plus the points just outside, so lines join up).

Data © OpenStreetMap contributors, ODbL 1.0. The tiles are a derived database under the same licence.
"""
import json
import math
import os
import sys
import time
from collections import defaultdict

import osmium

TILE_DEGREES = 0.02
COVERAGE_DEGREES = 0.25
MAX_TILE_BYTES = 90_000  # the bike computer accepts answers up to 100 KiB
TRAIL_HIGHWAYS = {"path", "track", "bridleway"}
# Named city bike lanes and footpaths aren't trails: keep these only with an MTB grade.
GRADED_ONLY_HIGHWAYS = {"cycleway", "footway", "steps"}


def level(value, top):
    """First digit of values like "2", "2+", "1;2"; -1 when there is none."""
    if not value:
        return -1
    for c in value:
        if c.isdigit():
            return min(top, int(c))
    return -1


def direction(value):
    return {"yes": 1, "true": 1, "1": 1, "-1": -1, "reverse": -1, "no": 0, "false": 0, "0": 0}.get(value)


def summarize(tags):
    """The fields the extension uses, or None for a way it doesn't want."""
    highway = tags.get("highway")
    scale = level(tags.get("mtb:scale"), 6)
    imba = level(tags.get("mtb:scale:imba"), 4)
    name = tags.get("mtb:name") or tags.get("name") or tags.get("ref")
    if highway in TRAIL_HIGHWAYS:
        if scale < 0 and imba < 0 and not name:
            return None
    elif highway in GRADED_ONLY_HIGHWAYS:
        if scale < 0 and imba < 0:
            return None
    else:
        return None
    oneway = direction(tags.get("oneway:bicycle"))
    if oneway is None:
        oneway = direction(tags.get("oneway"))
    bicycle = tags.get("bicycle")
    access = tags.get("access")
    allowed = bicycle is not None and bicycle not in ("no", "dismount")
    no_bikes = bicycle == "no" or (access in ("no", "private") and not allowed)
    out = {"s": scale, "m": imba, "o": oneway or 0, "h": highway}
    if name:
        out["n"] = name.strip()
    if no_bikes:
        out["x"] = 1
    return out


def simplify(points, tolerance_m=1.5):
    """Douglas–Peucker on a local flat projection; keeps the end points."""
    if len(points) < 3:
        return points
    lat0 = points[0][0]
    kx = 111_195 * math.cos(math.radians(lat0))
    ky = 111_195
    xy = [((lon - points[0][1]) * kx, (lat - lat0) * ky) for lat, lon in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = xy[a]
        bx, by = xy[b]
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        worst, index = -1.0, -1
        for i in range(a + 1, b):
            px, py = xy[i]
            if length == 0:
                d = math.hypot(px - ax, py - ay)
            else:
                d = abs(dy * (px - ax) - dx * (py - ay)) / length
            if d > worst:
                worst, index = d, i
        if worst > tolerance_m:
            keep[index] = True
            stack.append((a, index))
            stack.append((index, b))
    return [p for p, k in zip(points, keep) if k]


def tiles_of_segment(a, b):
    """Tiles a segment's bounding box touches (segments are short, so this is close to exact)."""
    r0 = math.floor(min(a[0], b[0]) / TILE_DEGREES)
    r1 = math.floor(max(a[0], b[0]) / TILE_DEGREES)
    c0 = math.floor(min(a[1], b[1]) / TILE_DEGREES)
    c1 = math.floor(max(a[1], b[1]) / TILE_DEGREES)
    return [(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]


def split_by_tile(points):
    """{tile: [runs of points]} where each run is the way's consecutive segments touching that tile."""
    runs = defaultdict(list)
    open_run = {}
    for i in range(1, len(points)):
        touched = set(tiles_of_segment(points[i - 1], points[i]))
        for tile in list(open_run):
            if tile not in touched:
                runs[tile].append(open_run.pop(tile))
        for tile in touched:
            if tile in open_run:
                open_run[tile].append(points[i])
            else:
                open_run[tile] = [points[i - 1], points[i]]
    for tile, run in open_run.items():
        runs[tile].append(run)
    return runs


def encode(points):
    out = []
    last_lat = last_lon = 0
    for lat, lon in points:
        ilat, ilon = round(lat * 1e6), round(lon * 1e6)
        out.append(ilat - last_lat)
        out.append(ilon - last_lon)
        last_lat, last_lon = ilat, ilon
    return out


def build(out_dir, extracts):
    tiles = defaultdict(list)
    cells = set()
    kept = 0
    # Neighbouring extracts (Spain and Andorra) both contain the ways crossing their border.
    seen = set()
    started = time.time()
    for path in extracts:
        print(f"reading {path}", flush=True)
        fp = (osmium.FileProcessor(path)
              .with_locations()
              .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
              .with_filter(osmium.filter.KeyFilter("highway")))
        for way in fp:
            try:
                points = [(n.lat, n.lon) for n in way.nodes]
            except osmium.InvalidLocationError:
                continue
            if len(points) < 2:
                continue
            # Any highway marks its coverage cell as covered.
            cells.add((math.floor(points[0][0] / COVERAGE_DEGREES), math.floor(points[0][1] / COVERAGE_DEGREES)))
            summary = summarize(way.tags)
            if summary is None or way.id in seen:
                continue
            seen.add(way.id)
            kept += 1
            points = simplify(points)
            for tile, parts in split_by_tile(points).items():
                for part in parts:
                    entry = dict(summary)
                    entry["i"] = way.id
                    entry["p"] = encode(part)
                    tiles[tile].append(entry)
    print(f"{kept} trails in {len(tiles)} tiles, {len(cells)} covered cells, {time.time() - started:.0f} s",
          flush=True)

    base = os.path.join(out_dir, "v1")
    sizes = []
    for (row, column), ways in tiles.items():
        ways.sort(key=lambda w: (w["i"], w["p"][0], w["p"][1]))
        body = json.dumps({"v": 1, "w": ways}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(body) > MAX_TILE_BYTES:
            # Very dense square: drop unrated named paths first, they matter least.
            ways = [w for w in ways if w["s"] >= 0 or w["m"] >= 0]
            body = json.dumps({"v": 1, "w": ways}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            print(f"tile {row}/{column} too large, kept graded trails only: {len(body)} bytes", flush=True)
        os.makedirs(os.path.join(base, str(row)), exist_ok=True)
        with open(os.path.join(base, str(row), f"{column}.json"), "wb") as f:
            f.write(body)
        sizes.append(len(body))
    coverage = {
        "v": 1,
        "tileDegrees": TILE_DEGREES,
        "cellDegrees": COVERAGE_DEGREES,
        "built": time.strftime("%Y-%m-%d", time.gmtime()),
        "sources": [os.path.basename(p) for p in extracts],
        "cells": sorted([r, c] for r, c in cells),
        "attribution": "© OpenStreetMap contributors, ODbL 1.0",
    }
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "coverage.json"), "w") as f:
        json.dump(coverage, f, separators=(",", ":"))
    sizes.sort()
    if sizes:
        print(f"tile bytes: total {sum(sizes) / 1e6:.1f} MB, median {sizes[len(sizes) // 2]}, "
              f"p99 {sizes[int(len(sizes) * 0.99)]}, max {sizes[-1]}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    build(sys.argv[1], sys.argv[2:])
