from billing import prorate


def test_half_cent_rounds_up():
    assert prorate(1, 1, 2) == 1


def test_odd_month_length():
    assert prorate(1999, 7, 31) == 451
