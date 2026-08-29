"""Builds the creditor-payment amounts for a chosen number of payments `k`.

One construction serves every shape: peg each payment to the lowest amount the
rules allow at its position, for as long as they allow it, and push any
required growth as late as possible. This happens to be both the most
cash-friendly shape (best chance the balance never goes negative) and the
shape that leaves the most early slack for the program fee (see
ASSIGNMENT.md section 6) -- so feasibility-testing and the front-loading
objective can share the same schedule; only the fee's timing differs
(handled in simulate.py).
"""

from __future__ import annotations

from feasibility.models import CreditorRules


def position_floors(rules: CreditorRules, k: int) -> list[int]:
    """Minimum legal amount at each of the `k` payment positions (1-based),
    combining the base minimum, tiers, and the token-pay cap. Positions are
    filled left to right, so the first `max_token_pays` positions get to sit
    at the bare minimum; once that budget is spent, a position must strictly
    exceed it (interpreted as the smallest possible excess: +1 cent) unless a
    tier already demands more."""
    floors = []
    token_used = 0
    for position in range(1, k + 1):
        tier_floor = rules.min_payment_cents
        for from_position, min_cents in rules.min_payment_tiers:
            if position >= from_position:
                tier_floor = max(tier_floor, min_cents)
        if tier_floor > rules.min_payment_cents:
            floors.append(tier_floor)
        elif token_used < rules.max_token_pays:
            floors.append(rules.min_payment_cents)
            token_used += 1
        else:
            floors.append(rules.min_payment_cents + 1)
    return floors


def distribute_evenly(count: int, total: int) -> list[int]:
    """Split `total` into `count` as-equal-as-possible non-decreasing parts,
    remainder cents going to the latest entries."""
    base, remainder = divmod(total, count)
    return [base] * (count - remainder) + [base + 1] * remainder


def _group_runs(values: list[int]) -> list[list[int]]:
    """Indices grouped into maximal runs of equal, adjacent values."""
    groups: list[list[int]] = []
    for i, v in enumerate(values):
        if groups and values[groups[-1][-1]] == v:
            groups[-1].append(i)
        else:
            groups.append([i])
    return groups


def _merge_to_segment_cap(floors: list[int], max_segments: int) -> list[int]:
    """If the floor pattern already needs more distinct levels than
    `max_segments` allows, raise the earliest groups up to match the next
    group (always legal -- paying more than the floor is never a violation)
    until the count fits."""
    values = list(floors)
    groups = _group_runs(values)
    while len(groups) > max_segments:
        first_group, next_group = groups[0], groups[1]
        raised_value = values[next_group[0]]
        for i in first_group:
            values[i] = raised_value
        groups = _group_runs(values)
    return values


def build_payments(rules: CreditorRules, k: int, offer_total: int, shape: str) -> list[int] | None:
    """Construct `k` non-decreasing creditor payments summing exactly to
    `offer_total`. Returns None if `k` payments can't reach that total under
    the floor rules. `shape` is one of "even", "balloon", "staircase"."""
    floors = position_floors(rules, k)
    if sum(floors) > offer_total:
        return None

    if shape == "even":
        payments = distribute_evenly(k, offer_total)
        return payments if payments[0] >= max(floors) else None

    if shape == "balloon":
        return floors[:-1] + [offer_total - sum(floors[:-1])]

    # staircase: at most `max_segments` distinct levels, remainder dumped
    # onto the latest (highest) level so early payments stay as low as
    # possible.
    floors = _merge_to_segment_cap(floors, rules.max_segments)
    leftover = offer_total - sum(floors)
    if leftover < 0:
        return None
    last_group = _group_runs(floors)[-1]
    bump = distribute_evenly(len(last_group), leftover)
    payments = list(floors)
    for offset, i in enumerate(last_group):
        payments[i] += bump[offset]
    return payments


def choose_schedule(rules: CreditorRules, offer_total: int, k_max: int, shape: str) -> tuple[int, list[int]] | None:
    """Try payment counts from `k_max` down to 1 (more payments spread the
    obligation thinner, which only helps both the fee-front-loading
    objective and feasibility), returning the first one that works."""
    for k in range(k_max, 0, -1):
        payments = build_payments(rules, k, offer_total, shape)
        if payments is not None:
            return k, payments
    return None
