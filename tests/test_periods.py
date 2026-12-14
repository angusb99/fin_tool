from datetime import date

import pytest

from fin_tool.periods import (PeriodConfig, build_range, labels, make_period, next_start, period_containing,
                              period_start, periods_covering, shift)

CAL = PeriodConfig(week_start=0, month_start_day=1, year_start_month=1)
AU = PeriodConfig(week_start=0, month_start_day=1, year_start_month=7)
PAYDAY = PeriodConfig(week_start=0, month_start_day=15, year_start_month=7)


def test_week_start():
    assert period_start(date(2026, 12, 14), "week", CAL) == date(2026, 12, 14)  # a Monday
    assert period_start(date(2026, 12, 20), "week", CAL) == date(2026, 12, 14)
    sunday_weeks = PeriodConfig(week_start=6)
    assert period_start(date(2026, 12, 16), "week", sunday_weeks) == date(2026, 12, 13)


def test_fortnight_follows_anchor():
    cfg = PeriodConfig(fortnight_anchor=date(2026, 1, 8))
    assert period_start(date(2026, 1, 21), "fortnight", cfg) == date(2026, 1, 8)
    assert period_start(date(2026, 1, 22), "fortnight", cfg) == date(2026, 1, 22)
    assert period_start(date(2025, 12, 30), "fortnight", cfg) == date(2025, 12, 25)  # before the anchor


def test_pay_cycle_months():
    assert period_start(date(2026, 12, 14), "month", PAYDAY) == date(2026, 11, 15)
    assert period_start(date(2026, 12, 15), "month", PAYDAY) == date(2026, 12, 15)
    assert period_start(date(2026, 1, 3), "month", PAYDAY) == date(2025, 12, 15)
    p = period_containing(date(2026, 12, 14), "month", PAYDAY)
    assert (p.start, p.end) == (date(2026, 11, 15), date(2026, 12, 15))
    assert p.label == "15 Nov"


def test_financial_year_quarters_and_labels():
    assert period_start(date(2026, 12, 14), "quarter", AU) == date(2026, 10, 1)
    assert period_start(date(2026, 12, 14), "year", AU) == date(2026, 7, 1)
    assert period_start(date(2026, 3, 1), "year", AU) == date(2025, 7, 1)
    assert labels(date(2026, 10, 1), "quarter", AU)[0] == "Q2 FY27"
    assert labels(date(2026, 7, 1), "year", AU)[0] == "FY27"
    assert labels(date(2026, 10, 1), "quarter", CAL)[0] == "Q4 2026"
    assert labels(date(2026, 1, 1), "year", CAL)[0] == "2026"
    assert labels(date(2026, 12, 1), "month", CAL) == ("Dec ’26", "December 2026")


def test_next_start_and_shift():
    assert next_start(date(2026, 1, 31), "month") == date(2026, 2, 28)
    assert shift(date(2026, 12, 14), "month", CAL, -2) == date(2026, 10, 1)
    assert shift(date(2026, 12, 14), "week", CAL, 1) == date(2026, 12, 21)


def test_build_range_last_n():
    r = build_range("month", "6", date(2026, 12, 14), CAL)
    assert (r.start, r.end) == (date(2026, 7, 1), date(2027, 1, 1))
    assert [p.label for p in r.periods][0] == "Jul ’26" and len(r.periods) == 6
    prev = r.previous(CAL)
    assert prev == (date(2026, 1, 1), date(2026, 7, 1))


def test_build_range_custom_is_clipped():
    r = build_range("month", "custom", date(2026, 12, 14), CAL, date(2026, 11, 10), date(2026, 12, 5))
    assert (r.start, r.end) == (date(2026, 11, 10), date(2026, 12, 6))
    assert [(p.start, p.end) for p in r.periods] == [(date(2026, 11, 10), date(2026, 12, 1)),
                                                      (date(2026, 12, 1), date(2026, 12, 6))]
    assert r.periods[0].fraction == pytest.approx(21 / 30)
    assert r.previous(CAL) == (date(2026, 10, 15), date(2026, 11, 10))  # the 26 days before


def test_build_range_all_and_bad_input():
    r = build_range("quarter", "all", date(2026, 12, 14), CAL, data_min=date(2025, 2, 3), data_max=date(2026, 5, 1))
    assert (r.start, r.end) == (date(2025, 1, 1), date(2026, 7, 1))
    bad = build_range("nonsense", "zzz", date(2026, 12, 14), CAL)
    assert bad.gran == "month" and len(bad.periods) == 6


def test_elapsed_fraction():
    p = make_period(date(2026, 12, 1), "month", CAL)
    assert p.elapsed_fraction(date(2026, 11, 30)) == 0
    assert p.elapsed_fraction(date(2026, 12, 31)) == 1
    assert p.elapsed_fraction(date(2027, 1, 5)) == 1
    assert p.elapsed_fraction(date(2026, 12, 14)) == pytest.approx(14 / 31)


def test_periods_covering_spans_whole_range():
    ps = periods_covering(date(2026, 1, 1), date(2027, 1, 1), "week", CAL)
    assert ps[0].start == date(2026, 1, 1) and ps[-1].end == date(2027, 1, 1)
    assert sum(p.days for p in ps) == 365
