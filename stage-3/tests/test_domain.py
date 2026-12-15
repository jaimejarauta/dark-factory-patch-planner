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


# ---- Stage 3: requirements, rule 3 and via ------------------------------------------------
import random as _random

from app.domain import requirements_ok, via, via_all


def _wv(t):
    return parse_version("wren", t)


class RequirementTests(unittest.TestCase):
    L, A, W = ("wren", "libz"), ("wren", "api"), ("wren", "worker")

    def spec_world(self):
        L, A, W = self.L, self.A, self.W
        below = ((None, _wv("1.1.0")),)
        req = {(A, _wv("1.0.0")): ((L, below),), (W, _wv("1.0.0")): ((L, below),),
               (A, _wv("2.0.0")): ((L, ((_wv("1.1.0"), None),)),),
               (W, _wv("2.0.0")): ((L, ((_wv("1.1.0"), _wv("2.0.0")),)),)}
        run = {L: _wv("1.0.0"), A: _wv("1.0.0"), W: _wv("1.0.0")}
        return req, run

    def test_spec_example(self):
        req, run = self.spec_world()
        L, A, W = self.L, self.A, self.W
        self.assertEqual(via(run, req, L), ["api", "worker"])
        self.assertEqual(via(run, req, A), ["api"])
        after = dict(run)
        after[L] = _wv("1.1.0")
        self.assertFalse(requirements_ok(after, [L], req))      # breaks api and worker
        after[A] = _wv("2.0.0")
        self.assertFalse(requirements_ok(after, [L, A], req))   # worker 1.0.0 still needs < 1.1
        after[W] = _wv("2.0.0")
        self.assertTrue(requirements_ok(after, [L, A, W], req))  # all three together
        after[L] = _wv("2.0.0")
        self.assertFalse(requirements_ok(after, [L, A, W], req))  # breaks the worker
        self.assertTrue(requirements_ok(run, [], req))

    def test_missing_required_package_does_not_hold(self):
        L, A = self.L, self.A
        req = {(A, _wv("2.0.0")): ((L, ((None, None),)),)}
        self.assertFalse(requirements_ok({A: _wv("2.0.0")}, [A], req))
        self.assertTrue(requirements_ok({A: _wv("2.0.0"), L: _wv("0.1.0")}, [A], req))

    def test_unrelated_broken_requirement_is_not_checked(self):
        # Only requirements of and on upgraded packages count.
        L, A, W = self.L, self.A, self.W
        req = {(W, _wv("1.0.0")): ((L, ((None, _wv("0.5.0")),)),)}
        run = {L: _wv("1.0.0"), A: _wv("1.0.0"), W: _wv("1.0.0")}
        after = dict(run)
        after[A] = _wv("1.1.0")
        self.assertTrue(requirements_ok(after, [A], req))
        self.assertFalse(requirements_ok(after, [L], req))

    def test_cycles(self):
        a, b, c, d = (("heron", n) for n in "abcd")
        v = parse_version("heron", "1")
        req = {(a, v): ((b, ((None, None),)),), (b, v): ((c, ((None, None),)),),
               (c, v): ((a, ((None, None),)),)}
        run = {a: v, b: v, c: v}
        self.assertEqual(via(run, req, a), [])  # a cycle that nothing outside requires
        req[(d, v)] = ((b, ((None, None),)),)
        run[d] = v
        for p in (a, b, c, d):
            self.assertEqual(via(run, req, p), ["d"])
        self.assertEqual(via(run, req, ("heron", "zz")), [])

    def test_via_matches_definition(self):
        rng = _random.Random(3)
        for _ in range(400):
            names = rng.sample("abcdefghij", rng.randint(1, 8))
            pkgs = [("crane", n) for n in names]
            v = parse_version("crane", "1")
            run = {p: v for p in pkgs if rng.random() < 0.8}
            req = {}
            for p in pkgs:
                others = [q for q in pkgs + [("crane", "zz")] if q != p]
                k = rng.randint(0, min(3, len(others)))
                req[(p, v)] = tuple((q, ((None, None),)) for q in rng.sample(others, k))
            got = via_all(run, req)

            def reqs(p):
                return [q for q, _ in req.get((p, v), ()) if q in run and q != p]

            tops = [t for t in run if not any(t in reqs(p) for p in run if p != t)]
            for target in run:
                want = []
                for t in sorted(tops):
                    seen, stack = {t}, [t]
                    while stack:
                        x = stack.pop()
                        for y in reqs(x):
                            if y not in seen:
                                seen.add(y)
                                stack.append(y)
                    if target in seen:
                        want.append(t[1])
                self.assertEqual(got[target], want)
                self.assertEqual(via(run, req, target), want)

    def test_requirements_ok_matches_rule(self):
        rng = _random.Random(5)
        vs = [_wv(f"1.{i}.0") for i in range(5)]
        for _ in range(500):
            pkgs = [("wren", n) for n in "pqrs"]
            req = {}
            for p in pkgs:
                for v in vs:
                    if rng.random() < 0.5:
                        targets = rng.sample([q for q in pkgs if q != p], rng.randint(1, 2))
                        req[(p, v)] = tuple(
                            (q, ((rng.choice([None] + vs[:3]), rng.choice([None] + vs[3:])),))
                            for q in targets)
            after = {p: rng.choice(vs) for p in pkgs if rng.random() < 0.9}
            upgraded = [p for p in after if rng.random() < 0.4]
            want = True
            for p, v in after.items():
                for q, rs in req.get((p, v), ()):
                    holds = q in after and in_ranges(after[q], rs)
                    if (p in upgraded or q in upgraded) and not holds:
                        want = False
            self.assertEqual(requirements_ok(after, upgraded, req), want)
