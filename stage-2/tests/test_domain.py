"""Tests for app/domain.py (stage 2). Run from stage-2/: python -m unittest discover -s tests"""
import pickle
import random
import unittest

from app.domain import (
    ECOSYSTEMS, Advisory, Exposure, Version, fix_by_for, format_version, in_ranges,
    in_windows, is_ecosystem, is_frozen, is_id, is_package_name, parse_version, weight,
)


def V(eco, text):
    return parse_version(eco, text)


class Helpers:
    def assert_ascending(self, eco, texts):
        vs = [V(eco, t) for t in texts]
        for i in range(len(vs) - 1):
            self.assertLess(vs[i], vs[i + 1], f"{texts[i]} < {texts[i + 1]}")
            self.assertNotEqual(vs[i], vs[i + 1])
        shuffled = vs[:]
        random.Random(1).shuffle(shuffled)
        self.assertEqual([v.text for v in sorted(shuffled)], texts)

    def assert_same(self, eco, a, b):
        va, vb = V(eco, a), V(eco, b)
        self.assertEqual(va, vb, f"{a} == {b}")
        self.assertEqual(hash(va), hash(vb))
        self.assertFalse(va < vb or vb < va)
        self.assertEqual(va.text, a)
        self.assertEqual(vb.text, b)

    def assert_invalid(self, eco, texts):
        for t in texts:
            with self.assertRaises(ValueError, msg=f"{eco} {t!r}"):
                parse_version(eco, t)

    def assert_valid(self, eco, texts):
        for t in texts:
            self.assertEqual(format_version(V(eco, t)), t)


class PlainTests(unittest.TestCase, Helpers):
    def test_valid_and_order(self):
        self.assert_valid("plain", ["0.0.0", "1.2.3", "999999999.0.10"])
        self.assert_ascending("plain", ["0.0.0", "0.0.1", "1.9.0", "1.10.0", "2.0.0"])

    def test_invalid(self):
        self.assert_invalid("plain", ["", "1.2", "1.2.3.4", "01.2.3", "1.02.3", "1.2.03",
                                      "1.2.3 ", "1.2.3\n", "v1.2.3", "1000000000.0.0",
                                      "1.2.3-rc1", "１.2.3", "1..3"])

    def test_one_argument_means_plain(self):
        self.assertEqual(parse_version("1.2.3"), V("plain", "1.2.3"))


class WrenTests(unittest.TestCase, Helpers):
    def test_valid(self):
        self.assert_valid("wren", ["1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7",
                                   "0.0.0-0", "1.0.0-a-b.--", "1.0.0+001", "1.0.0-0a"])

    def test_invalid(self):
        self.assert_invalid("wren", ["1.4", "1.4.0-", "1.4.0+", "1.4.0-rc..1", "1.4.0-01",
                                     "1.4.0-rc.01", "1.4.0-1000000000", "01.4.0",
                                     "1.4.0-rc_1", "1.4.0+a+b", "1.4.0-rc.1+", "1.4.0 "])

    def test_order(self):
        # Rule 3: a numeric identifier is newer than an alphanumeric one (spec text).
        self.assert_ascending("wren", [
            "1.0.0-alpha", "1.0.0-alpha.beta", "1.0.0-alpha.1", "1.0.0-beta",
            "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0", "1.0.1-0", "1.0.1",
            "1.10.0",
        ])
        self.assert_ascending("wren", ["1.0.0-A", "1.0.0-Z", "1.0.0-a", "1.0.0-a.a",
                                       "1.0.0-a.a.a", "1.0.0-a0", "1.0.0-b", "1.0.0-0",
                                       "1.0.0-9", "1.0.0-10"])

    def test_build_metadata_is_ignored(self):
        self.assert_same("wren", "1.4.0", "1.4.0+exp.7")
        self.assert_same("wren", "1.4.0-rc.2+a", "1.4.0-rc.2+b.c")


class HeronTests(unittest.TestCase, Helpers):
    def test_valid(self):
        self.assert_valid("heron", ["2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0",
                                    "1", "1.2.3.4.5", "0a0", "1.0b2"])

    def test_invalid(self):
        self.assert_invalid("heron", ["", "1.2.3.4.5.6", "01.2", "1.02", "1!", "!1", "1!2!3",
                                      "2.0rc", "2.0.rc1", "2.0post3", "2.0.post", "2.0-1",
                                      "2.0a1.post1", "2.0c1", "2.0RC1", "v2.0", "2.0 ",
                                      "1.0.dev01", "2.0.post3.dev1"])

    def test_order(self):
        self.assert_ascending("heron", [
            "1.0.dev0", "1.0.dev3", "1.0a1", "1.0a2", "1.0b1", "1.0rc1", "1.0rc10", "1.0",
            "1.0.post1", "1.0.1", "1.1.dev0", "1.1", "2.0", "1!0.1",
        ])

    def test_trailing_zeros(self):
        self.assert_same("heron", "2", "2.0.0.0.0")
        self.assert_same("heron", "2.0rc1", "2.0.0rc1")
        self.assert_same("heron", "0!1.0", "1.0")


class CraneTests(unittest.TestCase, Helpers):
    def test_valid(self):
        self.assert_valid("crane", ["1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "1",
                                    "0001.2", "1.2-abc", "1~", "1.2-3~bpo1"])

    def test_invalid(self):
        self.assert_invalid("crane", ["", "a1.2", "~1", ".1", "1.2-", "1.2-3-4", "01:1.2",
                                      "1:", ":1.2", "1.2_3", "1.2 ", "1.2-a b",
                                      "1.1234567890", "1-1234567890", "x" * 65])

    def test_order(self):
        self.assert_ascending("crane", [
            "1.0~rc1", "1.0", "1.0-1", "1.0a", "1.0b", "1.0.1",
            "1.0+dfsg", "1.1", "1.10", "1:0.1",
        ])
        # '~' < end < letters (as strings) < '.' < '+'
        self.assert_ascending("crane", ["1~~", "1~~a", "1~", "1", "1A", "1Z", "1a", "1z",
                                        "1.", "1+"])
        self.assert_ascending("crane", ["1.2-0~", "1.2", "1.2-1", "1.2-1.1", "1.2-2", "1.2-10"])

    def test_same_versions(self):
        self.assert_same("crane", "1.2", "1.2-0")
        self.assert_same("crane", "1.02", "1.2")
        self.assert_same("crane", "0:1.2", "1.2")
        self.assert_same("crane", "1.0", "1.00")

    def test_longest_text(self):
        text = "1" + "a1" * 31 + "a"  # 64 characters, as many runs as fit
        self.assertEqual(len(text), 64)
        self.assertLess(V("crane", text[:-1]), V("crane", text))


class CommonTests(unittest.TestCase, Helpers):
    def test_length_limit(self):
        long_wren = "1.0.0-" + "a" * 58
        self.assertEqual(len(long_wren), 64)
        V("wren", long_wren)
        self.assert_invalid("wren", [long_wren + "a"])
        self.assert_invalid("crane", ["1" + "." * 64])

    def test_unknown_ecosystem(self):
        with self.assertRaises(ValueError):
            parse_version("pypi", "1.0")
        with self.assertRaises(ValueError):
            parse_version("plain", None)

    def test_ecosystems(self):
        self.assertEqual(ECOSYSTEMS, ("plain", "wren", "heron", "crane"))
        for e in ECOSYSTEMS:
            self.assertTrue(is_ecosystem(e))
        for bad in ["", "Plain", None, 1]:
            self.assertFalse(is_ecosystem(bad))

    def test_immutable_and_picklable(self):
        v = V("heron", "2.0rc1")
        with self.assertRaises(AttributeError):
            v.text = "x"
        w = pickle.loads(pickle.dumps(v))
        self.assertEqual(w, v)
        self.assertEqual(w.text, "2.0rc1")

    def test_dict_lookup_by_same_version(self):
        d = {V("heron", "2.0"): "x"}
        self.assertEqual(d[V("heron", "2.0.0")], "x")
        self.assertIn((("heron", "libz"), V("heron", "2")),
                      {(("heron", "libz"), V("heron", "2.0"))})

    def test_ecosystems_do_not_mix(self):
        self.assertNotEqual(V("plain", "1.0.0"), V("wren", "1.0.0"))


class RangeTests(unittest.TestCase):
    def test_bounds(self):
        r = (V("heron", "1.0"), V("heron", "1.2"))
        self.assertFalse(in_ranges(V("heron", "1.0rc1"), (r,)))
        self.assertTrue(in_ranges(V("heron", "1.0.0"), (r,)))      # introduced is inclusive
        self.assertTrue(in_ranges(V("heron", "1.2rc1"), (r,)))
        self.assertFalse(in_ranges(V("heron", "1.2.0"), (r,)))     # fixed is exclusive

    def test_open_ends(self):
        self.assertTrue(in_ranges(V("crane", "0~"), ((None, V("crane", "1")),)))
        self.assertTrue(in_ranges(V("wren", "9.9.9"), ((V("wren", "1.0.0"), None),)))
        self.assertTrue(in_ranges(V("plain", "5.5.5"), ((None, None),)))
        self.assertFalse(in_ranges(V("plain", "5.5.5"), ()))


class NameTests(unittest.TestCase):
    def test_package(self):
        self.assertTrue(is_package_name("libz"))
        self.assertTrue(is_package_name("a" * 64))
        for bad in ["", "-a", "A", "a_b", "a" * 65, "a\n", None]:
            self.assertFalse(is_package_name(bad), repr(bad))

    def test_id(self):
        self.assertTrue(is_id("A:b.c-d_e"))
        for bad in ["", "a/b", "x" * 65, "a b", "a\n", 3]:
            self.assertFalse(is_id(bad), repr(bad))


class RuleTests(unittest.TestCase):
    def test_windows_and_freezes(self):
        self.assertTrue(in_windows(10, (3, 5)))
        self.assertFalse(in_windows(11, (3, 5)))
        self.assertTrue(is_frozen(12, ((12, 15),)))
        self.assertTrue(is_frozen(15, ((12, 15),)))
        self.assertFalse(is_frozen(16, ((12, 15),)))
        self.assertTrue(is_frozen(3, ((10, 12), (3, 3))))
        self.assertFalse(is_frozen(3, ()))

    def test_fix_by(self):
        self.assertEqual(fix_by_for(90, 4), 11)
        self.assertEqual(fix_by_for(89, 4), 34)
        self.assertEqual(fix_by_for(69, 4), 94)
        self.assertEqual(fix_by_for(39, 4), 184)

    def test_weight(self):
        r = ((V("plain", "1.0.0"), V("plain", "1.2.0")),)
        adv = Advisory("A1", ("plain", "libz"), r, 75, 120, 3, 9)
        exp = Exposure("d1", "A1", ("plain", "libz"), 4, 34)
        self.assertEqual(weight(exp, adv, 3, 8), 225)
        self.assertEqual(weight(exp, adv, 3, 9), 2250)
        self.assertEqual(weight(exp, adv, 3, 35), 2250 * 5)


if __name__ == "__main__":
    unittest.main()
