from datetime import date

import pytest

from vacho.dates import parse_date_range
from vacho.errors import InputError

TODAY = date(2026, 12, 8)


@pytest.mark.parametrize("value,start,end", [
    ("last_7d", date(2026, 12, 1), date(2026, 12, 7)),
    ("last_30d", date(2026, 11, 8), date(2026, 12, 7)),
    ("yesterday", date(2026, 12, 7), date(2026, 12, 7)),
    ("this_month", date(2026, 12, 1), date(2026, 12, 8)),
    ("last_month", date(2026, 11, 1), date(2026, 11, 30)),
    ("2026-11-01..2026-11-15", date(2026, 11, 1), date(2026, 11, 15)),
    ("2026-11-01:2026-11-15", date(2026, 11, 1), date(2026, 11, 15)),
])
def test_presets_and_custom(value, start, end):
    dr = parse_date_range(value, today=TODAY)
    assert (dr.start, dr.end) == (start, end)


def test_last_7d_excludes_today_and_has_7_days():
    dr = parse_date_range("last_7d", today=TODAY)
    assert dr.days == 7 and dr.end < TODAY


@pytest.mark.parametrize("bad", ["last_8w", "2026-11-15..2026-11-01", "2026-12-01..2026-12-31",
                                 "2026-13-01..2026-13-02", ""])
def test_invalid(bad):
    with pytest.raises(InputError):
        parse_date_range(bad, today=TODAY)
