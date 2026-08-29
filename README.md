# Settlement Feasibility & Fee Engine — Take-home

Welcome, and thanks for taking the time. The full problem is in
[`ASSIGNMENT.md`](./ASSIGNMENT.md). This README is just orientation.

## The task in one line

Given a client's escrow account, a settlement offer, and a creditor's rules,
decide whether the offer is affordable (and schedule it, collecting our fee as
early as allowed) or — if not — compute the minimum extra funding needed.

## Setup

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
```

## Layout

```
hiring_takehome/
├── ASSIGNMENT.md            # full specification — read this
├── feasibility/
│   ├── models.py            # data models, JSON loaders, date/EOM helpers (provided)
│   └── engine.py            # >>> implement evaluate_offer here <<< (+ Result shape)
├── cases/                   # four example cases (client.json / offer.json / creditor_rules.json)
│   ├── case1_feasible_even
│   ├── case2_infeasible_minima
│   ├── case3_balloon
│   └── case4_tiers
├── tests/
│   ├── test_smoke.py        # scaffolding sanity tests (pass out of the box)
│   └── test_cases.py        # example expectations — make these pass, then add your own
├── run.py                   # python run.py cases/<case>
└── requirements.txt
```

## Run

```bash
# evaluate a single case (prints the Result as JSON)
python run.py cases/case1_feasible_even

# tests
pytest -q
```

Out of the box, `tests/test_smoke.py` passes and `tests/test_cases.py` fails —
the latter is your target. Go beyond those four cases with your own tests.

## Approach

The whole thing rests on one idea: the cheapest way to pay the creditor (low
payments early, growth pushed to the end wherever the rules require it) is
also the safest way to pay them. Keeping payments small early leaves more
room in the account for everything else, including our own fee. Because of
that, I never needed two separate mechanisms — one to check whether an offer
is affordable and another to build the "good" schedule. It's the same
schedule doing both jobs; only the fee's timing changes between them.

Roughly, here's what happens for each case:

I first build the creditor's payment amounts for some number of payments,
`k`. That means working out the floor at every position — the base minimum,
the token-pay cap, any tiers — and then applying whatever flag the creditor
set. `even_pays` just splits the total evenly. Ballooning holds every payment
but the last at its floor and drops whatever's left into that final one.
Otherwise, the floor pattern gets folded down until it fits inside
`max_segments` distinct levels, with any leftover piled onto the last one. I
pick the largest `k` the floors allow, since spreading payments across more
dates only helps — smaller early payments mean more room for the fee, and an
easier time keeping the balance positive.

Then I run the whole ledger once, assuming the program fee lands entirely on
the last cadence date. That's the most forgiving assumption you can make
about the fee, since collecting any of it earlier can only make some earlier
date tighter. So if the balance still dips negative anywhere under that
assumption, no fee placement is going to rescue it — the offer just isn't
affordable.

If it is affordable, I go back over those same balances and hand out the fee
greedily instead: take as much as each date can spare, starting from the
first payment date, until the whole fee is collected. That's the schedule in
the output.

If it isn't, that same deferred-fee run already tells me exactly how short
each date falls. The lump sum answer is just the worst shortfall anywhere,
placed as early as it can be, since an earlier deposit never hurts. The
monthly increment answer looks at how many drafts had already landed by each
short date and works out the smallest per-draft top-up that would have
covered it.

I did try a more exhaustive approach first, searching across values of `k`
and fee placements instead of deriving them directly. It would have worked —
`k`'s range is always small — but once it became clear the deficit only
depends on the fee-free balance sequence, computing it directly was both
simpler to follow and exact, so I dropped the search.

## Shape / ballooning interpretation

Even payments are the literal even split described in the rules, using the
largest `k` whose equal share still clears every floor.

For ballooning, everything but the last payment sits right at its floor, and
the last one takes whatever's left over. I didn't need a separate check to
make sure that last payment is big enough — if `k` was accepted at all, the
leftover is guaranteed to already cover that position's own floor too.

For the staircase, the token cap and any tiers already produce a floor
pattern with its own natural number of levels. If that number already fits
inside `max_segments`, I use it as-is, just topping up the last level to hit
the total exactly. If the natural pattern needs more levels than allowed, I
merge the earliest ones upward — raising them to match the next level, which
is always fine since paying more than a floor is never a violation — until
the count fits.

## Assumptions

A few spots where the spec and the provided code disagreed, or where a real
choice had to be made:

- The assignment note says the offer's balance field was renamed to
  `creditor_balance_cents`, but `models.py` and all four fixture files still
  use `current_balance_cents`. I went with what the code and fixtures
  actually contain rather than the note.
- The program fee only ever lands on one of the `k` payment dates already
  chosen — I didn't add a separate fee-only date beyond those. In every
  provided case, `k` ends up equal to however many cadence dates fit before
  the horizon, so there was never room for one anyway, but it's worth calling
  this out as a simplification rather than something the fixtures happened to
  force.
- Rounding uses an explicit round-half-up, via `Decimal`, since Python's
  built-in `round()` rounds half to even, which the assignment rules out.
- The lump sum's date is reported as the client's first draft date, the
  earliest point it could go in. The assignment only asks for a date, and
  anything before the first shortfall works equally well.
- Once the token-pay cap is used up, a payment has to "strictly exceed" the
  base minimum. I read that as the smallest possible excess: one cent over.

## Known edge cases / limitations

- If a staircase's leftover doesn't divide evenly across the last level's
  positions, the remainder (same rule as even-pays) goes onto the latest
  ones — which could, in an unlucky case, split that level into two
  cent-apart values and push the count one over `max_segments`. None of the
  four cases hit this, since their leftovers happen to divide evenly. I'm
  noting it rather than solving it, since the assignment specifically invites
  documenting interpretations like this instead of chasing an exact formula.
- If no `k` at all can reach the offer total under the floor rules — a
  conflict in the rules themselves, not a cash problem — `evaluate_offer`
  reports the offer as infeasible with both funding options marked as
  failing. No amount of money fixes that kind of conflict, and none of the
  provided cases run into it.
- The monthly increment gets marked as blocked if some date that needs
  rescuing has zero drafts posted by then, since a per-draft top-up can't
  reach a date before the first draft lands. There's a test for exactly this:
  `test_monthly_increment_blocked_when_deficit_precedes_any_draft`.

## What to submit

Your implementation, your tests, and a short README section describing:
- your approach and the alternatives you considered,
- **your interpretation of the payment shapes** (even / staircase / balloon — we
  left these loosely defined on purpose),
- assumptions you made, and known edge cases / limitations.

Budget ~5–6 hours. Prefer a correct, well-tested core over breadth. When in
doubt, write down your assumption and keep going.
