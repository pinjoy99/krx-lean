"""usa_lean/fundamentals.py: point-in-time SEC fundamentals (trailing twelve months, first
reported values, concept changes, balance sheet items, age, fallback between companies)."""

import bisect
import datetime as dt
import gzip
import tempfile
import unittest
from pathlib import Path

from usa_lean import fundamentals as fu


def fact(val, end, filed, start=None, form="10-Q"):
    f = {"val": val, "end": end, "filed": filed, "form": form, "accn": f"a-{filed}"}
    if start:
        f["start"] = start
    return f


def companyfacts(**concepts):
    return {"facts": {"us-gaap": {name: {"units": units} for name, units in concepts.items()}}}


# a calendar-year company: 9 months of 2015 (700), the year 2015 (1000), 9 months of 2016 (800,
# with 2015's 9 months again as a restated comparative: 710), the quarter alone (300), 2016 (1200)
REVENUES = [
    fact(700, "2015-09-30", "2015-11-05", "2015-01-01"),
    fact(1000, "2015-12-31", "2016-02-20", "2015-01-01", "10-K"),
    fact(800, "2016-09-30", "2016-11-05", "2016-01-01"),
    fact(710, "2015-09-30", "2016-11-05", "2015-01-01"),           # restated later: not what was known
    fact(300, "2016-09-30", "2016-11-05", "2016-07-01"),           # the quarter alone: not used
    fact(1200, "2016-12-31", "2017-02-15", "2016-01-01", "10-K"),
    fact(99, "2013-12-31", "2014-02-15", "2013-01-01", "10-K"),    # before FIRST_END
]


class FundamentalsTest(unittest.TestCase):
    def points(self, facts, field):
        return fu.field_points(fu.first_reported(facts), field)

    def test_trailing_twelve_months_from_first_reported_values(self):
        pts = self.points(companyfacts(Revenues={"USD": REVENUES}), "revenue")
        self.assertEqual([(a, e, v) for a, e, v, _ in pts], [
            ("20160221", "20151231", 1000),
            ("20161106", "20160930", 800 + 1000 - 700),      # not 710: the restatement came later
            ("20170216", "20161231", 1200)])
        # (2015-09-30 has no TTM: no 2014 year to combine with)

    def test_a_change_of_concept(self):
        # SalesRevenueNet until 2017; from 2018 RevenueFromContract..., which also reports 2017 again later
        old = [fact(700, "2017-09-30", "2017-11-05", "2017-01-01"),
               fact(1000, "2017-12-31", "2018-02-20", "2017-01-01", "10-K")]
        new = [fact(800, "2018-09-30", "2018-11-05", "2018-01-01"),
               fact(705, "2017-09-30", "2018-11-05", "2017-01-01"),
               fact(1005, "2017-12-31", "2019-02-20", "2017-01-01", "10-K")]
        pts = self.points(companyfacts(SalesRevenueNet={"USD": old},
                                       RevenueFromContractWithCustomerExcludingAssessedTax={"USD": new}), "revenue")
        self.assertEqual([(a, e, v) for a, e, v, _ in pts], [("20180221", "20171231", 1000),
                                                            ("20181106", "20180930", 800 + 1000 - 700)])
        self.assertEqual(pts[-1][3], "RevenueFromContractWithCustomerExcludingAssessedTax")

    def test_balance_sheet_items_and_units(self):
        facts = companyfacts(StockholdersEquity={"USD": [fact(5000, "2016-09-30", "2016-11-05"),
                                                         fact(4000, "2015-12-31", "2016-02-20", form="10-K")]},
                             Assets={"EUR": [fact(9, "2016-09-30", "2016-11-05")]})    # not US dollars
        self.assertEqual([(a, e, v) for a, e, v, _ in self.points(facts, "equity")],
                         [("20160221", "20151231", 4000), ("20161106", "20160930", 5000)])
        self.assertEqual(self.points(facts, "assets"), [])

    def test_late_filing_of_an_older_period_is_not_a_step_back(self):
        facts = companyfacts(Assets={"USD": [fact(10, "2016-09-30", "2016-11-05"),
                                             fact(9, "2016-06-30", "2016-12-01")]})    # older period, filed later
        self.assertEqual([v for _, _, v, _ in self.points(facts, "assets")], [10])

    def test_series_age_and_fallback(self):
        s = fu.Series([(20160221, 1000), (20161106, 1100)])
        self.assertIsNone(s.on(20160220))
        self.assertEqual(s.on(20160221), 1000)
        self.assertEqual(s.on(20171211), 1100)            # 400 days after 2016-11-06
        self.assertIsNone(s.on(20171212))
        first = {"revenue": fu.Series([(20180101, 5)])}
        second = {"revenue": fu.Series([(20160101, 7)]), "assets": fu.Series([(20160101, 70)])}
        self.assertEqual(fu.values_on([first, second], 20170101), (7, None, None, None, 70))
        self.assertEqual(fu.values_on([first, second], 20180101), (5, None, None, None, None))   # 7: too old

    def test_text_steps_match_daily_lookups(self):
        a = {"revenue": fu.Series([(20160221, 1000), (20161106, 1100)]), "assets": fu.Series([(20170301, 9)])}
        b = {"revenue": fu.Series([(20150101, 5)]), "equity": fu.Series([(20160101, 3), (20180101, -2)])}
        days, texts = fu.text_steps([a, b])
        d = dt.date(2015, 1, 1)
        while d < dt.date(2020, 1, 1):
            n = int(d.strftime("%Y%m%d"))
            i = bisect.bisect_right(days, n) - 1
            want = "".join("," if v is None else f",{v}" for v in fu.values_on([a, b], n))
            self.assertEqual(texts[i], want, n)
            d += dt.timedelta(days=1)
        self.assertEqual(fu.text_steps([]), ([0], [",,,,,"]))

    def test_company_rows_and_load(self):
        rows = fu.company_rows(companyfacts(Revenues={"USD": REVENUES},
                                            NetIncomeLoss={"USD": [fact(-50, "2016-12-31", "2017-02-15", "2016-01-01", "10-K")]}))
        self.assertIn(("net_income", "20170216", "20161231", -50, "NetIncomeLoss"), rows)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fundamentals.csv.gz"
            with gzip.open(path, "wt") as f:
                f.write("cik,field,avail,end,value,concept\n")
                f.writelines(f"42,{r[0]},{r[1]},{r[2]},{r[3]},{r[4]}\n" for r in rows)
            loaded = fu.load(path)
            self.assertEqual(fu.values_on([loaded["42"]], 20170301), (1200, -50, None, None, None))


if __name__ == "__main__":
    unittest.main()
