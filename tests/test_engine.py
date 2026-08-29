"""Own tests beyond the four provided cases: token/tier floors, the
max_segments merge, same-day credit-before-debit ordering, the horizon limit,
a balance that hits exactly $0, fee compliance around the first payment date,
and both Part 2 guardrail outcomes (pass and fail)."""

from __future__ import annotations

from datetime import date

import pytest

from feasibility.engine import evaluate_offer
from feasibility.models import Client, CreditorRules, LedgerEntry, Offer, load_case, round_half_up
from feasibility.models import program_fee_cents as expected_program_fee_cents
from feasibility.schedule import build_payments, position_floors
from feasibility.simulate import simulate


# --- round-half-up, not Python's default round-half-to-even -----------------


def test_round_half_up_breaks_ties_away_from_zero():
    # Python's builtin round() would give 0, 2, 2, 4 here (half-to-even) --
    # the spec requires 1, 2, 3, 4 (half always rounds up).
    assert round_half_up(0.5) == 1
    assert round_half_up(1.5) == 2
    assert round_half_up(2.5) == 3
    assert round_half_up(3.5) == 4
    assert round_half_up(50000.5) == 50001


def _rules(**overrides):
    base = dict(
        max_terms=12,
        max_payments=12,
        min_payment_cents=2500,
        max_token_pays=6,
        min_payment_tiers=[],
        even_pays=False,
        is_ballooning_allowed=False,
        max_segments=4,
        bank_fee_cents=0,
        program_fee_pct=0.0,
    )
    base.update(overrides)
    return CreditorRules(**base)


# --- position_floors: base min, token-pay cap, tiers -----------------------


def test_token_pay_cap_forces_strict_excess_after_cap():
    rules = _rules(max_token_pays=2)
    floors = position_floors(rules, 4)
    assert floors == [2500, 2500, 2501, 2501]


def test_tier_floor_overrides_once_reached():
    rules = _rules(max_token_pays=6, min_payment_tiers=[(3, 5000)])
    floors = position_floors(rules, 4)
    assert floors == [2500, 2500, 5000, 5000]


# --- max_segments: merge down when the floor pattern needs more levels -----


def test_staircase_merges_extra_floor_levels_down_to_max_segments():
    rules = _rules(
        min_payment_cents=1000,
        max_token_pays=1,
        min_payment_tiers=[(3, 3000), (5, 6000)],
        max_segments=2,
    )
    payments = build_payments(rules, k=5, offer_total=20000, shape="staircase")
    assert payments == [3000, 3000, 3000, 3000, 8000]
    assert sum(payments) == 20000
    assert payments == sorted(payments)
    assert len(set(payments)) <= rules.max_segments


# --- exact-sum, non-decreasing across all three shapes ---------------------


@pytest.mark.parametrize("shape", ["even", "balloon", "staircase"])
def test_payments_sum_exactly_and_never_decrease(shape):
    rules = _rules(
        even_pays=(shape == "even"),
        is_ballooning_allowed=(shape == "balloon"),
        min_payment_tiers=[(4, 4000)],
    )
    payments = build_payments(rules, k=6, offer_total=37000, shape=shape)
    assert sum(payments) == 37000
    assert payments == sorted(payments)


# --- same-day ordering: credits apply before debits -------------------------


def test_same_day_credit_applies_before_debit():
    client = Client(
        draft_amount_cents=0,
        draft_day=1,
        first_draft_date=date(2026, 1, 1),
        last_draft_date=date(2026, 1, 1),
        as_of_date=date(2025, 12, 31),
        current_balance_cents=0,
        ledger=[
            LedgerEntry(date(2026, 1, 1), 1000, "credit"),
            LedgerEntry(date(2026, 1, 1), 900, "debit"),
        ],
    )
    timeline = simulate(client, cadence_dates=[], payments=[], bank_fee_cents=0)
    assert [e.balance_cents for e in timeline] == [1000, 100]
    assert min(e.balance_cents for e in timeline) >= 0


# --- a balance that hits exactly $0, and fee compliance --------------------


def test_balance_hits_exactly_zero():
    client, offer, rules = load_case("cases/case1_feasible_even")
    result = evaluate_offer(client, offer, rules)
    assert any(row.balance_cents == 0 for row in result.schedule)


def test_fee_never_collected_before_first_payment_and_sums_exactly():
    client, offer, rules = load_case("cases/case1_feasible_even")
    result = evaluate_offer(client, offer, rules)

    # No cadence date -- and therefore no fee -- precedes first_payment_date;
    # the first payment date itself is allowed to carry fee too.
    assert result.schedule[0].date == offer.first_payment_date
    assert all(row.date >= offer.first_payment_date for row in result.schedule)
    assert result.schedule[0].program_fee_cents > 0

    total_fee_collected = sum(row.program_fee_cents for row in result.schedule)
    assert total_fee_collected == expected_program_fee_cents(offer, rules)


# --- horizon limit -----------------------------------------------------------


def test_no_cadence_date_exceeds_horizon():
    client, offer, rules = load_case("cases/case4_tiers")
    from feasibility.engine import _usable_cadence_dates

    dates = _usable_cadence_dates(client, offer, rules)
    assert all(d <= client.last_draft_date for d in dates)


def test_first_payment_past_horizon_is_handled_not_crashed():
    client, offer, rules = load_case("cases/case1_feasible_even")
    offer.first_payment_date = date(2027, 1, 1)  # past last_draft_date
    result = evaluate_offer(client, offer, rules)
    assert result.feasible is False


# --- Part 2 guardrails: one that passes, one (each) that fails -------------


def _single_payment_case(*, offer_total, program_fee_pct, draft_amount, first_payment_date):
    client = Client(
        draft_amount_cents=draft_amount,
        draft_day=1,
        first_draft_date=date(2026, 1, 1),
        last_draft_date=date(2026, 1, 1),
        as_of_date=date(2025, 12, 31),
        current_balance_cents=0,
        ledger=[LedgerEntry(date(2026, 1, 1), draft_amount, "credit")],
    )
    offer = Offer(
        creditor="X",
        current_balance_cents=offer_total,
        original_balance_cents=offer_total,
        settlement_pct=1.0,
        first_payment_date=first_payment_date,
    )
    rules = _rules(
        max_terms=1,
        max_payments=1,
        min_payment_cents=100,
        max_token_pays=1,
        even_pays=True,
        max_segments=1,
        program_fee_pct=program_fee_pct,
    )
    return client, offer, rules


def test_lump_sum_guardrail_can_fail():
    client, offer, rules = _single_payment_case(
        offer_total=1000, program_fee_pct=0.0, draft_amount=100, first_payment_date=date(2026, 1, 1)
    )
    result = evaluate_offer(client, offer, rules)
    assert result.feasible is False
    lump = result.additional_funds.lump_sum
    assert lump.amount_cents == 900
    assert lump.within_guardrail is False  # 900 > round(0.65 * 1000) = 650


def test_monthly_increment_blocked_when_deficit_precedes_any_draft():
    # The sole cadence date (Jan 31) falls before the client's sole draft
    # (Feb 1), so at the one date that needs money, zero drafts have landed
    # yet -- no per-draft increment can reach it.
    client, offer, rules = _single_payment_case(
        offer_total=500, program_fee_pct=0.0, draft_amount=1000, first_payment_date=date(2026, 1, 31)
    )
    client.first_draft_date = date(2026, 2, 1)
    client.last_draft_date = date(2026, 2, 1)
    client.ledger = [LedgerEntry(date(2026, 2, 1), 1000, "credit")]

    result = evaluate_offer(client, offer, rules)
    assert result.feasible is False
    increment = result.additional_funds.monthly_increment
    assert increment.within_guardrail is False
    assert "draft" in increment.reason
