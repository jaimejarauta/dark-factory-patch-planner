"""Stage 4 domain: advisories by moment, exposure spans, acceptances, weight and overdue.
Run from stage-4/: python3.12 -m unittest tests.test_domain_s4"""
import unittest

from app.domain import (Acceptance, Advisory, AdvisoryRevision, Exposure, accepted_until,
                        advisory_at, exposure_spans, fix_by_for, is_overdue, parse_version,
                        weight)

W = lambda t: parse_version("wren", t)  # noqa: E731
L = ("wren", "libz")


def rng(lo, hi):
    return ((W(lo) if lo else None, W(hi) if hi else None),)


class RevisionTests(unittest.TestCase):
    def setUp(self):
        # published day 3 (below 1.2.0), amended day 12 (below 1.3.0, severity 85),
        # withdrawn day 14
        self.revs = [AdvisoryRevision((3, 0), rng(None, "1.2.0"), 75),
                     AdvisoryRevision((12, 4), rng("1.0.0", "1.3.0"), 85),
                     AdvisoryRevision((14, 1), None, 85)]

    def test_advisory_at(self):
        self.assertIsNone(advisory_at(self.revs, (2, 9)))          # before publication
        self.assertEqual(advisory_at(self.revs, (3, 0)).severity, 75)
        self.assertEqual(advisory_at(self.revs, (12, 3)).severity, 75)
        self.assertEqual(advisory_at(self.revs, (12, 4)).severity, 85)
        self.assertIsNone(advisory_at(self.revs, (14, 1)))         # withdrawn
        self.assertIsNone(advisory_at(self.revs, (99, 0)))

    def test_spans_follow_amendment_and_withdrawal(self):
        # runs 1.2.5 from day 1: not covered at publication, covered by the amendment,
        # nothing after the withdrawal
        scans = [((1, 0), {L: W("1.2.5")})]
        self.assertEqual(exposure_spans(scans, self.revs, L), [((12, 4), (14, 1))])
        # runs 1.0.0: open from publication until the withdrawal
        scans = [((1, 0), {L: W("1.0.0")})]
        self.assertEqual(exposure_spans(scans, self.revs, L), [((3, 0), (14, 1))])

    def test_late_scan_changes_only_until_the_next_scan(self):
        revs = [AdvisoryRevision((3, 0), rng(None, "1.2.0"), 75)]
        # scans day 5 (1.2.0, safe) and day 9 (1.0.0); a late scan dated day 6 reports
        # 1.0.0: exposed from day 6 to day 9's scan... and on from day 9.
        scans = [((5, 1), {L: W("1.2.0")}), ((6, 7), {L: W("1.0.0")}),
                 ((9, 2), {L: W("1.0.0")})]
        self.assertEqual(exposure_spans(scans, revs, L), [((6, 7), None)])
        scans = [((5, 1), {L: W("1.0.0")}), ((6, 7), {L: W("1.2.0")}),
                 ((9, 2), {L: W("1.0.0")})]
        self.assertEqual(exposure_spans(scans, revs, L), [((5, 1), (6, 7)), ((9, 2), None)])
        scans = [((5, 1), {L: W("1.0.0")}), ((7, 0), {})]   # runs nothing from day 7
        self.assertEqual(exposure_spans(scans, revs, L), [((5, 1), (7, 0))])


class AcceptanceTests(unittest.TestCase):
    def test_accepted_until(self):
        acc = [Acceptance("d1", "A1", 12, 40), Acceptance("d1", "A1", 20, 30),
               Acceptance("d1", "A1", 35, 60)]
        self.assertIsNone(accepted_until(acc, 11))
        self.assertEqual(accepted_until(acc, 12), 40)
        self.assertEqual(accepted_until(acc, 25), 40)
        self.assertEqual(accepted_until(acc, 38), 60)
        self.assertEqual(accepted_until(acc, 60), 60)
        self.assertIsNone(accepted_until(acc, 61))

    def test_weight_and_overdue(self):
        a = Advisory("A1", L, rng(None, "1.2.0"), 75, 120, 3, 9)
        fix = fix_by_for(85, 4)   # severity on the day read: 85 -> +30
        self.assertEqual(fix, 34)
        e = Exposure("d1", "A1", L, 4, fix, accepted_until=40)
        self.assertEqual(weight(e, a, 3, 35), 0)        # accepted: weight 0
        self.assertFalse(is_overdue(e, 35))             # and not overdue
        self.assertTrue(is_overdue(e, 41))
        self.assertEqual(weight(e, a, 3, 41), 3 * 75 * 10 * 5)
        plain = Exposure("d1", "A1", L, 4, fix)
        self.assertEqual(weight(plain, a, 3, 20), 3 * 75 * 10)
        self.assertTrue(is_overdue(plain, 35))
        self.assertEqual(Advisory("A1", L, (), 1, 1, 0, None).withdrawn_day, None)


if __name__ == "__main__":
    unittest.main()
