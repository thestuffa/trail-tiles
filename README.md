# MTB trail tiles

Static tiles of mountain bike trails from OpenStreetMap, for the [**MTB Trails**](https://github.com/thestuffa/alpha800-extensions) extension for the XCADEY ALPHA 800.
The extension downloads the few squares around the rider (or along a selected course) and shows the trail's name,
MTB difficulty and one-way warnings, and draws graded trails on the ride map.

Why static files: the bike computer's HTTP gives up after 10 s without an answer, and the public Overpass servers
are often busy or slower than that. A file from GitHub Pages answers in well under a second.

## What's in a tile

`v1/<row>/<column>.json` covers the square from `row × 0.02°` to `(row + 1) × 0.02°` latitude and likewise for
longitude (about 2.2 × 1.6 km in Spain). Squares without trails have no file. `v1/coverage.json` lists the 0.25° cells
(about 25 km) that were built, so a missing square inside them means "no trails here".

Kept ways: `highway=path|track|bridleway` with `mtb:scale`, `mtb:scale:imba`, `name` or `mtb:name`, and
`highway=cycleway|footway|steps` with an MTB grade (named city bike lanes aren't trails). Each tile is compact JSON:

```json
{"v": 1, "w": [{"i": 525107701, "n": "Ruggetta", "s": 1, "m": -1, "o": 0, "h": "path",
                "p": [44189523, 8342784, -147, -16, ...]}]}
```

`i` way id · `n` name (`mtb:name`, else `name`, else `ref`) · `s` mtb:scale 0–6 · `m` mtb:scale:imba 0–4 (-1 when
absent) · `o` one-way for bikes (1 along, -1 against, 0 both) · `x` 1 when bikes aren't allowed · `h` highway ·
`p` points in microdegrees, the first absolute and then deltas. Lines are simplified to 1.5 m. A way crossing squares
is cut into the part inside each square, overlapping by one segment so the pieces join.

## Build

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest test_build_tiles
.venv/bin/python build_tiles.py out region.osm.pbf [more.osm.pbf ...]
```

The **Build trail tiles** workflow does this monthly for the regions in `regions.txt` (Geofabrik extract paths) and
publishes the result to GitHub Pages. Add a region by adding a line (a path that exists on both download sites); the Pages site is limited to about 1 GB.

## Road tiles

`roads/v1/<row>/<column>.bin`, on the same 0.02° grid, holds every way a bike can ride (roads from trunk down to
living streets, tracks, paths, bridleways, cycleways and footways other than sidewalks) with the elevation of each
point, for the [**Climbs Ahead**](https://github.com/thestuffa/alpha800-extensions/tree/main/extensions/climbs)
extension. Ways are split at junctions, simplified to 5 m and cut exactly at square borders, so pieces meet at the
same point. The binary format is described at the top of `build_roads.py`; `roads/v1/coverage.json` lists the
cells built, as for trails.

Elevation comes from the [Copernicus GLO-90](https://spacedata.copernicus.eu/collections/copernicus-digital-elevation-model)
terrain model (© DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by
the European Union and ESA), read from its open copy on AWS. The workflow keeps the downloaded terrain tiles
between runs.

```sh
.venv/bin/python -m unittest test_build_roads
.venv/bin/python build_roads.py out dem region.osm.pbf [more.osm.pbf ...]
```

## Licence

The code is under the [MIT License](LICENSE). The data isn't: it's © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), under the
[Open Database License 1.0](https://opendatacommons.org/licenses/odbl/). The tiles are a derived database and are
published under the ODbL too. Extracts come from the [openstreetmap.fr mirror](https://download.openstreetmap.fr/extracts/), with [Geofabrik](https://download.geofabrik.de/) as fallback.
