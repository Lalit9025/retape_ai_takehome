"""Top-level orchestration for evaluate_offer: pick a cadence and a creditor-
payment shape (feasibility.schedule), simulate the resulting timeline once
with the program fee deferred to test feasibility (feasibility.simulate),
then either front-load the fee for the real schedule or report the minimum
rescue funding. See ASSIGNMENT.md for the full specification.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from feasibility.models import (
    Client,
    CreditorRules,
    Offer,
    default_first_payment_date,
    monthly_payment_dates,
    offer_total_cents,
    program_fee_cents,
    round_half_up,
)
from feasibility.schedule import choose_schedule
from feasibility.simulate import cadence_balances, compute_additional_funds, front_load_fee, simulate


@dataclass
class ScheduleRow:
    date: date
    creditor_payment_cents: int
    program_fee_cents: int
    bank_fee_cents: int
    balance_cents: int


@dataclass
class FundsOption:
    amount_cents: int
    within_guardrail: bool
    reason: str
    # lump-sum only:
    date: date | None = None
    # monthly-increment only:
    num_drafts: int | None = None


@dataclass
class AdditionalFunds:
    lump_sum: FundsOption
    monthly_increment: FundsOption


@dataclass
class Result:
    feasible: bool
    # One of "even", "staircase", or "balloon" — the shape your solution produced
    # (driven by the creditor flags). None when infeasible.
    pay_shape_used: str | None = None
    schedule: list[ScheduleRow] | None = None
    additional_funds: AdditionalFunds | None = None

    def to_dict(self) -> dict:
        out: dict = {"feasible": self.feasible, "pay_shape_used": self.pay_shape_used}
        out["schedule"] = (
            [
                {
                    "date": r.date.isoformat(),
                    "creditor_payment_cents": r.creditor_payment_cents,
                    "program_fee_cents": r.program_fee_cents,
                    "bank_fee_cents": r.bank_fee_cents,
                    "balance_cents": r.balance_cents,
                }
                for r in self.schedule
            ]
            if self.schedule is not None
            else None
        )
        if self.additional_funds is None:
            out["additional_funds"] = None
        else:
            def opt(o: FundsOption) -> dict:
                d = {
                    "amount_cents": o.amount_cents,
                    "within_guardrail": o.within_guardrail,
                    "reason": o.reason,
                }
                if o.date is not None:
                    d["date"] = o.date.isoformat()
                if o.num_drafts is not None:
                    d["num_drafts"] = o.num_drafts
                return d

            out["additional_funds"] = {
                "lump_sum": opt(self.additional_funds.lump_sum),
                "monthly_increment": opt(self.additional_funds.monthly_increment),
            }
        return out


def _usable_cadence_dates(client: Client, offer: Offer, rules: CreditorRules) -> list[date]:
    first_payment = offer.first_payment_date or default_first_payment_date(client)
    k_max = min(rules.max_payments, rules.max_terms)
    candidates = monthly_payment_dates(first_payment, k_max)
    return [d for d in candidates if d <= client.last_draft_date]


def _shape_for(rules: CreditorRules) -> str:
    if rules.even_pays:
        return "even"
    if rules.is_ballooning_allowed:
        return "balloon"
    return "staircase"


def _unschedulable_result() -> Result:
    """No k in [1, k_max] can even reach offer_total under the floor rules
    (e.g. the base minimum alone, times k, already exceeds it). This is a
    rules conflict, not a cash shortfall -- no amount of extra funding fixes
    it, so both funds options are reported as failing outright."""
    reason = "creditor rules cannot reach the offer total for any payment count; no funding fixes this"
    return Result(
        feasible=False,
        pay_shape_used=None,
        schedule=None,
        additional_funds=AdditionalFunds(
            lump_sum=FundsOption(amount_cents=0, within_guardrail=False, reason=reason, date=None),
            monthly_increment=FundsOption(amount_cents=0, within_guardrail=False, reason=reason, num_drafts=0),
        ),
    )


def evaluate_offer(client: Client, offer: Offer, rules: CreditorRules) -> Result:
    """Evaluate a single offer. See ASSIGNMENT.md for the full specification.

    Return a Result with feasible=True and a schedule when the offer fits, or
    feasible=False with additional_funds (minimum lump sum AND minimum monthly
    increment) when it does not.
    """
    offer_total = offer_total_cents(offer)
    program_fee = program_fee_cents(offer, rules)

    avail_dates = _usable_cadence_dates(client, offer, rules)
    shape = _shape_for(rules)
    chosen = choose_schedule(rules, offer_total, len(avail_dates), shape)
    if chosen is None:
        return _unschedulable_result()

    k, payments = chosen
    dates = avail_dates[:k]

    timeline = simulate(client, dates, payments, rules.bank_fee_cents, fee_amounts=[0] * k)
    balances = cadence_balances(timeline, k)
    min_balance = min((e.balance_cents for e in timeline), default=client.current_balance_cents)
    feasible = min_balance >= 0 and balances[-1] >= program_fee

    if feasible:
        fee_amounts, actual_balances = front_load_fee(balances, program_fee)
        rows = [
            ScheduleRow(
                date=d,
                creditor_payment_cents=payment,
                program_fee_cents=fee,
                bank_fee_cents=rules.bank_fee_cents,
                balance_cents=actual_balance,
            )
            for d, payment, fee, actual_balance in zip(dates, payments, fee_amounts, actual_balances)
        ]
        return Result(feasible=True, pay_shape_used=shape, schedule=rows, additional_funds=None)

    needed = compute_additional_funds(timeline, last_cadence_index=k - 1, program_fee_cents=program_fee, client=client)

    lump_guardrail = round_half_up(0.65 * offer_total)
    lump_within = needed.lump_sum_cents <= lump_guardrail
    lump = FundsOption(
        amount_cents=needed.lump_sum_cents,
        within_guardrail=lump_within,
        reason="" if lump_within else f"lump sum exceeds 65% of the offer total ({lump_guardrail} cents)",
        date=needed.lump_sum_date,
    )

    increment_guardrail = max(10000, round_half_up(0.40 * client.draft_amount_cents))
    if needed.increment_blocked:
        increment = FundsOption(
            amount_cents=needed.increment_cents,
            within_guardrail=False,
            reason="a required date has no future drafts left to increment",
            num_drafts=needed.num_future_drafts,
        )
    else:
        increment_within = needed.increment_cents <= increment_guardrail
        increment = FundsOption(
            amount_cents=needed.increment_cents,
            within_guardrail=increment_within,
            reason="" if increment_within else f"monthly increment exceeds the guardrail ({increment_guardrail} cents)",
            num_drafts=needed.num_future_drafts,
        )

    return Result(
        feasible=False,
        pay_shape_used=None,
        schedule=None,
        additional_funds=AdditionalFunds(lump_sum=lump, monthly_increment=increment),
    )
