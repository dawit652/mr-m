"""Settlement rules, checked on real results from the Melbet results API.

Run:  python3 -m unittest test_settlement -v
"""
import unittest

from melbet import (Odd, Result, Melbet, settle, payout, WON, LOST, VOID, HALF_WON, HALF_LOST,
                    UNSUPPORTED, NO_DATA, CHECK)


def result(score, status=None, sub=()):
    return Result.from_api(dict(id=1, champName="Test", champId=1, opp1="Home", opp2="Away",
                                dateStart=1797883200, score=score, status=status, dopInfo="",
                                subGame=[dict(title=t, score=s) for t, s in sub]))


# Group (G) of each outcome type (T): the pair must match for settlement.
G = {1: 1, 2: 1, 3: 1, 4: 8, 5: 8, 6: 8, 7: 2, 8: 2, 9: 17, 10: 17, 11: 15, 12: 15,
     13: 62, 14: 62, 180: 19, 181: 19, 182: 14, 183: 14, 731: 136,
     3827: 99, 3828: 99, 3829: 2854, 3830: 2854}


def bet(t, line=None, price=2.0):
    return Odd(G[t], t, line, price)


class ChelseaAstonVilla(unittest.TestCase):
    """England. Premier League, 2026-12-21: '0:2 (0:2,0:0)', corners '8:0 (5:0,3:0)'."""
    r = result("0:2 (0:2,0:0)", sub=[("Corners", "8:0 (5:0,3:0)"), ("Yellow Cards", "2:4 (1:3,1:1)")])

    def check(self, cases, scope="match"):
        for (t, line), want in cases.items():
            with self.subTest(t=t, line=line, scope=scope):
                self.assertEqual(settle(bet(t, line), self.r, scope), want)

    def test_scores(self):
        self.assertEqual(self.r.full_time, (0, 2))
        self.assertEqual(self.r.half_time, (0, 2))
        self.assertEqual(self.r.score_for("2nd half"), (0, 0))
        self.assertEqual(self.r.score_for("corners"), (8, 0))
        self.assertEqual(self.r.score_for("corners 1st half"), (5, 0))

    def test_1x2_and_double_chance(self):
        self.check({(1, None): LOST, (2, None): LOST, (3, None): WON,
                    (4, None): LOST, (5, None): WON, (6, None): WON})

    def test_handicaps(self):
        self.check({(8, -1.5): WON,         # away -1.5, won by 2
                    (8, -2): VOID,          # away -2, won by exactly 2: push
                    (7, 1.75): HALF_LOST,   # home +1.5 lost, +2 push
                    (7, 2.5): WON, (7, None): LOST, (8, None): WON,
                    (3830, -1.75): HALF_WON,   # Asian: away -1.5 won, -2 push
                    (3830, -2.25): HALF_LOST,  # Asian: away -2 push, -2.5 lost
                    (3829, 2.25): HALF_WON,    # Asian: home +2 push, +2.5 won
                    (3829, 2.75): WON})

    def test_totals(self):
        self.check({(9, 1.5): WON, (10, 2.5): WON, (9, 2.5): LOST, (9, 2): VOID,
                    (3827, 2.25): HALF_LOST, (3828, 2.25): HALF_WON, (3827, 1.75): HALF_WON,
                    (11, 0.5): LOST, (12, 0.5): WON, (13, 1.5): WON, (14, 1.5): LOST})

    def test_btts_even_odd_correct_score(self):
        self.check({(180, None): LOST, (181, None): WON, (182, None): WON, (183, None): LOST,
                    (731, 0.002): WON, (731, 2.0): LOST, (731, None): LOST})

    def test_halves(self):
        self.check({(3, None): WON, (9, 1.5): WON}, "1st half")      # 0:2 at half-time
        self.check({(2, None): WON, (9, 0.5): LOST}, "2nd half")     # 0:0 after the break

    def test_corners(self):
        self.check({(1, None): WON, (9, 7.5): WON, (10, 8.5): WON, (7, -7.5): WON}, "corners")
        self.check({(9, 4.5): WON, (2, None): LOST}, "corners 1st half")   # 5:0
        self.check({(10, 3.5): WON, (1, None): WON}, "corners 2nd half")   # 3:0

    def test_scopes_not_supported(self):
        self.assertEqual(settle(bet(1), self.r, "players' stats"), UNSUPPORTED)
        self.assertEqual(settle(bet(1), self.r, "yellow cards"), UNSUPPORTED)


class LyonNancy(unittest.TestCase):
    """Coupe de France: '3:2 (2:1,0:1,0:0,1:0)', penalties 4:1. 2:2 after 90 minutes."""
    r = result("3:2 (2:1,0:1,0:0,1:0)", sub=[("Penalty Shootout", "4:1 (4:1)")])

    def test_settles_on_90_minutes(self):
        self.assertEqual(self.r.full_time, (2, 2))
        self.assertEqual(self.r.half_time, (2, 1))
        self.assertEqual(self.r.penalties, (4, 1))
        self.assertEqual(settle(bet(2), self.r), WON)        # draw, despite the 3:2 headline
        self.assertEqual(settle(bet(1), self.r), LOST)
        self.assertEqual(settle(bet(9, 3.5), self.r), WON)
        self.assertEqual(settle(bet(9, 4.5), self.r), LOST)  # the shootout "goal" doesn't count
        self.assertEqual(settle(bet(1), self.r, "corners"), NO_DATA)   # no corners published


class Formats(unittest.TestCase):
    def test_canceled_voids_everything(self):
        r = result("0:0 (0:0)", status="Match canceled")
        self.assertTrue(r.canceled)
        for t in (1, 2, 3, 9, 180, 731, 3827):
            self.assertEqual(settle(bet(t, 2.5 if t in (9, 3827) else None), r), VOID)
        self.assertEqual(settle(Odd(20, 388, 1, 2.86), r), VOID)          # unknown markets too
        self.assertEqual(settle(bet(1), r, "corners"), VOID)

    def test_other_status_is_left_for_a_person(self):
        r = result("3:0 (3:0,0:0)", status="Technical defeat")
        self.assertFalse(r.canceled)
        self.assertEqual(settle(bet(1), r), CHECK)

    def test_no_space_before_periods(self):
        r = result("5:9(2:5,3:4)")
        self.assertEqual((r.full_time, r.half_time), ((5, 9), (2, 5)))

    def test_single_period(self):
        r = result("0:0 (0:0)")
        self.assertEqual((r.full_time, r.half_time), ((0, 0), None))
        self.assertEqual(settle(bet(2), r), WON)
        self.assertEqual(settle(bet(2), r, "1st half"), NO_DATA)

    def test_quarter_lines_around_zero(self):
        self.assertEqual(settle(bet(7, -0.75), result("1:0 (1:0,0:0)")), HALF_WON)
        self.assertEqual(settle(bet(3829, -0.25), result("1:1 (1:0,0:1)")), HALF_LOST)
        self.assertEqual(settle(bet(3830, 0.25), result("1:1 (1:0,0:1)")), HALF_WON)

    def test_unverified_market_is_not_settled(self):
        self.assertEqual(settle(Odd(20, 388, 1, 2.86), result("1:0 (1:0,0:0)")), UNSUPPORTED)
        self.assertEqual(settle(Odd(17, 1, None, 2.0), result("1:0 (1:0,0:0)")), UNSUPPORTED)  # wrong group
        self.assertEqual(settle(Odd(19, 11273, None, 2.0), result("1:0 (1:0,0:0)")), UNSUPPORTED)

    def test_results_window_starts_on_the_hour(self):
        p = dict(Melbet()._rparams(1797924121, 2, champId=1))
        self.assertEqual((p["dateFrom"], p["dateTo"]), (1797922800, 1797922800 + 2 * 86400))
        self.assertEqual(list(p), sorted(p))      # alphabetical, as the API requires

    def test_payout_and_labels(self):
        self.assertEqual([payout(o, 2.0) for o in (WON, HALF_WON, VOID, HALF_LOST, LOST)],
                         [2.0, 1.5, 1.0, 0.5, 0.0])
        self.assertIsNone(payout(UNSUPPORTED, 2.0))
        self.assertEqual(bet(731, 2.001).pick, "2:1")
        self.assertEqual(bet(8, -1.5).pick, "Away -1.5")
        self.assertEqual(bet(3829, -0.25).pick, "Home -0.25")
        self.assertEqual(bet(3827, 2.75).pick, "Over 2.75")
        self.assertEqual(Odd(1, 1, None, 3.895, "3.895").shown, "3.895")


if __name__ == "__main__":
    unittest.main()
