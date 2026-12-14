"""Time-scale maths: weeks, fortnights, (pay-cycle) months, quarters and (financial) years."""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Dict, List, Optional

GRANULARITIES = ("week", "fortnight", "month", "quarter", "year")
GRAN_LABELS = {"week": "Weekly", "fortnight": "Fortnightly", "month": "Monthly",
               "quarter": "Quarterly", "year": "Yearly"}
GRAN_NOUN = {"week": "week", "fortnight": "fortnight", "month": "month", "quarter": "quarter", "year": "year"}
PER_YEAR = {"week": 365.25 / 7, "fortnight": 365.25 / 14, "month": 12.0, "quarter": 4.0, "year": 1.0}

SPANS = [("1", "This period"), ("3", "Last 3"), ("6", "Last 6"), ("12", "Last 12"),
         ("24", "Last 24"), ("all", "All time"), ("custom", "Custom range")]

ONE_DAY = timedelta(days=1)


@dataclass(frozen=True)
class PeriodConfig:
    week_start: int = 0            # 0 = Monday
    month_start_day: int = 1       # 1-28
    year_start_month: int = 1      # 1-12 (7 = Australian financial year)
    fortnight_anchor: date = date(2024, 1, 1)

    @classmethod
    def from_settings(cls, s: Dict[str, str]) -> "PeriodConfig":
        def num(key: str, default: int, lo: int, hi: int) -> int:
            try:
                return min(hi, max(lo, int(s.get(key, default))))
            except (TypeError, ValueError):
                return default

        try:
            anchor = date.fromisoformat(s.get("fortnight_anchor", "2024-01-01"))
        except ValueError:
            anchor = date(2024, 1, 1)
        return cls(
            week_start=num("week_start", 0, 0, 6),
            month_start_day=num("month_start_day", 1, 1, 28),
            year_start_month=num("year_start_month", 1, 1, 12),
            fortnight_anchor=anchor,
        )


def add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _month_start(d: date, cfg: PeriodConfig) -> date:
    start = date(d.year, d.month, cfg.month_start_day)
    return start if d >= start else add_months(start, -1)


def period_start(d: date, gran: str, cfg: PeriodConfig) -> date:
    if gran == "week":
        return d - timedelta(days=(d.weekday() - cfg.week_start) % 7)
    if gran == "fortnight":
        anchor = cfg.fortnight_anchor
        return anchor + timedelta(days=14 * ((d - anchor).days // 14))
    ms = _month_start(d, cfg)
    if gran == "month":
        return ms
    if gran == "quarter":
        return add_months(ms, -((ms.month - cfg.year_start_month) % 3))
    if gran == "year":
        return add_months(ms, -((ms.month - cfg.year_start_month) % 12))
    raise ValueError(f"unknown granularity {gran!r}")


def next_start(start: date, gran: str) -> date:
    if gran == "week":
        return start + timedelta(days=7)
    if gran == "fortnight":
        return start + timedelta(days=14)
    return add_months(start, {"month": 1, "quarter": 3, "year": 12}[gran])


def prev_start(start: date, gran: str, cfg: PeriodConfig) -> date:
    return period_start(start - ONE_DAY, gran, cfg)


def fmt_day(d: date, year: bool = True) -> str:
    return f"{d.day} {d:%b}" + (f" {d.year}" if year else "")


def fmt_span(a: date, b: date) -> str:
    """Inclusive span, e.g. '8 – 14 Dec 2026', '28 Nov – 4 Dec 2026', '28 Dec 2026 – 3 Jan 2027'."""
    if a == b:
        return fmt_day(a)
    if a.year != b.year:
        return f"{fmt_day(a)} – {fmt_day(b)}"
    if a.month != b.month:
        return f"{fmt_day(a, False)} – {fmt_day(b)}"
    return f"{a.day} – {fmt_day(b)}"


def _fy_label(start: date, cfg: PeriodConfig) -> str:
    """Financial years are named by the calendar year they end in (FY27 = Jul 2026 – Jun 2027)."""
    first_year = start.year if start.month >= cfg.year_start_month else start.year - 1
    return f"FY{(first_year + 1) % 100:02d}"


def labels(start: date, gran: str, cfg: PeriodConfig) -> tuple:
    """(short label for axes, long label for headings) of the natural period beginning at start."""
    end = next_start(start, gran)
    span = fmt_span(start, end - ONE_DAY)
    calendar_months = cfg.month_start_day == 1
    if gran in ("week", "fortnight"):
        return fmt_day(start, False), span
    if gran == "month":
        if calendar_months:
            return f"{start:%b} ’{start:%y}", f"{start:%B %Y}"
        return fmt_day(start, False), span
    if gran == "quarter":
        q = ((start.month - cfg.year_start_month) % 12) // 3 + 1
        if cfg.year_start_month == 1:
            name = f"Q{q} {start.year}"
        else:
            name = f"Q{q} {_fy_label(start, cfg)}"
        return name, f"{name} ({span})"
    if gran == "year":
        name = str(start.year) if cfg.year_start_month == 1 else _fy_label(start, cfg)
        return name, f"{name} ({span})"
    raise ValueError(gran)


@dataclass(frozen=True)
class Period:
    start: date            # inclusive (possibly clipped to the selected range)
    end: date              # exclusive
    gran: str
    natural_start: date
    natural_end: date
    label: str
    long_label: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days

    @property
    def natural_days(self) -> int:
        return (self.natural_end - self.natural_start).days

    @property
    def fraction(self) -> float:
        """Share of the natural period that falls inside the selected range."""
        return self.days / self.natural_days if self.natural_days else 1.0

    @property
    def last_day(self) -> date:
        return self.end - ONE_DAY

    def contains(self, d: date) -> bool:
        return self.start <= d < self.end

    def elapsed_fraction(self, today: date) -> float:
        """How far through this period 'today' is: 0 before it starts, 1 once it's over."""
        if today < self.start:
            return 0.0
        if today >= self.end:
            return 1.0
        return ((today - self.start).days + 1) / self.days


def make_period(start: date, gran: str, cfg: PeriodConfig,
                clip_start: Optional[date] = None, clip_end: Optional[date] = None) -> Period:
    natural_end = next_start(start, gran)
    short, long = labels(start, gran, cfg)
    s = max(start, clip_start) if clip_start else start
    e = min(natural_end, clip_end) if clip_end else natural_end
    if (s, e) != (start, natural_end):
        long = fmt_span(s, e - ONE_DAY)
    return Period(s, e, gran, start, natural_end, short, long)


def period_containing(d: date, gran: str, cfg: PeriodConfig) -> Period:
    return make_period(period_start(d, gran, cfg), gran, cfg)


def periods_covering(start: date, end: date, gran: str, cfg: PeriodConfig, clip: bool = True) -> List[Period]:
    """Periods overlapping [start, end), optionally clipped to it."""
    out = []
    s = period_start(start, gran, cfg)
    while s < end:
        out.append(make_period(s, gran, cfg, start if clip else None, end if clip else None))
        s = next_start(s, gran)
    return out


def shift(anchor: date, gran: str, cfg: PeriodConfig, k: int) -> date:
    s = period_start(anchor, gran, cfg)
    for _ in range(abs(k)):
        s = next_start(s, gran) if k > 0 else prev_start(s, gran, cfg)
    return s


@dataclass
class DateRange:
    start: date
    end: date  # exclusive
    gran: str
    span: str
    anchor: date
    periods: List[Period] = field(default_factory=list)

    @property
    def label(self) -> str:
        return fmt_span(self.start, self.end - ONE_DAY)

    @property
    def days(self) -> int:
        return (self.end - self.start).days

    def previous(self, cfg: PeriodConfig) -> tuple:
        """The equally long range immediately before this one (for comparisons)."""
        if self.span not in ("custom", "all") and self.periods:
            n = len(self.periods)
            first = self.periods[0].natural_start
            prev_first = shift(first, self.gran, cfg, -n)
            return prev_first, first
        return self.start - timedelta(days=self.days), self.start


def build_range(gran: str, span: str, anchor: date, cfg: PeriodConfig,
                custom_from: Optional[date] = None, custom_to: Optional[date] = None,
                data_min: Optional[date] = None, data_max: Optional[date] = None) -> DateRange:
    if gran not in GRANULARITIES:
        gran = "month"
    if span == "custom" and custom_from and custom_to:
        if custom_to < custom_from:
            custom_from, custom_to = custom_to, custom_from
        start, end = custom_from, custom_to + ONE_DAY
        return DateRange(start, end, gran, span, anchor, periods_covering(start, end, gran, cfg))
    if span == "all":
        lo = data_min or anchor
        hi = max(data_max or anchor, lo)
        start = period_start(lo, gran, cfg)
        end = next_start(period_start(hi, gran, cfg), gran)
        return DateRange(start, end, gran, span, anchor, periods_covering(start, end, gran, cfg, clip=False))
    try:
        n = max(1, min(120, int(span)))
    except ValueError:
        n, span = 6, "6"
    last = period_start(anchor, gran, cfg)
    first = shift(last, gran, cfg, -(n - 1))
    end = next_start(last, gran)
    return DateRange(first, end, gran, span, anchor, periods_covering(first, end, gran, cfg, clip=False))
