"""How alike two descriptions are, in one place.

Token overlap over the longer side. It lived in `connection_service`,
where the bank-sync fuzzy merge tuned it, and was reproduced inside the
matching engine because that module is pure: it holds no session and
imports no service, so it could not reach across to a module that pulls in
models and SQLAlchemy.

Two copies of one formula drift, and this one is a threshold people tune
against. So it moves here instead: a function with no dependencies, which
the pure engine may import without giving up what makes it pure.

It is deliberately unforgiving. A bank string and a hand-typed one rarely
share tokens exactly, which is why the exact-amount signal carries the
weight and this only guards against two promises of the same value.
"""
from __future__ import annotations

import re
from typing import Optional


def token_overlap(a: Optional[str], b: Optional[str]) -> float:
    """0 when nothing is shared, 1 when the words are the same set."""
    if not a or not b:
        return 0.0
    tokens_a = {token for token in a.lower().split() if token}
    tokens_b = {token for token in b.lower().split() if token}
    if not tokens_a or not tokens_b:
        return 0.0
    return len(tokens_a & tokens_b) / max(len(tokens_a), len(tokens_b))


#: Fragments that are never part of a merchant's name. Order matters: the
#: phone pattern runs before the date pattern so "866-579-7172" is consumed
#: whole rather than half-eaten as a date.
_NOISE_PATTERNS = (
    re.compile(r"\b\d{3}[-\s]\d{3}[-\s]?\d{4}\b"),          # 866-579-7172
    re.compile(r"\b\d{1,2}[/-]\d{1,2}([/-]\d{2,4})?\b"),    # 03/14, 3-14-25
)
_TLD = re.compile(r"\.(com|net|org|co|io|br|uk)\b")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
#: Words banks add to every descriptor. Dropping them is what lets one
#: merchant's card-present and card-not-present strings meet.
_NOISE_TOKENS = frozenset({
    "pos", "debit", "credit", "card", "payment", "pmt", "purchase",
    "recurring", "autopay", "ach", "web", "ppd", "des", "id", "visa",
    "mastercard", "www", "tst", "sq",
})


def merchant_key(raw: Optional[str]) -> str:
    """A stable grouping key for the merchant behind a bank descriptor.

    Not a display name and not reversible: two descriptors that mean the same
    shop must land on the same string, and that is the only promise. Empty
    means the descriptor carried no name at all, which the caller must treat
    as ungroupable rather than as a group of its own.
    """
    if not raw:
        return ""
    text = raw.lower()
    for pattern in _NOISE_PATTERNS:
        text = pattern.sub(" ", text)
    text = _NON_ALNUM.sub(" ", _TLD.sub(" ", text))

    tokens = []
    for token in text.split():
        if token in _NOISE_TOKENS:
            continue
        digits = sum(character.isdigit() for character in token)
        if digits == len(token):
            continue  # a store, card or order number
        if digits >= 2 and len(token) >= 5:
            continue  # a reference code: "p2a3b4c5", not a word
        tokens.append(token)
    return " ".join(tokens)
