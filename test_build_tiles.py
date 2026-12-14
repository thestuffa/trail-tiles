"""Tests for the tag rules and geometry helpers in build_tiles.py: python -m unittest test_build_tiles"""
import unittest

import build_tiles as b


class TagRules(unittest.TestCase):
    def test_grades(self):
        self.assertEqual(b.level("2+", 6), 2)
        self.assertEqual(b.level("1;2", 6), 1)
        self.assertEqual(b.level("easy", 6), -1)
        self.assertEqual(b.level("9", 4), 4)

    def test_which_ways_are_kept(self):
        self.assertIsNone(b.summarize({"highway": "path"}))
        self.assertIsNone(b.summarize({"highway": "footway", "name": "Promenade"}))
        self.assertIsNone(b.summarize({"highway": "residential", "mtb:scale": "1"}))
        self.assertEqual(b.summarize({"highway": "footway", "mtb:scale": "2"})["s"], 2)
        self.assertIsNone(b.summarize({"highway": "cycleway", "name": "Carril bici"}))
        self.assertEqual(b.summarize({"highway": "cycleway", "mtb:scale": "0"})["s"], 0)
        self.assertEqual(b.summarize({"highway": "track", "name": "Forest road"})["n"], "Forest road")

    def test_names_oneway_and_access(self):
        tags = {"highway": "path", "name": "Plain", "mtb:name": "MTB name", "oneway": "yes",
                "oneway:bicycle": "no", "mtb:scale:imba": "3"}
        s = b.summarize(tags)
        self.assertEqual((s["n"], s["o"], s["m"], s["s"]), ("MTB name", 0, 3, -1))
        self.assertNotIn("x", s)
        tags.update({"oneway:bicycle": "-1", "access": "no"})
        s = b.summarize(tags)
        self.assertEqual((s["o"], s["x"]), (-1, 1))
        tags["bicycle"] = "designated"
        self.assertNotIn("x", b.summarize(tags))


class Geometry(unittest.TestCase):
    def test_simplify_drops_points_on_a_straight_line(self):
        line = [(44.0 + i * 0.0001, 8.0) for i in range(10)]
        self.assertEqual(b.simplify(line), [line[0], line[-1]])
        bent = line + [(44.0009, 8.001)]
        self.assertEqual(len(b.simplify(bent)), 3)

    def test_split_by_tile_keeps_the_crossing_segment_in_both(self):
        # Crosses the 44.02 row boundary between the 2nd and 3rd point.
        points = [(44.010, 8.01), (44.015, 8.01), (44.025, 8.01), (44.030, 8.01)]
        runs = b.split_by_tile(points)
        self.assertEqual(runs[(2200, 400)], [points[:3]])
        self.assertEqual(runs[(2201, 400)], [points[1:]])

    def test_encode_uses_microdegree_deltas(self):
        self.assertEqual(b.encode([(1.0, 2.0), (1.00001, 1.99998)]), [1000000, 2000000, 10, -20])


if __name__ == "__main__":
    unittest.main()
