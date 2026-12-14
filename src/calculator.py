"""Deterministic RideWise policy and pricing calculation engine.

All policy arithmetic (UTC->IST conversions, rental optimization, v1 vs v2
cancellation cutoffs, GOLD tier 30-min grace period, EV <10% battery fee,
damage claim filtering, and 18% GST) lives here so the LLM never guesses math.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

IST_OFFSET = timedelta(hours=5, minutes=30)
IST_TZ = timezone(IST_OFFSET, name="IST")

# Policy Version 2 effective 1 July 2026, 00:00:00 IST == 2026-06-30 18:30:00 UTC
V2_CUTOFF_UTC = datetime(2026, 6, 30, 18, 30, 0, tzinfo=timezone.utc)
GST_RATE = 0.18


def parse_utc(ts: str | None) -> datetime | None:
    """Parse an ISO-like SQLite UTC timestamp ('YYYY-MM-DD HH:MM:SS')."""
    if not ts:
        return None
    cleaned = ts.strip().replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ValueError(f"Unrecognized timestamp format: {ts}")


def utc_to_ist_str(ts: str | None) -> str | None:
    """Convert a UTC timestamp string to formatted IST string."""
    dt = parse_utc(ts)
    if dt is None:
        return None
    return dt.astimezone(IST_TZ).strftime("%Y-%m-%d %H:%M:%S IST")


def compute_rental_quote(
    hourly_rate: float,
    daily_rate: float,
    hours: int,
    vehicle_type: str,
) -> dict[str, Any]:
    """Compute optimal rental charge, 18% GST, and security deposit per RW-POL-01."""
    if hours < 2:
        return {
            "error": "MINIMUM_DURATION_VIOLATION",
            "message": "Minimum rental duration is 2 hours (RW-POL-01 §3.2).",
            "citations": ["RW-POL-01 §3.2"],
        }

    full_days = hours // 24
    rem_hours = hours % 24
    rem_hourly_cost = rem_hours * hourly_rate
    rem_capped_cost = min(rem_hourly_cost, daily_rate) if rem_hours > 0 else 0.0
    base_rental = round(full_days * daily_rate + rem_capped_cost, 2)
    gst_amount = round(base_rental * GST_RATE, 2)
    total_rental_incl_gst = round(base_rental + gst_amount, 2)

    vtype = vehicle_type.upper()
    if vtype in ("BIKE", "EV_BIKE"):
        deposit = 1000.0
        deposit_rule = "₹1,000 refundable deposit for Bike / EV bike (any duration)"
    elif vtype in ("SCOOTER", "EV_SCOOTER"):
        deposit = 500.0 if hours >= 24 else 0.0
        deposit_rule = (
            "₹500 refundable deposit for Scooter / EV scooter (>= 24 hours)"
            if hours >= 24
            else "₹0 deposit for Scooter / EV scooter (< 24 hours)"
        )
    else:
        deposit = 0.0
        deposit_rule = "Unknown vehicle type"

    return {
        "hours": hours,
        "full_24h_blocks": full_days,
        "remaining_hours": rem_hours,
        "hourly_rate": hourly_rate,
        "daily_rate": daily_rate,
        "daily_cap_applied_on_remainder": rem_hours > 0 and rem_hourly_cost > daily_rate,
        "base_rental_excl_gst": base_rental,
        "gst_18pct": gst_amount,
        "total_rental_incl_gst": total_rental_incl_gst,
        "security_deposit_no_gst": deposit,
        "deposit_rule": deposit_rule,
        "total_upfront_payable": round(total_rental_incl_gst + deposit, 2),
        "citations": ["RW-POL-01 §3.2", "RW-POL-01 §4.1", "RW-POL-01 §4.3", "RW-POL-01 §5.1", "RW-POL-01 §5.2"],
    }


def summarize_payments(payments: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate booking, deposit, penalty, and refund payments cleanly."""
    summary: dict[str, dict[str, float]] = {
        "BOOKING_SUCCESS": {"amount_excl_gst": 0.0, "gst": 0.0, "total": 0.0, "count": 0},
        "BOOKING_PENDING": {"amount_excl_gst": 0.0, "gst": 0.0, "total": 0.0, "count": 0},
        "BOOKING_FAILED": {"amount_excl_gst": 0.0, "gst": 0.0, "total": 0.0, "count": 0},
        "DEPOSIT_SUCCESS": {"amount_excl_gst": 0.0, "gst": 0.0, "total": 0.0, "count": 0},
        "DEPOSIT_PENDING": {"amount_excl_gst": 0.0, "gst": 0.0, "total": 0.0, "count": 0},
        "PENALTY_SUCCESS": {"amount_excl_gst": 0.0, "gst": 0.0, "total": 0.0, "count": 0},
        "PENALTY_PENDING": {"amount_excl_gst": 0.0, "gst": 0.0, "total": 0.0, "count": 0},
        "REFUND_SUCCESS": {"amount_excl_gst": 0.0, "gst": 0.0, "total": 0.0, "count": 0},
    }
    for p in payments:
        key = f"{p['payment_type']}_{p['payment_status']}"
        if key not in summary:
            summary[key] = {"amount_excl_gst": 0.0, "gst": 0.0, "total": 0.0, "count": 0}
        amt = float(p.get("amount") or 0.0)
        gst = float(p.get("gst_amount") or 0.0)
        summary[key]["amount_excl_gst"] = round(summary[key]["amount_excl_gst"] + amt, 2)
        summary[key]["gst"] = round(summary[key]["gst"] + gst, 2)
        summary[key]["total"] = round(summary[key]["total"] + amt + gst, 2)
        summary[key]["count"] += 1
    return summary


def evaluate_cancellation_refund(
    booking: dict[str, Any],
    payments: list[dict[str, Any]],
    hypothetical_cancel_utc: str | None = None,
    cancelled_by: str | None = None,
) -> dict[str, Any]:
    """Determine applicable policy version (v1 vs v2) and exact refund entitlement."""
    booked_dt = parse_utc(booking["booked_at"])
    start_dt = parse_utc(booking["scheduled_start"])
    assert booked_dt is not None and start_dt is not None

    is_v2 = booked_dt >= V2_CUTOFF_UTC
    policy_doc = "RW-POL-03 (Version 2)" if is_v2 else "RW-POL-02 (Version 1)"

    status = booking["booking_status"]
    effective_cancel_str = hypothetical_cancel_utc or booking.get("cancelled_at")
    pay_summary = summarize_payments(payments)
    paid_excl_gst = pay_summary["BOOKING_SUCCESS"]["amount_excl_gst"]
    paid_gst = pay_summary["BOOKING_SUCCESS"]["gst"]
    deposit_paid = pay_summary["DEPOSIT_SUCCESS"]["amount_excl_gst"]

    citations = [
        f"{'RW-POL-03' if is_v2 else 'RW-POL-02'} Scope (cutoff 1 July 2026 00:00 IST / 2026-06-30 18:30:00 UTC by booked_at)",
    ]

    refund_pct = 0.0
    reason = ""
    lead_hours: float | None = None

    if status == "NSH" and not hypothetical_cancel_utc:
        refund_pct = 0.0
        reason = "Booking is a No-Show (NSH). No refund is given for a no-show."
        citations.extend(["RW-POL-01 §7.2", "RW-POL-03 §3.1" if is_v2 else "RW-POL-02 §3.1"])
    elif (status == "CNL_S" and not hypothetical_cancel_utc) or (cancelled_by and cancelled_by.upper() == "RIDEWISE"):
        refund_pct = 1.0
        reason = "Cancelled by RideWise (CNL_S): 100% refund regardless of timing."
        citations.append("RW-POL-03 §2.1" if is_v2 else "RW-POL-02 §2.1")
    elif effective_cancel_str:
        cancel_dt = parse_utc(effective_cancel_str)
        assert cancel_dt is not None
        lead_hours = (start_dt - cancel_dt).total_seconds() / 3600.0
        if lead_hours <= 0:
            refund_pct = 0.0
            reason = (
                f"Cancellation time is not before scheduled pickup ({round(lead_hours, 2)}h); "
                "cannot cancel at or after pickup (no-show / ongoing terms apply)."
            )
            citations.append("RW-POL-01 §7.1")
        elif is_v2:
            citations.append("RW-POL-03 §1.1 & Annexure 1 (v2)")
            if lead_hours >= 48.0:
                refund_pct = 1.0
                reason = f"Cancelled {round(lead_hours, 2)}h before pickup (>= 48h slab under v2 -> 100% refund)."
            elif lead_hours >= 12.0:
                refund_pct = 0.75
                reason = f"Cancelled {round(lead_hours, 2)}h before pickup (12h to <48h slab under v2 -> 75% refund)."
            elif lead_hours >= 2.0:
                refund_pct = 0.25
                reason = f"Cancelled {round(lead_hours, 2)}h before pickup (2h to <12h slab under v2 -> 25% refund)."
            else:
                refund_pct = 0.0
                reason = f"Cancelled {round(lead_hours, 2)}h before pickup (<2h slab under v2 -> 0% refund)."
        else:
            citations.append("RW-POL-02 §1.1 (v1)")
            if lead_hours >= 24.0:
                refund_pct = 1.0
                reason = f"Cancelled {round(lead_hours, 2)}h before pickup (>= 24h slab under v1 -> 100% refund)."
            elif lead_hours >= 6.0:
                refund_pct = 0.50
                reason = f"Cancelled {round(lead_hours, 2)}h before pickup (6h to <24h slab under v1 -> 50% refund)."
            else:
                refund_pct = 0.0
                reason = f"Cancelled {round(lead_hours, 2)}h before pickup (<6h slab under v1 -> 0% refund)."
    else:
        return {
            "booking_id": booking["booking_id"],
            "applicable_policy": policy_doc,
            "booked_at_utc": booking["booked_at"],
            "booked_at_ist": utc_to_ist_str(booking["booked_at"]),
            "booking_status": status,
            "message": "Booking is not cancelled and no hypothetical cancellation time was provided.",
            "citations": citations,
        }

    expected_refund_excl_gst = round(paid_excl_gst * refund_pct, 2)
    expected_refund_gst = round(paid_gst * refund_pct, 2)
    expected_refund_total = round(expected_refund_excl_gst + expected_refund_gst, 2)

    recorded_refund_excl_gst = abs(pay_summary["REFUND_SUCCESS"]["amount_excl_gst"])
    recorded_refund_gst = abs(pay_summary["REFUND_SUCCESS"]["gst"])
    recorded_refund_total = abs(pay_summary["REFUND_SUCCESS"]["total"])
    discrepancy_excl_gst = round(expected_refund_excl_gst - recorded_refund_excl_gst, 2)

    return {
        "booking_id": booking["booking_id"],
        "is_hypothetical": bool(hypothetical_cancel_utc),
        "booking_status": status,
        "applicable_policy": policy_doc,
        "booked_at_utc": booking["booked_at"],
        "booked_at_ist": utc_to_ist_str(booking["booked_at"]),
        "scheduled_start_utc": booking["scheduled_start"],
        "scheduled_start_ist": utc_to_ist_str(booking["scheduled_start"]),
        "cancellation_time_utc": effective_cancel_str,
        "cancellation_time_ist": utc_to_ist_str(effective_cancel_str) if effective_cancel_str else None,
        "hours_before_pickup": round(lead_hours, 2) if lead_hours is not None else None,
        "refund_percentage": int(round(refund_pct * 100)),
        "rule_explanation": reason,
        "rental_paid_excl_gst": paid_excl_gst,
        "rental_gst_paid": paid_gst,
        "expected_refund_excl_gst": expected_refund_excl_gst,
        "expected_refund_gst": expected_refund_gst,
        "expected_refund_total_incl_gst": expected_refund_total,
        "recorded_refund_excl_gst": recorded_refund_excl_gst,
        "recorded_refund_gst": recorded_refund_gst,
        "recorded_refund_total_incl_gst": recorded_refund_total,
        "refund_discrepancy_excl_gst": discrepancy_excl_gst if not hypothetical_cancel_utc else None,
        "security_deposit_paid": deposit_paid,
        "deposit_note": (
            "Security deposit (₹" + f"{deposit_paid:.2f}, no GST) is returned in full separately via the payment gateway "
            "within 3 working days and does not appear as a REFUND row in RideWise payments."
            if deposit_paid > 0
            else "No paid security deposit recorded on this booking."
        ),
        "citations": citations + ["RW-POL-01 §4.3", "RW-POL-01 §5.2", "RW-POL-01 §5.3"],
    }


def evaluate_penalties(
    booking: dict[str, Any],
    customer: dict[str, Any],
    vehicle: dict[str, Any],
    payments: list[dict[str, Any]],
    damage_reports: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute exact late return fee, EV low-battery fee, and damage charges vs recorded payments."""
    citations: list[str] = []
    tier = (customer.get("customer_tier") or "STANDARD").upper()
    hourly_rate = float(vehicle["hourly_rate"])
    vtype = (vehicle.get("vehicle_type") or "").upper()

    # 1. Late Return Fee
    sched_end = parse_utc(booking.get("scheduled_end"))
    actual_ret = parse_utc(booking.get("actual_return_at"))
    late_minutes = 0.0
    billable_late_hours = 0
    late_fee_excl_gst = 0.0
    grace_applied = False
    late_note = "Returned on time or not yet returned."

    if sched_end and actual_ret and actual_ret > sched_end:
        late_minutes = round((actual_ret - sched_end).total_seconds() / 60.0, 2)
        if tier == "GOLD" and late_minutes <= 30.0:
            grace_applied = True
            billable_late_hours = 0
            late_fee_excl_gst = 0.0
            late_note = (
                f"Returned {late_minutes} min late. GOLD tier has a 30-minute grace period "
                "(<= 30 min -> ₹0 late fee)."
            )
            citations.append("RW-POL-04 Annexure A (GOLD 30-min grace period)")
        else:
            billable_late_hours = math.ceil(late_minutes / 60.0)
            late_fee_excl_gst = round(billable_late_hours * 1.5 * hourly_rate, 2)
            if tier == "GOLD":
                late_note = (
                    f"Returned {late_minutes} min late (> 30 min GOLD grace period). "
                    f"Full lateness charged from minute 1: {billable_late_hours} hr(s) × 1.5 × ₹{hourly_rate:.2f} = ₹{late_fee_excl_gst:.2f} (excl. GST)."
                )
                citations.extend(["RW-POL-04 §1.2", "RW-POL-04 §1.3", "RW-POL-04 Annexure A"])
            else:
                late_note = (
                    f"Returned {late_minutes} min late ({tier} tier has no grace period). "
                    f"Charged {billable_late_hours} hr(s) × 1.5 × ₹{hourly_rate:.2f} = ₹{late_fee_excl_gst:.2f} (excl. GST)."
                )
                citations.extend(["RW-POL-04 §1.2", "RW-POL-04 Annexure A"])

    # 2. EV Low-Battery Fee
    battery_pct = booking.get("return_battery_pct")
    ev_low_battery_fee_excl_gst = 0.0
    ev_note = "Not applicable (non-EV or not yet returned)."
    if vtype in ("EV_SCOOTER", "EV_BIKE") and battery_pct is not None:
        if int(battery_pct) < 10:
            ev_low_battery_fee_excl_gst = 150.0
            ev_note = f"EV returned at {battery_pct}% (< 10% RED zone) -> ₹150.00 flat fee (excl. GST)."
            citations.extend(["RW-POL-04 §2", "RW-POL-05 Figure 2"])
        else:
            ev_low_battery_fee_excl_gst = 0.0
            ev_note = f"EV returned at {battery_pct}% (>= 10% threshold) -> ₹0 fee."
            citations.extend(["RW-POL-04 §2", "RW-POL-05 Figure 2 (10% exact boundary)"])

    # 3. Damage Reports
    charged_damage_excl_gst = 0.0
    damage_breakdown: list[dict[str, Any]] = []
    for d in damage_reports:
        cs = (d.get("claim_status") or "").upper()
        cost = float(d.get("assessed_cost") or 0.0)
        is_billed = cs == "CHARGED"
        if is_billed:
            charged_damage_excl_gst = round(charged_damage_excl_gst + cost, 2)
        damage_breakdown.append(
            {
                "report_id": d["report_id"],
                "category": d["damage_category"],
                "severity": d["severity"],
                "claim_status": cs,
                "assessed_cost_excl_gst": cost,
                "currently_charged": is_billed,
                "description": d["description"],
            }
        )
    if damage_reports:
        citations.append("RW-POL-04 §3.1")

    expected_total_excl_gst = round(
        late_fee_excl_gst + ev_low_battery_fee_excl_gst + charged_damage_excl_gst, 2
    )
    expected_gst = round(expected_total_excl_gst * GST_RATE, 2)
    expected_total_incl_gst = round(expected_total_excl_gst + expected_gst, 2)

    pay_summary = summarize_payments(payments)
    recorded_penalty_success_excl_gst = pay_summary["PENALTY_SUCCESS"]["amount_excl_gst"]
    recorded_penalty_pending_excl_gst = pay_summary["PENALTY_PENDING"]["amount_excl_gst"]
    recorded_penalty_all_excl_gst = round(
        recorded_penalty_success_excl_gst + recorded_penalty_pending_excl_gst, 2
    )

    if expected_total_excl_gst > 0:
        citations.append("RW-POL-04 Overview (18% GST on all penalties)")

    return {
        "booking_id": booking["booking_id"],
        "customer_tier": tier,
        "vehicle_model": vehicle["model"],
        "vehicle_type": vtype,
        "hourly_rate": hourly_rate,
        "scheduled_end_ist": utc_to_ist_str(booking.get("scheduled_end")),
        "actual_return_ist": utc_to_ist_str(booking.get("actual_return_at")),
        "late_minutes": late_minutes,
        "grace_period_applied": grace_applied,
        "billable_late_hours": billable_late_hours,
        "late_fee_excl_gst": late_fee_excl_gst,
        "late_note": late_note,
        "return_battery_pct": battery_pct,
        "ev_low_battery_fee_excl_gst": ev_low_battery_fee_excl_gst,
        "ev_note": ev_note,
        "damage_claims": damage_breakdown,
        "charged_damage_excl_gst": charged_damage_excl_gst,
        "expected_penalties_excl_gst": expected_total_excl_gst,
        "expected_penalties_gst_18pct": expected_gst,
        "expected_penalties_total_incl_gst": expected_total_incl_gst,
        "recorded_penalty_success_excl_gst": recorded_penalty_success_excl_gst,
        "recorded_penalty_pending_excl_gst": recorded_penalty_pending_excl_gst,
        "discrepancy_excl_gst": round(expected_total_excl_gst - recorded_penalty_all_excl_gst, 2),
        "citations": list(dict.fromkeys(citations)),
    }
