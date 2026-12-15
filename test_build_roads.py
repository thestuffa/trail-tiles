import os
import tempfile
import unittest

import build_roads as b


class FakeDem:
    """A plane rising 10 m per 0.001° of latitude northwards."""

    def at(self, lat, lon):
        return (lat - 40) * 10_000


class RoadClassTest(unittest.TestCase):
    def test_classes(self):
        self.assertEqual(0, b.road_class({"highway": "secondary"}))
        self.assertEqual(1, b.road_class({"highway": "residential"}))
        self.assertEqual(2, b.road_class({"highway": "track"}))
        self.assertEqual(3, b.road_class({"highway": "path"}))

    def test_left_out(self):
        self.assertIsNone(b.road_class({"highway": "motorway"}))
        self.assertIsNone(b.road_class({"highway": "footway", "footway": "sidewalk"}))
        self.assertIsNone(b.road_class({"highway": "path", "bicycle": "no"}))
        self.assertIsNone(b.road_class({"highway": "track", "access": "private"}))
        self.assertEqual(2, b.road_class({"highway": "track", "access": "private", "bicycle": "yes"}))
        self.assertIsNone(b.road_class({"highway": "pedestrian"}))


class GeometryTest(unittest.TestCase):
    def test_split_at_junctions(self):
        points = list(range(6))
        pieces = b.split_at(points, lambda i: i in (2, 4))
        self.assertEqual([[0, 1, 2], [2, 3, 4], [4, 5]], pieces)

    def test_split_without_junctions(self):
        self.assertEqual([[0, 1, 2]], b.split_at([0, 1, 2], lambda i: False))

    def test_simplify_keeps_corners(self):
        line = [(40.0, 2.0), (40.0, 2.0005), (40.0, 2.001), (40.001, 2.001)]
        self.assertEqual([(40.0, 2.0), (40.0, 2.001), (40.001, 2.001)], b.simplify(line))

    def test_cut_at_shared_border_point(self):
        # From inside square (2000, 100) east across the border at lon 2.02 (202000 units).
        runs = b.cut_by_tile([(4_000_500, 201_000), (4_000_700, 203_000)])
        self.assertEqual({(2000, 100), (2000, 101)}, set(runs))
        west = runs[(2000, 100)][0]
        east = runs[(2000, 101)][0]
        self.assertEqual(west[-1], east[0])
        self.assertEqual(202_000, west[-1][1])
        self.assertEqual(4_000_600, west[-1][0])

    def test_cut_across_a_corner(self):
        runs = b.cut_by_tile([(3_999_900, 201_900), (4_000_100, 202_100)])
        self.assertEqual(2, len(runs))  # through the corner itself
        for tile_runs in runs.values():
            for run in tile_runs:
                self.assertGreaterEqual(len(run), 2)

    def test_reentering_square_makes_two_runs(self):
        runs = b.cut_by_tile([(4_000_500, 201_900), (4_000_600, 202_100), (4_000_700, 201_900)])
        self.assertEqual(2, len(runs[(2000, 100)]))
        self.assertEqual(1, len(runs[(2000, 101)]))


class EncodingTest(unittest.TestCase):
    def test_round_trip(self):
        pieces = [(2, [(4_000_500, 201_000, 812), (4_000_480, 201_050, 815), (4_000_400, 200_990, 790)]),
                  (0, [(-3_300_000, -7_000_000, -2), (-3_300_010, -7_000_020, 0)])]
        self.assertEqual(pieces, b.decode_tile(b.encode_tile(pieces)))

    def test_zigzag(self):
        self.assertEqual([0, 1, 2, 3, 4], [b.zigzag(v) for v in (0, -1, 1, -2, 2)])


class DemTest(unittest.TestCase):
    def test_bilinear_between_centres(self):
        grid = [[10, 20], [30, 40]]  # north row first
        self.assertAlmostEqual(25, b.sample(grid, 0.5, 0.5))
        self.assertAlmostEqual(10, b.sample(grid, 0.9, 0.1))  # clamped at the north-west centre
        self.assertAlmostEqual(40, b.sample(grid, 0.1, 0.9))

    def test_no_data_is_zero(self):
        self.assertEqual(0, b.sample([[-32767.0]], 0.5, 0.5))
        self.assertEqual(0, b.sample([[float("nan")]], 0.5, 0.5))

    def test_tile_names(self):
        self.assertEqual("Copernicus_DSM_COG_30_N41_00_E002_00_DEM", b.Dem.name(41, 2))
        self.assertEqual("Copernicus_DSM_COG_30_S03_00_W071_00_DEM", b.Dem.name(-3, -71))


class BuildTest(unittest.TestCase):
    def test_build_end_to_end(self):
        # Two ways crossing at node 3, a dead-end track, and a motorway that only marks coverage.
        data = [
            (1, 1, [(1, 40.0105, 2.0105), (2, 40.0110, 2.0110), (3, 40.0115, 2.0115), (4, 40.0120, 2.0300)]),
            (2, 2, [(5, 40.0100, 2.0115), (3, 40.0115, 2.0115), (6, 40.0130, 2.0115)]),
            (3, None, [(7, 40.0105, 2.0105), (8, 40.0106, 2.0106)]),
        ]
        with tempfile.TemporaryDirectory() as out:
            b.build(out, FakeDem(), ["test"], read=lambda paths: iter(data))
            base = os.path.join(out, "roads", "v1")
            files = sorted(os.listdir(os.path.join(base, "2000")))
            self.assertEqual(["100.bin", "101.bin"], files)
            with open(os.path.join(base, "2000", "100.bin"), "rb") as f:
                pieces = b.decode_tile(f.read())
            # Way 1 split at the junction (node 3), and cut at the square border; way 2 split in two.
            junction = (4_001_150, 201_150)
            ends = [p[1][0][:2] for p in pieces] + [p[1][-1][:2] for p in pieces]
            self.assertEqual(4, ends.count(junction))
            for cls, points in pieces:
                for lat, lon, elevation in points:
                    self.assertEqual(round((lat / 1e5 - 40) * 10_000), elevation)
            with open(os.path.join(base, "coverage.json")) as f:
                self.assertIn('"cells":[[160,8]]', f.read())


if __name__ == "__main__":
    unittest.main()
