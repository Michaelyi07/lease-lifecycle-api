"""Pricing rule functions — documented stub interface (S1-RULE swap point).

The interface layer MUST NOT hardcode any amount arithmetic: every amount it
persists comes from one of the functions below. This module is the stub agreed
with the S1-RULE ticket; the real implementation swaps in here without touching
the service/route layers.

Amounts are always integer cents (分).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .models import Lease


@dataclass(frozen=True)
class RenewalTerms:
    monthly_rent_cents: int
    start_date: date
    end_date: date


def compute_renewal_terms(original_lease: "Lease", override: dict | None = None) -> RenewalTerms:
    """Terms for the renewal lease.

    Stub default: copy the commercial terms of the original lease unless the
    request overrides them; keep the same term length; start the day after the
    original expiry (half-open range keeps contiguity legal).
    """
    term_days = (original_lease.end_date - original_lease.start_date).days
    start = original_lease.end_date + timedelta(days=1)
    end = start + timedelta(days=term_days)
    monthly = original_lease.monthly_rent_cents
    if override:
        if override.get("monthly_rent_cents") is not None:
            monthly = int(override["monthly_rent_cents"])
        if override.get("term_months") is not None:
            months = int(override["term_months"])
            y, m = divmod((start.month - 1) + months, 12)
            end = date(start.year + y, m + 1, 1) - timedelta(days=1)
    return RenewalTerms(monthly_rent_cents=monthly, start_date=start, end_date=end)


def compute_change_amount_delta(
    lease: "Lease", workstations_added: int, workstations_removed: int
) -> int:
    """Monthly rent delta (cents) for an expansion/reduction.

    Stub default: per-seat monthly rent = monthly_rent_cents; delta is the net
    seat change times that rent. Positive = expansion surcharge.
    """
    return (workstations_added - workstations_removed) * int(lease.monthly_rent_cents)


def compute_termination_days_of_use(lease: "Lease", termination_date: date) -> int:
    """Days of use in the termination month, inclusive of the termination day.

    Stub default: from max(lease.start_date, first day of the termination
    month) through termination_date, both ends inclusive.
    """
    month_start = date(termination_date.year, termination_date.month, 1)
    use_from = max(lease.start_date, month_start)
    return (termination_date - use_from).days + 1


__all__ = [
    "RenewalTerms",
    "compute_renewal_terms",
    "compute_change_amount_delta",
    "compute_termination_days_of_use",
]
