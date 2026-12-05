from engine.calendar import TradingCalendar


def test_from_dates_dedup_and_sort():
    cal = TradingCalendar.from_dates(["2024-01-03", "2024-01-02", "2024-01-03"])
    assert cal.dates == ("2024-01-02", "2024-01-03")


def test_next_prev_and_between(calendar):
    assert calendar.next("2024-01-02") == "2024-01-03"
    assert calendar.prev("2024-01-03") == "2024-01-02"
    assert calendar.next("2024-01-11") is None
    assert calendar.prev("2024-01-02") is None
    assert calendar.between("2024-01-03", "2024-01-05") == [
        "2024-01-03", "2024-01-04", "2024-01-05"]


def test_sessions_inclusive(calendar):
    assert calendar.sessions("2024-01-02", "2024-01-02") == 1
    assert calendar.sessions("2024-01-02", "2024-01-05") == 4


def test_non_trading_day_raises(calendar):
    assert not calendar.is_trading_day("2024-01-06")
    try:
        calendar.next("2024-01-06")
    except KeyError:
        pass
    else:
        raise AssertionError("非交易日应抛 KeyError")
