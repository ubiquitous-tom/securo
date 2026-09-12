"""The pure half of subscription detection: no session, no models.

Normalization is where this feature will actually fail, so the cases are
real bank-descriptor shapes rather than tidy invented ones.
"""
from datetime import date
from decimal import Decimal

from app.services import subscription_periodicity as sp
from app.services.text_similarity import merchant_key


def test_card_fragment_and_phone_fold_onto_one_key():
    assert merchant_key("NETFLIX.COM 4805*1234") == merchant_key("Netflix 866-579-7172")
    assert merchant_key("NETFLIX.COM 4805*1234") == "netflix"


def test_reference_code_is_dropped_but_a_digit_in_a_name_is_kept():
    assert merchant_key("SPOTIFY P2A3B4C5") == "spotify"
    # 7-ELEVEN keeps its digit-bearing token: one digit is a name, four is a ref.
    assert merchant_key("7-ELEVEN 33625") == merchant_key("7 ELEVEN #33625")


def test_noise_words_and_dates_are_dropped():
    assert merchant_key("POS DEBIT SPOTIFY USA 03/14") == "spotify usa"


def test_nothing_usable_returns_empty_string():
    assert merchant_key(None) == ""
    assert merchant_key("  4805 1234  ") == ""


def test_gaps_are_day_counts_between_sorted_dates():
    assert sp.gaps([date(2026, 3, 1), date(2026, 1, 1), date(2026, 2, 1)]) == [31, 28]


def test_clean_monthly_is_monthly_with_full_consistency():
    cadence, consistency, median = sp.classify_cadence([30, 31, 30, 31])
    assert (cadence, consistency, median) == ("monthly", 1.0, 30)


def test_weekend_drift_is_still_monthly():
    # Real billing lands early on weekends; 26..33 must not break the bucket.
    cadence, consistency, _ = sp.classify_cadence([30, 28, 33, 29, 31, 26])
    assert cadence == "monthly"
    assert consistency == 1.0


def test_weekly_and_yearly_buckets():
    assert sp.classify_cadence([7, 7, 8])[0] == "weekly"
    assert sp.classify_cadence([365, 366, 365])[0] == "yearly"


def test_irregular_shopping_is_not_a_cadence():
    # Median 11 falls inside biweekly's 14±3, so the median alone would say
    # yes. The consistency gate is what rejects it.
    cadence, consistency, _ = sp.classify_cadence([3, 11, 40, 2, 19])
    assert cadence is None
    assert consistency < sp.MIN_CADENCE_CONSISTENCY


def test_two_occurrences_is_never_enough():
    assert sp.classify_cadence([30]) == (None, 0.0, 0)


def test_amount_variation_separates_a_fixed_price_from_a_supermarket():
    assert sp.amount_variation([Decimal("39.90")] * 3) == 0.0
    assert (
        sp.amount_variation([Decimal("10"), Decimal("100"), Decimal("50")])
        > sp.MAX_AMOUNT_VARIATION
    )
    assert sp.amount_variation([]) == 1.0
