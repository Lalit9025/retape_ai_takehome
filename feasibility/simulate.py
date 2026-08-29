"""Walks the merged ledger + cadence-date timeline, and derives the program
fee's placement and the Part 2 (additional funds) numbers from it.

Every date's running balance -- whether it comes from a plain ledger entry or
a cadence-date debit -- is what "feasible" ultimately means, so one timeline
walk is the single source of truth for all three questions this module
answers: where the fee can go, whether the offer fits, and (if not) how much
extra it would take.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from feasibility.models import Client


@dataclass
class TimelineEvent:
    date: date
    balance_cents: int
    future_drafts_so_far: int
    cadence_index: int | None  # which cadence payment this event is, if any


def simulate(
    client: Client,
    cadence_dates: list[date],
    payments: list[int],
    bank_fee_cents: int,
    fee_amounts: list[int] | None = None,
) -> list[TimelineEvent]:
    """Chronological walk of every future ledger entry plus every cadence-date
    debit (payment + bank fee + this date's slice of the program fee).
    Same-day ordering is credits, then ledger debits, then the cadence debit.
    """
    fee_amounts = fee_amounts if fee_amounts is not None else [0] * len(cadence_dates)

    raw_events = []  # (date, same_day_rank, signed_amount, is_draft_credit, cadence_index)
    for entry in client.ledger:
        if entry.date <= client.as_of_date:
            continue
        is_credit = entry.type == "credit"
        signed = entry.amount_cents if is_credit else -entry.amount_cents
        raw_events.append((entry.date, 0 if is_credit else 1, signed, is_credit, None))
    for i, (d, payment, fee) in enumerate(zip(cadence_dates, payments, fee_amounts)):
        debit = payment + bank_fee_cents + fee
        raw_events.append((d, 2, -debit, False, i))
    raw_events.sort(key=lambda e: (e[0], e[1]))

    balance = client.current_balance_cents
    future_drafts = 0
    timeline = []
    for d, _, amount, is_credit, cadence_index in raw_events:
        balance += amount
        if is_credit:
            future_drafts += 1
        timeline.append(TimelineEvent(d, balance, future_drafts, cadence_index))
    return timeline


def cadence_balances(timeline: list[TimelineEvent], k: int) -> list[int]:
    """Balance after each cadence date's payment + bank fee (+ any fee
    already included), indexed 0..k-1 in cadence order."""
    balances: list[int | None] = [None] * k
    for event in timeline:
        if event.cadence_index is not None:
            balances[event.cadence_index] = event.balance_cents
    return balances  # type: ignore[return-value]


def front_load_fee(balances_without_fee: list[int], total_fee: int) -> tuple[list[int], list[int]]:
    """Greedily place the program fee as early as each date's slack allows.
    Returns (fee_per_date, actual_balance_per_date)."""
    fee_amounts = []
    actual_balances = []
    remaining = total_fee
    fee_collected_so_far = 0
    for balance in balances_without_fee:
        slack = max(0, balance - fee_collected_so_far)
        take = min(remaining, slack)
        fee_amounts.append(take)
        remaining -= take
        fee_collected_so_far += take
        actual_balances.append(balance - fee_collected_so_far)
    return fee_amounts, actual_balances


@dataclass
class FundsNeeded:
    lump_sum_cents: int
    lump_sum_date: date
    increment_cents: int
    increment_blocked: bool
    num_future_drafts: int


def compute_additional_funds(
    timeline: list[TimelineEvent],
    last_cadence_index: int,
    program_fee_cents: int,
    client: Client,
) -> FundsNeeded:
    """Minimum rescue funding, computed straight off the fee-free timeline:
    every date needs its balance >= 0, and the last cadence date additionally
    needs to absorb the whole deferred program fee -- so the deficit at each
    event is exactly how far it falls short of that.
    """
    deficits = []  # (deficit_cents, future_drafts_so_far)
    for event in timeline:
        needed = program_fee_cents if event.cadence_index == last_cadence_index else 0
        deficits.append((max(0, needed - event.balance_cents), event.future_drafts_so_far))

    lump_required = max((d for d, _ in deficits), default=0)

    increment_required = 0
    increment_blocked = False
    for deficit, drafts_so_far in deficits:
        if deficit <= 0:
            continue
        if drafts_so_far == 0:
            increment_blocked = True
            continue
        needed_x = -(-deficit // drafts_so_far)  # ceil division
        increment_required = max(increment_required, needed_x)

    num_future_drafts = sum(
        1 for entry in client.ledger if entry.type == "credit" and entry.date > client.as_of_date
    )

    return FundsNeeded(
        lump_sum_cents=lump_required,
        lump_sum_date=client.first_draft_date,
        increment_cents=increment_required,
        increment_blocked=increment_blocked,
        num_future_drafts=num_future_drafts,
    )
