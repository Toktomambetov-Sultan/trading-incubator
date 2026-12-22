import pytest
from hypothesis import given
from hypothesis import strategies as st

from incubator.core.timeframes import Timeframe, floor_to_tf
from incubator.data.gaps import Gap, find_gaps


def test_bybit_intervals() -> None:
    assert Timeframe.M1.bybit_interval == "1"
    assert Timeframe.M15.bybit_interval == "15"
    assert Timeframe.H1.bybit_interval == "60"
    assert Timeframe.H4.bybit_interval == "240"
    assert Timeframe.D1.bybit_interval == "D"
    assert Timeframe.H1.ms == 3_600_000


def test_parse() -> None:
    assert Timeframe.parse(" 1H ") is Timeframe.H1
    with pytest.raises(ValueError, match="unknown timeframe"):
        Timeframe.parse("1w")


def test_floor() -> None:
    assert floor_to_tf(3_600_000 * 5 + 17, Timeframe.H1) == 3_600_000 * 5


def test_no_gaps() -> None:
    ms = Timeframe.H1.ms
    assert find_gaps([0, ms, 2 * ms], Timeframe.H1) == []
    assert find_gaps([], Timeframe.H1) == []


def test_gap_found() -> None:
    ms = Timeframe.H1.ms
    assert find_gaps([0, ms, 4 * ms, 5 * ms], Timeframe.H1) == [Gap(2 * ms, 3 * ms, 2)]


def test_rejects_unsorted_and_misaligned() -> None:
    ms = Timeframe.H1.ms
    with pytest.raises(ValueError, match="increasing"):
        find_gaps([ms, 0], Timeframe.H1)
    with pytest.raises(ValueError, match="misaligned"):
        find_gaps([0, ms + 5], Timeframe.H1)


@given(st.sets(st.integers(0, 500), min_size=2))
def test_gaps_account_for_every_missing_candle(idx: set[int]) -> None:
    ms = Timeframe.M15.ms
    ts = sorted(i * ms for i in idx)
    gaps = find_gaps(ts, Timeframe.M15)
    expected_missing = (ts[-1] - ts[0]) // ms + 1 - len(ts)
    assert sum(g.missing for g in gaps) == expected_missing
