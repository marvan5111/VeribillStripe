from billing import prorate


def test_half_month():
    assert prorate(1000, 15, 30) == 500


def test_two_days():
    assert prorate(1000, 2, 30) == 67


def test_exact_division():
    assert prorate(999, 10, 30) == 333


def test_twenty_days():
    assert prorate(1000, 20, 30) == 667


def test_zero_days():
    assert prorate(500, 0, 30) == 0
