"""RBAC-enforced, strictly read-only SQLite data access layer for RideWise Assist."""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from src.calculator import (
    compute_rental_quote,
    evaluate_cancellation_refund,
    evaluate_penalties,
    summarize_payments,
    utc_to_ist_str,
)

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ridewise.db"

FORBIDDEN_SQL_PATTERN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|DETACH|PRAGMA|VACUUM|REPLACE|REINDEX|ANALYZE|LOAD_EXTENSION)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AuthContext:
    role: Literal["customer", "support_agent"]
    customer_id: str | None = None

    def normalized_customer_id(self) -> str | None:
        return self.customer_id.strip().upper() if self.customer_id else None


class RideWiseDB:
    """Read-only database service with code-enforced customer/agent RBAC."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        env_path = os.getenv("RIDEWISE_DB_PATH")
        self.db_path = Path(db_path or env_path or DEFAULT_DB_PATH).resolve()
        if not self.db_path.exists():
            raise FileNotFoundError(f"RideWise database not found at {self.db_path}")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        return conn

    # ------------------------------------------------------------------
    # Authentication / Login verification
    # ------------------------------------------------------------------
    def verify_customer_exists(self, customer_id: str) -> dict[str, Any] | None:
        cid = customer_id.strip().upper()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT customer_id, full_name, city, kyc_status, customer_tier, created_at
                FROM customers
                WHERE customer_id = ?
                """,
                (cid,),
            ).fetchone()
            return dict(row) if row else None

    def _resolve_target_customer(
        self, auth: AuthContext, requested_customer_id: str | None
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Enforce customer-level isolation in code."""
        if auth.role == "customer":
            own_id = auth.normalized_customer_id()
            if not own_id:
                return None, {"error": "ACCESS_DENIED", "message": "Missing customer session ID."}
            if requested_customer_id and requested_customer_id.strip().upper() != own_id:
                return None, {
                    "error": "ACCESS_DENIED",
                    "message": "Customers can only access their own account and records.",
                }
            return own_id, None

        # support_agent
        if not requested_customer_id:
            return None, {
                "error": "MISSING_CUSTOMER_ID",
                "message": "Please specify a customer_id when looking up a specific customer.",
            }
        return requested_customer_id.strip().upper(), None

    def _annotate_booking_ist(self, b: dict[str, Any]) -> dict[str, Any]:
        out = dict(b)
        for field in ("booked_at", "scheduled_start", "scheduled_end", "actual_return_at", "cancelled_at"):
            if out.get(field):
                out[f"{field}_ist"] = utc_to_ist_str(out[field])
        return out

    # ------------------------------------------------------------------
    # Customer-scoped & Support-Agent-callable lookup tools
    # ------------------------------------------------------------------
    def get_customer_profile(
        self, auth: AuthContext, customer_id: str | None = None
    ) -> dict[str, Any]:
        target_id, err = self._resolve_target_customer(auth, customer_id)
        if err:
            return err
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT customer_id, full_name, phone, email, city, date_of_birth,
                       driving_license_no, kyc_status, customer_tier, created_at
                FROM customers
                WHERE customer_id = ?
                """,
                (target_id,),
            ).fetchone()
            if not row:
                return {"error": "NOT_FOUND", "message": f"Customer {target_id} was not found."}
            data = dict(row)
            data["created_at_ist"] = utc_to_ist_str(data.get("created_at"))
            # Support agents handle PII responsibly; mask license unless full profile needed
            if auth.role == "support_agent" and data.get("driving_license_no"):
                dl = data["driving_license_no"]
                data["driving_license_masked"] = f"{dl[:4]}****{dl[-4:]}" if len(dl) > 8 else "****"
            return data

    def get_customer_bookings(
        self,
        auth: AuthContext,
        customer_id: str | None = None,
        booking_status: str | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        target_id, err = self._resolve_target_customer(auth, customer_id)
        if err:
            return err
        safe_limit = max(1, min(int(limit), 50))
        query = """
            SELECT b.*, v.registration_no, v.vehicle_type, v.model, v.hub_name,
                   v.hourly_rate, v.daily_rate, v.battery_capacity_kwh
            FROM bookings b
            JOIN vehicles v ON b.vehicle_id = v.vehicle_id
            WHERE b.customer_id = ?
        """
        params: list[Any] = [target_id]
        if booking_status:
            query += " AND b.booking_status = ?"
            params.append(booking_status.strip().upper())
        query += " ORDER BY b.booked_at DESC LIMIT ?"
        params.append(safe_limit)

        with self._connect() as conn:
            rows = [self._annotate_booking_ist(dict(r)) for r in conn.execute(query, params).fetchall()]
            return {"customer_id": target_id, "count": len(rows), "bookings": rows}

    def get_booking_details(self, auth: AuthContext, booking_id: str) -> dict[str, Any]:
        bid = booking_id.strip().upper()
        with self._connect() as conn:
            b_row = conn.execute("SELECT * FROM bookings WHERE booking_id = ?", (bid,)).fetchone()
            if not b_row:
                return {"error": "NOT_FOUND", "message": f"Booking {bid} was not found."}
            booking = dict(b_row)

            # Enforce strict ownership for customers (without leaking existence/owner details)
            if auth.role == "customer" and booking["customer_id"] != auth.normalized_customer_id():
                return {
                    "error": "ACCESS_DENIED",
                    "message": f"Booking {bid} is not associated with your account or access is denied.",
                }

            customer = dict(
                conn.execute(
                    "SELECT customer_id, full_name, kyc_status, customer_tier, city FROM customers WHERE customer_id = ?",
                    (booking["customer_id"],),
                ).fetchone()
            )
            vehicle = dict(
                conn.execute("SELECT * FROM vehicles WHERE vehicle_id = ?", (booking["vehicle_id"],)).fetchone()
            )
            payments = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM payments WHERE booking_id = ? ORDER BY paid_at ASC", (bid,)
                ).fetchall()
            ]
            for p in payments:
                p["paid_at_ist"] = utc_to_ist_str(p.get("paid_at"))

            damages = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM damage_reports WHERE booking_id = ? ORDER BY reported_at ASC", (bid,)
                ).fetchall()
            ]
            for d in damages:
                d["reported_at_ist"] = utc_to_ist_str(d.get("reported_at"))

            pay_summary = summarize_payments(payments)
            penalty_eval = evaluate_penalties(booking, customer, vehicle, payments, damages)
            cancel_eval = (
                evaluate_cancellation_refund(booking, payments)
                if booking["booking_status"] in ("CNL_U", "CNL_S", "NSH")
                else None
            )

            return {
                "booking": self._annotate_booking_ist(booking),
                "customer": customer,
                "vehicle": vehicle,
                "payments": payments,
                "payment_summary": pay_summary,
                "damage_reports": damages,
                "penalty_assessment": penalty_eval,
                "cancellation_assessment": cancel_eval,
            }

    def get_customer_payments(
        self,
        auth: AuthContext,
        customer_id: str | None = None,
        booking_id: str | None = None,
    ) -> dict[str, Any]:
        target_id, err = self._resolve_target_customer(auth, customer_id)
        if err:
            return err
        query = """
            SELECT p.*, b.customer_id, b.booking_status, b.booked_at
            FROM payments p
            JOIN bookings b ON p.booking_id = b.booking_id
            WHERE b.customer_id = ?
        """
        params: list[Any] = [target_id]
        if booking_id:
            query += " AND p.booking_id = ?"
            params.append(booking_id.strip().upper())
        query += " ORDER BY p.paid_at DESC LIMIT 100"

        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(query, params).fetchall()]
            for r in rows:
                r["paid_at_ist"] = utc_to_ist_str(r.get("paid_at"))
            return {
                "customer_id": target_id,
                "count": len(rows),
                "payment_summary": summarize_payments(rows),
                "payments": rows,
            }

    def get_customer_damage_reports(
        self,
        auth: AuthContext,
        customer_id: str | None = None,
        booking_id: str | None = None,
    ) -> dict[str, Any]:
        target_id, err = self._resolve_target_customer(auth, customer_id)
        if err:
            return err
        query = """
            SELECT d.*, b.customer_id, v.model, v.vehicle_type, v.hub_name
            FROM damage_reports d
            JOIN bookings b ON d.booking_id = b.booking_id
            JOIN vehicles v ON d.vehicle_id = v.vehicle_id
            WHERE b.customer_id = ?
        """
        params: list[Any] = [target_id]
        if booking_id:
            query += " AND d.booking_id = ?"
            params.append(booking_id.strip().upper())
        query += " ORDER BY d.reported_at DESC LIMIT 50"

        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(query, params).fetchall()]
            for r in rows:
                r["reported_at_ist"] = utc_to_ist_str(r.get("reported_at"))
            return {"customer_id": target_id, "count": len(rows), "damage_reports": rows}

    # ------------------------------------------------------------------
    # Public catalog & calculator tools (available to both roles)
    # ------------------------------------------------------------------
    def search_vehicles(
        self,
        auth: AuthContext,
        hub_name: str | None = None,
        vehicle_type: str | None = None,
        model: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Search vehicles. Customers only see ACTIVE fleet catalog; agents can filter any status."""
        effective_status = "ACTIVE" if auth.role == "customer" else (status.strip().upper() if status else None)
        query = """
            SELECT vehicle_id, vehicle_type, model, hub_name, hourly_rate, daily_rate,
                   battery_capacity_kwh, status
                   {extra_cols}
            FROM vehicles
            WHERE 1=1
        """.format(
            extra_cols=", registration_no, commissioned_on" if auth.role == "support_agent" else ""
        )
        params: list[Any] = []
        if effective_status:
            query += " AND status = ?"
            params.append(effective_status)
        if hub_name:
            query += " AND LOWER(hub_name) LIKE ?"
            params.append(f"%{hub_name.strip().lower()}%")
        if vehicle_type:
            query += " AND UPPER(vehicle_type) = ?"
            params.append(vehicle_type.strip().upper())
        if model:
            query += " AND LOWER(model) LIKE ?"
            params.append(f"%{model.strip().lower()}%")
        query += " ORDER BY hub_name, vehicle_type, hourly_rate ASC"

        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(query, params).fetchall()]
            return {"count": len(rows), "vehicles": rows}

    def calculate_rental_quote_tool(
        self,
        auth: AuthContext,
        hours: int,
        vehicle_id: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            if vehicle_id:
                row = conn.execute(
                    "SELECT vehicle_id, model, vehicle_type, hub_name, hourly_rate, daily_rate FROM vehicles WHERE vehicle_id = ?",
                    (vehicle_id.strip().upper(),),
                ).fetchone()
            elif model:
                row = conn.execute(
                    "SELECT vehicle_id, model, vehicle_type, hub_name, hourly_rate, daily_rate FROM vehicles WHERE LOWER(model) LIKE ? LIMIT 1",
                    (f"%{model.strip().lower()}%",),
                ).fetchone()
            else:
                return {"error": "MISSING_VEHICLE", "message": "Provide vehicle_id or model."}

            if not row:
                return {"error": "NOT_FOUND", "message": "Vehicle not found."}
            v = dict(row)
            quote = compute_rental_quote(v["hourly_rate"], v["daily_rate"], int(hours), v["vehicle_type"])
            quote["vehicle"] = v
            return quote

    def simulate_booking_cancellation(
        self,
        auth: AuthContext,
        booking_id: str,
        hypothetical_cancel_time_utc: str | None = None,
        cancelled_by: str | None = None,
    ) -> dict[str, Any]:
        details = self.get_booking_details(auth, booking_id)
        if "error" in details:
            return details
        return evaluate_cancellation_refund(
            details["booking"],
            details["payments"],
            hypothetical_cancel_utc=hypothetical_cancel_time_utc,
            cancelled_by=cancelled_by,
        )

    # ------------------------------------------------------------------
    # Support Agent ONLY operational tools
    # ------------------------------------------------------------------
    def run_readonly_sql(self, auth: AuthContext, sql: str) -> dict[str, Any]:
        if auth.role != "support_agent":
            return {
                "error": "ACCESS_DENIED",
                "message": "Operational SQL queries are restricted to authorized Support Agents.",
            }

        cleaned = sql.strip()
        # Remove SQL comments before inspecting
        no_comments = re.sub(r"--[^\n]*", "", cleaned)
        no_comments = re.sub(r"/\*.*?\*/", "", no_comments, flags=re.DOTALL).strip()
        # Allow a single trailing semicolon only
        if no_comments.endswith(";"):
            no_comments = no_comments[:-1].strip()

        if ";" in no_comments:
            return {"error": "INVALID_SQL", "message": "Only a single SELECT statement is allowed."}
        if not re.match(r"^(SELECT|WITH)\b", no_comments, re.IGNORECASE):
            return {"error": "INVALID_SQL", "message": "Only SELECT / WITH read-only queries are permitted."}
        if FORBIDDEN_SQL_PATTERN.search(no_comments):
            return {"error": "FORBIDDEN_SQL", "message": "Write or administrative SQL statements are blocked."}

        try:
            with self._connect() as conn:
                cur = conn.execute(no_comments)
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = cur.fetchmany(101)
                truncated = len(rows) > 100
                limited_rows = [dict(zip(cols, r)) for r in rows[:100]]
                return {
                    "row_count": len(limited_rows),
                    "truncated_at_100": truncated,
                    "columns": cols,
                    "rows": limited_rows,
                }
        except sqlite3.Error as exc:
            return {"error": "SQL_ERROR", "message": str(exc)}

    def find_operational_anomalies(
        self, auth: AuthContext, check_type: str
    ) -> dict[str, Any]:
        if auth.role != "support_agent":
            return {
                "error": "ACCESS_DENIED",
                "message": "Operational audit tools are restricted to Support Agents.",
            }

        queries = {
            "pending_kyc_upcoming": """
                SELECT b.booking_id, b.customer_id, c.full_name, c.kyc_status,
                       b.scheduled_start, v.hub_name, v.model
                FROM bookings b
                JOIN customers c ON b.customer_id = c.customer_id
                JOIN vehicles v ON b.vehicle_id = v.vehicle_id
                WHERE b.booking_status = 'UPC' AND c.kyc_status != 'VERIFIED'
                ORDER BY b.scheduled_start ASC LIMIT 50
            """,
            "pending_payments": """
                SELECT p.payment_id, p.booking_id, b.customer_id, p.payment_type,
                       p.amount, p.gst_amount, p.payment_method, p.paid_at, p.remarks
                FROM payments p
                JOIN bookings b ON p.booking_id = b.booking_id
                WHERE p.payment_status = 'PENDING'
                ORDER BY p.paid_at DESC LIMIT 50
            """,
            "open_or_disputed_damage": """
                SELECT d.report_id, d.booking_id, b.customer_id, v.model, v.hub_name,
                       d.damage_category, d.severity, d.assessed_cost, d.claim_status, d.description
                FROM damage_reports d
                JOIN bookings b ON d.booking_id = b.booking_id
                JOIN vehicles v ON d.vehicle_id = v.vehicle_id
                WHERE d.claim_status IN ('OPEN', 'DISPUTED')
                ORDER BY d.reported_at DESC LIMIT 50
            """,
            "maintenance_and_retired_vehicles": """
                SELECT vehicle_id, registration_no, vehicle_type, model, hub_name, status, commissioned_on
                FROM vehicles
                WHERE status != 'ACTIVE'
                ORDER BY status, hub_name
            """,
            "hub_summary": """
                SELECT v.hub_name,
                       COUNT(DISTINCT v.vehicle_id) AS total_vehicles,
                       SUM(CASE WHEN v.status = 'ACTIVE' THEN 1 ELSE 0 END) AS active_vehicles,
                       COUNT(b.booking_id) AS total_bookings
                FROM vehicles v
                LEFT JOIN bookings b ON v.vehicle_id = b.vehicle_id
                GROUP BY v.hub_name
                ORDER BY total_bookings DESC
            """,
        }

        sql = queries.get(check_type)
        if not sql:
            return {
                "error": "UNKNOWN_CHECK",
                "available_checks": list(queries.keys()),
            }
        return self.run_readonly_sql(auth, sql)
