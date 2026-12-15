"""Tests for app/domain.py. Run from stage-1/: python -m unittest discover -s tests"""
import unittest

from app.domain import (
    Advisory, Exposure, fix_by_for, format_version, in_ranges, in_windows,
    is_id, is_package_name, parse_version, weight,
)


class VersionTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_version("1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("0.0.0"), (0, 0, 0))
        self.assertEqual(parse_version("999999999.0.10"), (999999999, 0, 10))

    def test_invalid(self):
        for bad in ["", "1.2", "1.2.3.4", "01.2.3", "1.02.3", "1.2.03", "1.2.3 ", " 1.2.3",
                    "1.2.3\n", "v1.2.3", "1.2.-3", "1000000000.0.0", "1..3", "a.b.c",
                    "１.2.3", "1.2.3-rc1", None, 1, (1, 2, 3)]:
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_version(bad)

    def test_order_is_numeric(self):
        self.assertGreater(parse_version("1.10.0"), parse_version("1.9.0"))
        self.assertLess(parse_version("1.9.9"), parse_version("2.0.0"))

    def test_format_round_trip(self):
        for text in ["0.0.0", "1.10.0", "12.0.999999999"]:
            self.assertEqual(format_version(parse_version(text)), text)


class RangeTests(unittest.TestCase):
    def test_bounds(self):
        r = ((1, 0, 0), (1, 2, 0))
        self.assertFalse(in_ranges((0, 9, 9), (r,)))
        self.assertTrue(in_ranges((1, 0, 0), (r,)))       # introduced is inclusive
        self.assertTrue(in_ranges((1, 1, 99), (r,)))
        self.assertFalse(in_ranges((1, 2, 0), (r,)))      # fixed is exclusive

    def test_open_ends(self):
        self.assertTrue(in_ranges((0, 0, 0), ((None, (1, 0, 0)),)))
        self.assertTrue(in_ranges((9, 9, 9), (((1, 0, 0), None),)))
        self.assertTrue(in_ranges((5, 5, 5), ((None, None),)))

    def test_any_of_several(self):
        ranges = (((1, 0, 0), (1, 2, 0)), ((2, 0, 0), (2, 1, 0)))
        self.assertTrue(in_ranges((2, 0, 5), ranges))
        self.assertFalse(in_ranges((1, 5, 0), ranges))
        self.assertFalse(in_ranges((1, 5, 0), ()))


class NameTests(unittest.TestCase):
    def test_package(self):
        self.assertTrue(is_package_name("libz"))
        self.assertTrue(is_package_name("0-a"))
        self.assertTrue(is_package_name("a" * 64))
        for bad in ["", "-a", "A", "a_b", "a" * 65, "a\n", None]:
            self.assertFalse(is_package_name(bad), repr(bad))

    def test_id(self):
        self.assertTrue(is_id("d1"))
        self.assertTrue(is_id("A:b.c-d_e"))
        self.assertTrue(is_id("x" * 64))
        for bad in ["", "a/b", "x" * 65, "a b", "a\n", 3]:
            self.assertFalse(is_id(bad), repr(bad))


class RuleTests(unittest.TestCase):
    def test_windows(self):
        self.assertTrue(in_windows(7, (0,)))
        self.assertTrue(in_windows(10, (3, 5)))
        self.assertFalse(in_windows(11, (3, 5)))

    def test_fix_by(self):
        self.assertEqual(fix_by_for(100, 4), 11)
        self.assertEqual(fix_by_for(90, 4), 11)
        self.assertEqual(fix_by_for(89, 4), 34)
        self.assertEqual(fix_by_for(70, 4), 34)
        self.assertEqual(fix_by_for(69, 4), 94)
        self.assertEqual(fix_by_for(40, 4), 94)
        self.assertEqual(fix_by_for(39, 4), 184)
        self.assertEqual(fix_by_for(0, 0), 180)

    def test_weight(self):
        adv = Advisory("A1", "libz", (((1, 0, 0), (1, 2, 0)),), 75, 120, 3, None)
        exp = Exposure("d1", "A1", "libz", 4, 34)
        self.assertEqual(weight(exp, adv, 3, 10), 225)
        self.assertEqual(weight(exp, adv, 3, 34), 225)          # on fix_by: not overdue
        self.assertEqual(weight(exp, adv, 3, 35), 225 * 5)
        flagged = Advisory("A1", "libz", adv.ranges, 75, 120, 3, 9)
        self.assertEqual(weight(exp, flagged, 3, 8), 225)
        self.assertEqual(weight(exp, flagged, 3, 9), 2250)      # exploited_day <= d
        self.assertEqual(weight(exp, flagged, 3, 35), 2250 * 5)


if __name__ == "__main__":
    unittest.main()
