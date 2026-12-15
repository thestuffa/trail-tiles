#!/usr/bin/env python3
"""Builds static road tiles with elevation for the ALPHA 800 "Climbs Ahead" extension from OpenStreetMap extracts.

    python build_roads.py OUT_DIR DEM_DIR region1.osm.pbf [region2.osm.pbf ...]

Writes OUT_DIR/roads/v1/<row>/<column>.bin for every 0.02° square with a rideable way, and OUT_DIR/roads/v1/coverage.json
listing the 0.25° cells the extracts cover. Elevation comes from the Copernicus GLO-90 terrain model; its 1° tiles
are downloaded into DEM_DIR as needed.

Kept ways: roads bikes may use (trunk down to residential and living streets), tracks, paths, bridleways, cycleways
and footways other than sidewalks and crossings, without bicycle=no or access=no|private. Ways are split at every
node they share with another kept way (junctions), simplified to SIMPLIFY_M, and cut exactly at square borders, so
pieces in neighbouring squares meet at the same point. A junction is wherever pieces share a point.

Tile format, all integers as varints (signed ones zigzag-encoded):
    magic b"RT", version 1, then per piece: class (0 main road, 1 minor road, 2 track, 3 path),
    point count, then per point: latitude and longitude in 1e-5 degrees and elevation in metres,
    the first point absolute and the rest as differences from the previous point.

Data © OpenStreetMap contributors, ODbL 1.0, and Copernicus GLO-90 (© DLR e.V. 2010-2014 and © Airbus Defence and
Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA). The tiles are a derived database
under ODbL.
"""
import json
import math
import os
import sys
import time
import urllib.request
from collections import defaultdict

TILE_DEGREES = 0.02
COVERAGE_DEGREES = 0.25
SCALE = 100_000  # 1e-5 degrees, about 1.1 m
SIMPLIFY_M = 5.0
MAX_TILE_BYTES = 90_000  # the bike computer accepts answers up to 100 KiB
MAIN = {"trunk", "primary", "secondary", "trunk_link", "primary_link", "secondary_link"}
MINOR = {"tertiary", "tertiary_link", "unclassified", "residential", "living_street"}
TRACK = {"track"}
PATH = {"path", "bridleway", "cycleway", "footway"}
DEM_URL = "https://copernicus-dem-90m.s3.amazonaws.com/{name}/{name}.tif"


def road_class(tags):
    """0–3 for a way a bike can ride, None otherwise."""
    highway = tags.get("highway")
    if highway in MAIN:
        cls = 0
    elif highway in MINOR:
        cls = 1
    elif highway in TRACK:
        cls = 2
    elif highway in PATH:
        if highway == "footway" and tags.get("footway") in ("sidewalk", "crossing"):
            return None
        cls = 3
    else:
        return None
    bicycle = tags.get("bicycle")
    if bicycle in ("no", "dismount"):
        return None
    if tags.get("access") in ("no", "private") and bicycle not in ("yes", "designated", "permissive"):
        return None
    if tags.get("area") == "yes":
        return None
    return cls


def simplify(points, tolerance_m=SIMPLIFY_M):
    """Douglas–Peucker on a local flat projection; keeps the end points. Points are (lat, lon, ...)."""
    if len(points) < 3:
        return list(points)
    lat0 = points[0][0]
    kx = 111_195 * math.cos(math.radians(lat0))
    ky = 111_195
    xy = [((p[1] - points[0][1]) * kx, (p[0] - lat0) * ky) for p in points]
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
            d = math.hypot(px - ax, py - ay) if length == 0 else abs(dy * (px - ax) - dx * (py - ay)) / length
            if d > worst:
                worst, index = d, i
        if worst > tolerance_m:
            keep[index] = True
            stack.append((a, index))
            stack.append((index, b))
    return [p for p, k in zip(points, keep) if k]


def split_at(points, junction):
    """Pieces of a way between junctions: junction(i) is true for points shared with other ways."""
    pieces = []
    start = 0
    for i in range(1, len(points)):
        if i == len(points) - 1 or junction(i):
            if i > start:
                pieces.append(points[start:i + 1])
            start = i
    return pieces


def to_units(points):
    """(lat, lon) in degrees to integer 1e-5 degrees, dropping repeated points."""
    out = []
    for p in points:
        q = (round(p[0] * SCALE), round(p[1] * SCALE))
        if not out or out[-1] != q:
            out.append(q)
    return out


def cut_by_tile(points):
    """{(row, column): [runs]} with each run cut at the square borders at an exact shared point.

    Points are integer 1e-5 degrees, so a border is a whole number of units (2000 per square) and a crossing point
    is computed the same way from both sides.
    """
    size = round(TILE_DEGREES * SCALE)
    runs = defaultdict(list)
    current, tile = None, None
    for i in range(1, len(points)):
        a, b = points[i - 1], points[i]
        # Parameters where the segment crosses a border, in order.
        ts = set()
        for axis in (0, 1):
            lo, hi = sorted((a[axis], b[axis]))
            k = math.floor(lo / size) + 1
            while k * size < hi:
                ts.add((k * size - a[axis]) / (b[axis] - a[axis]))
                k += 1
        cuts = [a] + [(round(a[0] + t * (b[0] - a[0])), round(a[1] + t * (b[1] - a[1]))) for t in sorted(ts)] + [b]
        for j in range(1, len(cuts)):
            p, q = cuts[j - 1], cuts[j]
            if p == q:
                continue
            mid = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
            t = (math.floor(mid[0] / size), math.floor(mid[1] / size))
            if t != tile:
                if current is not None and len(current) > 1:
                    runs[tile].append(current)
                current, tile = [p], t
            current.append(q)
    if current is not None and len(current) > 1:
        runs[tile].append(current)
    return runs


def varint(value, out):
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return


def zigzag(value):
    return (value << 1) ^ (value >> 63) if value < 0 else value << 1


def encode_piece(cls, points, out):
    """points: (lat units, lon units, elevation m)."""
    varint(cls, out)
    varint(len(points), out)
    last = (0, 0, 0)
    for p in points:
        for k in range(3):
            varint(zigzag(p[k] - last[k]), out)
        last = p


def encode_tile(pieces):
    out = bytearray(b"RT")
    varint(1, out)
    for cls, points in pieces:
        encode_piece(cls, points, out)
    return bytes(out)


def read_varint(data, pos):
    value = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def decode_tile(data):
    """For tests: [(class, [(lat units, lon units, elevation)])]."""
    assert data[:2] == b"RT"
    version, pos = read_varint(data, 2)
    assert version == 1
    pieces = []
    while pos < len(data):
        cls, pos = read_varint(data, pos)
        n, pos = read_varint(data, pos)
        last = [0, 0, 0]
        points = []
        for _ in range(n):
            for k in range(3):
                z, pos = read_varint(data, pos)
                last[k] += (z >> 1) ^ -(z & 1)
            points.append(tuple(last))
        pieces.append((cls, points))
    return pieces


class Dem:
    """Copernicus GLO-90 elevation, bilinear between cell centres; 0 at sea and where there is no tile."""

    def __init__(self, directory, fetch=True):
        self.directory = directory
        self.fetch = fetch
        self.grids = {}

    @staticmethod
    def name(lat_cell, lon_cell):
        ns = "N" if lat_cell >= 0 else "S"
        ew = "E" if lon_cell >= 0 else "W"
        return f"Copernicus_DSM_COG_30_{ns}{abs(lat_cell):02d}_00_{ew}{abs(lon_cell):03d}_00_DEM"

    def grid(self, lat_cell, lon_cell):
        key = (lat_cell, lon_cell)
        if key not in self.grids:
            self.grids[key] = self.load(lat_cell, lon_cell)
        return self.grids[key]

    def load(self, lat_cell, lon_cell):
        name = self.name(lat_cell, lon_cell)
        path = os.path.join(self.directory, name + ".tif")
        if not os.path.exists(path) and self.fetch:
            os.makedirs(self.directory, exist_ok=True)
            try:
                request = urllib.request.Request(DEM_URL.format(name=name),
                                                 headers={"User-Agent": "alpha800-road-tiles"})
                with urllib.request.urlopen(request, timeout=120) as response, open(path + ".part", "wb") as f:
                    f.write(response.read())
                os.replace(path + ".part", path)
            except Exception as e:  # sea tiles don't exist (403/404)
                print(f"no elevation for {name}: {e}", flush=True)
                open(path + ".none", "w").close()
        if not os.path.exists(path):
            return None
        import rasterio  # only needed when building for real
        with rasterio.open(path) as src:
            return src.read(1)

    def at(self, lat, lon):
        lat_cell, lon_cell = math.floor(lat), math.floor(lon)
        g = self.grid(lat_cell, lon_cell)
        if g is None:
            return 0
        return sample(g, lat - lat_cell, lon - lon_cell)


def sample(g, fy, fx):
    """Bilinear value at fractions (fy north from the cell's south edge, fx east) of a grid stored north row first,
    with pixel centres at half steps."""
    rows, cols = len(g), len(g[0])
    y = (1 - fy) * rows - 0.5
    x = fx * cols - 0.5
    y0 = min(max(int(math.floor(y)), 0), rows - 1)
    x0 = min(max(int(math.floor(x)), 0), cols - 1)
    y1, x1 = min(y0 + 1, rows - 1), min(x0 + 1, cols - 1)
    ty = min(max(y - y0, 0), 1)
    tx = min(max(x - x0, 0), 1)
    top = g[y0][x0] * (1 - tx) + g[y0][x1] * tx
    bottom = g[y1][x0] * (1 - tx) + g[y1][x1] * tx
    value = top * (1 - ty) + bottom * ty
    return 0 if value != value or value < -500 else value


def ways(paths):
    """(id, class, [(node id, lat, lon)]) for the kept ways of the extracts, each way once."""
    import osmium
    seen = osmium.index.IdSet()
    for path in paths:
        fp = (osmium.FileProcessor(path)
              .with_locations()
              .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
              .with_filter(osmium.filter.KeyFilter("highway")))
        for way in fp:
            if way.id in seen:
                continue
            cls = road_class(way.tags)
            if cls is None:
                yield way.id, None, [(n.ref, n.lat, n.lon) for n in way.nodes if n.location.valid()]
                continue
            seen.set(way.id)
            try:
                nodes = [(n.ref, n.lat, n.lon) for n in way.nodes]
            except osmium.InvalidLocationError:
                continue
            if len(nodes) >= 2:
                yield way.id, cls, nodes


def build(out_dir, dem, extracts, read=ways):
    import osmium
    started = time.time()
    # First pass: nodes used by two kept ways (or twice by one) are junctions; any highway marks its cell built.
    once, twice = osmium.index.IdSet(), osmium.index.IdSet()
    cells = set()
    for _, cls, nodes in read(extracts):
        if nodes:
            cells.add((math.floor(nodes[0][1] / COVERAGE_DEGREES), math.floor(nodes[0][2] / COVERAGE_DEGREES)))
        if cls is None:
            continue
        for ref, _, _ in nodes:
            if ref in once:
                twice.set(ref)
            else:
                once.set(ref)
    print(f"junctions found in {time.time() - started:.0f} s", flush=True)

    tiles = defaultdict(list)
    kept = 0
    for _, cls, nodes in read(extracts):
        if cls is None:
            continue
        kept += 1
        refs = [n[0] for n in nodes]
        for piece in split_at(nodes, lambda i: refs[i] in twice):
            units = to_units(simplify([(lat, lon) for _, lat, lon in piece]))
            if len(units) < 2:
                continue
            for tile, runs in cut_by_tile(units).items():
                for run in runs:
                    points = [(lat, lon, round(dem.at(lat / SCALE, lon / SCALE))) for lat, lon in run]
                    tiles[tile].append((cls, points))
    print(f"{kept} ways in {len(tiles)} tiles, {len(cells)} covered cells, {time.time() - started:.0f} s",
          flush=True)
    write(out_dir, tiles, cells, extracts)


def write(out_dir, tiles, cells, extracts):
    base = os.path.join(out_dir, "roads", "v1")
    sizes = []
    for (row, column), pieces in tiles.items():
        pieces.sort(key=lambda p: (p[0], p[1][0]))
        body = encode_tile(pieces)
        # Very dense square (a city centre): leave out paths, then minor roads, which matter least for climbs.
        for drop in (3, 1):
            if len(body) <= MAX_TILE_BYTES:
                break
            pieces = [p for p in pieces if p[0] != drop]
            body = encode_tile(pieces)
            print(f"tile {row}/{column} too large, left out class {drop}: {len(body)} bytes", flush=True)
        os.makedirs(os.path.join(base, str(row)), exist_ok=True)
        with open(os.path.join(base, str(row), f"{column}.bin"), "wb") as f:
            f.write(body)
        sizes.append(len(body))
    coverage = {
        "v": 1,
        "tileDegrees": TILE_DEGREES,
        "cellDegrees": COVERAGE_DEGREES,
        "built": time.strftime("%Y-%m-%d", time.gmtime()),
        "sources": [os.path.basename(p) for p in extracts],
        "cells": sorted([r, c] for r, c in cells),
        "attribution": "© OpenStreetMap contributors, ODbL 1.0; elevation: Copernicus GLO-90 © DLR e.V. "
                       "2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the "
                       "European Union and ESA",
    }
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "coverage.json"), "w") as f:
        json.dump(coverage, f, separators=(",", ":"))
    sizes.sort()
    if sizes:
        print(f"tile bytes: total {sum(sizes) / 1e6:.1f} MB, median {sizes[len(sizes) // 2]}, "
              f"p99 {sizes[int(len(sizes) * 0.99)]}, max {sizes[-1]}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    build(sys.argv[1], Dem(sys.argv[2]), sys.argv[3:])
