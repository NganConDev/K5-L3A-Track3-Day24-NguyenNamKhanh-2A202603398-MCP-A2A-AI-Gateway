from __future__ import annotations

from datetime import date, datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter


def _parse_date(value: str | None) -> date | None:
    """Parse an ISO-like date or datetime string into a calendar date."""
    if not value:
        return None
    text = value.strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _parse_dt(value: str | None) -> datetime | None:
    """Parse an ISO-like datetime string into a naive/UTC-comparable datetime."""
    if not value:
        return None
    text = value.strip().replace(" ", "T")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return dt.replace(tzinfo=None)
    except ValueError:
        return None


def _round2(value: float) -> float:
    return round(float(value) + 1e-12, 2)


def _unique_list(items: list[str], limit: int = 20) -> list[str]:
    seen: dict[str, None] = {}
    for item in items:
        if item and item not in seen:
            seen[item] = None
    return list(seen.keys())[:limit]


def _classify_intent(message: str) -> str:
    msg = message.lower()
    dup_keys = (
        "double charge",
        "charged twice",
        "charge twice",
        "same charge",
        "more than one charge",
        "several payments",
    )
    if any(k in msg for k in dup_keys):
        return "duplicate_or_split"
    if any(k in msg for k in ("charged more", "does not match", "wrong with the payment")):
        return "payment_mismatch"
    if any(k in msg for k in ("out of stock", "unavailable")):
        return "unavailable"
    if (
        "where is the refund" in msg
        or "haven't received my refund" in msg
        or ("refund" in msg and "canceled" in msg)
    ):
        return "refund_or_canceled"
    if "canceled" in msg:
        return "canceled"
    if any(k in msg for k in ("late", "after the promised date", "days late", "week late")):
        return "late_delivery"
    if "never received" in msg:
        return "not_received"
    return "general"


class _CaseContext:
    def __init__(self, case_id: str, gateway: ResilientGateway, trace: TraceWriter) -> None:
        self.case_id = case_id
        self.gateway = gateway
        self.trace = trace
        self.collected_refs: set[str] = set()
        self.consumed_refs: set[str] = set()
        self.used_refs: list[str] = []

    def assign(self, target: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="task_assigned",
            actor="coordinator",
            target=target,
            decision_code=decision_code,
        )

    def handoff(self, actor: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="handoff",
            actor=actor,
            target="coordinator",
            decision_code=decision_code,
        )

    async def call_and_consume(self, actor: str, tool_name: str, **kwargs: str) -> dict[str, Any]:
        evidence = await self.gateway.call(tool_name, case_id=self.case_id, **kwargs)
        ref = evidence["evidence_ref"]
        self.collected_refs.add(ref)
        self.consumed_refs.add(ref)
        self.used_refs.append(ref)
        self.trace.emit(
            case_id=self.case_id,
            event_type="tool_result_consumed",
            actor=actor,
            tool_name=tool_name,
            evidence_refs=[ref],
        )
        return evidence


def _verify_and_finalize(
    ctx: _CaseContext,
    output: dict[str, Any],
    known_entities: dict[str, set[str]],
) -> dict[str, Any]:
    """Verify output invariants before finalizing; downgrade on any violation."""
    errors: list[str] = []

    assessment = output["assessment"]
    fin = output["financial_resolution"]
    lines = fin["refund_lines"]
    line_sum = _round2(sum(line["amount_brl"] for line in lines))
    rec_refund = _round2(fin["recommended_refund_brl"])

    if abs(line_sum - rec_refund) > 0.01:
        errors.append("REFUND_SUM_MISMATCH")

    if assessment["case_status"] == "no_action" and rec_refund > 0:
        errors.append("NO_ACTION_WITH_REFUND")

    if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        errors.append("ACTION_REQUIRED_WITHOUT_ACTIONS")

    if assessment["primary_issue"] == "insufficient_evidence":
        if rec_refund > 0 or lines:
            errors.append("INSUFFICIENT_WITH_REFUND")
        if assessment["confidence"] > 0.4:
            errors.append("INSUFFICIENT_HIGH_CONFIDENCE")

    if not (0.0 <= assessment["confidence"] <= 1.0):
        errors.append("CONFIDENCE_OUT_OF_RANGE")

    for ref in output["evidence_refs"]:
        if ref not in ctx.collected_refs or ref not in ctx.consumed_refs:
            errors.append("UNVERIFIED_EVIDENCE_REF")
            break

    aff = output["affected_entities"]
    for key in ("order_ids", "item_ids", "seller_ids", "payment_references", "shipment_ids"):
        for val in aff[key]:
            if val not in known_entities[key]:
                errors.append(f"UNKNOWN_ENTITY_{key.upper()}")
                break

    if errors:
        # Downgrade safely rather than inventing or forcing a pass
        safe_refs = _unique_list(
            [r for r in output["evidence_refs"] if r in ctx.collected_refs], 30
        )
        downgraded = {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": ctx.case_id,
            "assessment": {
                "primary_issue": "insufficient_evidence",
                "case_status": "needs_investigation",
                "confidence": 0.25,
            },
            "affected_entities": {
                k: _unique_list([v for v in aff[k] if v in known_entities[k]])
                for k in (
                    "order_ids",
                    "item_ids",
                    "seller_ids",
                    "payment_references",
                    "shipment_ids",
                )
            },
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": "VERIFIER_DOWNGRADE", "rank": 1}],
                "responsible_parties": [{"party_type": "unknown", "party_id": None}],
            },
            "evidence_refs": safe_refs,
            "data_conflicts": output.get("data_conflicts", []),
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": 0.0,
                "refund_lines": [],
            },
            "resolution_actions": ["ESCALATE_TO_MANUAL_REVIEW"],
        }
        ctx.trace.emit(
            case_id=ctx.case_id,
            event_type="verification_completed",
            actor="verifier",
            decision_code=f"DOWNGRADED_{errors[0]}"[:80],
            evidence_refs=safe_refs[:20],
        )
        return downgraded

    ctx.trace.emit(
        case_id=ctx.case_id,
        event_type="verification_completed",
        actor="verifier",
        decision_code="PASS",
        evidence_refs=output["evidence_refs"][:20],
    )
    return output


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Multi-agent coordinator + specialist workflow for L3A e-commerce complaints."""
    cid = case["case_id"]
    ctx = _CaseContext(cid, gateway, trace)
    intent = _classify_intent(case.get("customer_message", ""))

    known_entities: dict[str, set[str]] = {
        "order_ids": set(),
        "item_ids": set(),
        "seller_ids": set(),
        "payment_references": set(),
        "shipment_ids": set(),
    }

    order_ids = case.get("referenced_order_ids") or []
    if not order_ids:
        return _verify_and_finalize(
            ctx,
            {
                "schema_version": OUTPUT_SCHEMA_VERSION,
                "case_id": cid,
                "assessment": {
                    "primary_issue": "insufficient_evidence",
                    "case_status": "needs_investigation",
                    "confidence": 0.15,
                },
                "affected_entities": {k: [] for k in known_entities},
                "root_cause_analysis": {
                    "ranked_causes": [{"cause_code": "NO_ORDER_ID_IN_CASE", "rank": 1}],
                    "responsible_parties": [{"party_type": "unknown", "party_id": None}],
                },
                "evidence_refs": [],
                "data_conflicts": [],
                "financial_resolution": {
                    "currency": "BRL",
                    "recommended_refund_brl": 0.0,
                    "refund_lines": [],
                },
                "resolution_actions": ["REQUEST_ORDER_ID_FROM_CUSTOMER"],
            },
            known_entities,
        )

    order_id = order_ids[0]

    # --- 1. Order / Item Agent ---
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order_ev = await ctx.call_and_consume("order-agent", "get_order", order_id=order_id)
    order_data = order_ev["data"]

    if order_data.get("found") is False or not order_data.get("order_status"):
        ctx.handoff("order-agent", "ORDER_NOT_FOUND")
        return _verify_and_finalize(
            ctx,
            {
                "schema_version": OUTPUT_SCHEMA_VERSION,
                "case_id": cid,
                "assessment": {
                    "primary_issue": "insufficient_evidence",
                    "case_status": "needs_investigation",
                    "confidence": 0.2,
                },
                "affected_entities": {k: [] for k in known_entities},
                "root_cause_analysis": {
                    "ranked_causes": [{"cause_code": "ORDER_NOT_FOUND", "rank": 1}],
                    "responsible_parties": [{"party_type": "unknown", "party_id": None}],
                },
                "evidence_refs": _unique_list(ctx.used_refs, 30),
                "data_conflicts": [],
                "financial_resolution": {
                    "currency": "BRL",
                    "recommended_refund_brl": 0.0,
                    "refund_lines": [],
                },
                "resolution_actions": ["REQUEST_VALID_ORDER_REFERENCE"],
            },
            known_entities,
        )

    known_entities["order_ids"].add(order_id)
    items_ev = await ctx.call_and_consume("order-agent", "get_order_items", order_id=order_id)
    items_list = items_ev["data"].get("items") or []
    for item in items_list:
        if item.get("item_id"):
            known_entities["item_ids"].add(item["item_id"])
        if item.get("seller_id"):
            known_entities["seller_ids"].add(item["seller_id"])

    items_total = _round2(
        sum(float(it.get("price", 0.0)) + float(it.get("freight_value", 0.0)) for it in items_list)
    )
    freight_total = _round2(sum(float(it.get("freight_value", 0.0)) for it in items_list))
    order_status = str(order_data.get("order_status", "")).lower()
    if order_status == "unavailable" and known_entities["seller_ids"]:
        first_seller = next(iter(known_entities["seller_ids"]))
        await ctx.call_and_consume("order-agent", "get_seller", seller_id=first_seller)
    ctx.handoff("order-agent", f"ORDER_STATUS_{order_status.upper()}")

    # --- 2. Payment Agent ---
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await ctx.call_and_consume("payment-agent", "get_payments", order_id=order_id)
    payments = pay_ev["data"].get("payments") or []
    captured_payments = [p for p in payments if p.get("status", "captured") == "captured"]
    for p in payments:
        if p.get("payment_reference"):
            known_entities["payment_references"].add(p["payment_reference"])
    captured_total = _round2(sum(float(p.get("payment_value", 0.0)) for p in captured_payments))

    # Detect duplicate capture: same authorization_id and same payment_value
    auth_groups: dict[tuple[str, float], list[dict[str, Any]]] = {}
    for p in captured_payments:
        auth_id = p.get("authorization_id")
        val = _round2(float(p.get("payment_value", 0.0)))
        if auth_id:
            auth_groups.setdefault((str(auth_id), val), []).append(p)
    duplicate_payments: list[dict[str, Any]] = []
    for group in auth_groups.values():
        if len(group) > 1:
            duplicate_payments.extend(group[1:])

    ctx.handoff("payment-agent", "PAYMENTS_CHECKED")

    # --- 3. Refund Agent ---
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    ref_ev = await ctx.call_and_consume("refund-agent", "get_refunds", order_id=order_id)
    refunds = ref_ev["data"].get("refunds") or []
    ctx.handoff("refund-agent", "REFUNDS_FOUND" if refunds else "NO_REFUNDS")

    # --- 4. Shipment Agent ---
    ctx.assign("shipment-agent", "CHECK_SHIPMENT")
    ship_ev = await ctx.call_and_consume("shipment-agent", "get_shipment", order_id=order_id)
    ship_data = ship_ev["data"]
    ship_found = ship_data.get("found", True) and bool(ship_data.get("shipment_id"))
    if ship_found and ship_data.get("shipment_id"):
        known_entities["shipment_ids"].add(ship_data["shipment_id"])
    ctx.handoff("shipment-agent", "SHIPMENT_FOUND" if ship_found else "SHIPMENT_NOT_FOUND")

    # --- 5. Data Conflict Check (order vs shipment) ---
    data_conflicts: list[dict[str, Any]] = []
    if ship_found:
        ord_deliv = _parse_date(order_data.get("order_delivered_customer_date"))
        shp_deliv = _parse_date(ship_data.get("delivered_at"))
        if ord_deliv and shp_deliv and ord_deliv != shp_deliv:
            ctx.assign("policy-agent", "RESOLVE_DATA_CONFLICT")
            ds_pol = await ctx.call_and_consume("policy-agent", "get_policy", topic="data_sources")
            ctx.trace.emit(
                case_id=cid,
                event_type="policy_decided",
                actor="policy-agent",
                decision_code="SHIPMENT_AUTHORITATIVE_DELIVERY_DATE",
                evidence_refs=[ds_pol["evidence_ref"]],
            )
            ctx.handoff("policy-agent", "DATA_CONFLICT_RESOLVED")
            data_conflicts.append(
                {
                    "field": "delivered_at",
                    "sources": ["order", "shipment"],
                    "selected_source": "shipment",
                    "resolution_code": "POLICY_SHIPMENT_AUTHORITATIVE",
                }
            )

    # --- 6. Decision + Policy Agent ---
    primary_issue = "insufficient_evidence"
    case_status = "needs_investigation"
    confidence = 0.5
    causes: list[dict[str, Any]] = []
    parties: list[dict[str, Any]] = []
    refund_lines: list[dict[str, Any]] = []
    recommended_refund_brl = 0.0
    actions: list[str] = []

    seller_id = items_list[0].get("seller_id") if items_list else None
    carrier_id = ship_data.get("carrier_id") if ship_found else None

    # Priority 1: Refunds (pending or failed)
    if refunds:
        ctx.assign("policy-agent", "APPLY_REFUND_SLA_POLICY")
        pol = await ctx.call_and_consume("policy-agent", "get_policy", topic="refund_sla")
        r0 = refunds[0]
        r_status = str(r0.get("status", "")).lower()
        r_id = r0.get("refund_id") or order_id
        r_amount = _round2(float(r0.get("amount_brl", r0.get("amount", captured_total))))
        if r_status == "failed":
            primary_issue = "refund_failed"
            case_status = "action_required"
            confidence = 0.95
            causes = [{"cause_code": "PAYMENT_PROVIDER_REFUND_FAILED", "rank": 1}]
            parties = [{"party_type": "payment_provider", "party_id": None}]
            recommended_refund_brl = r_amount
            refund_lines = [
                {
                    "reason_code": "REFUND_FAILED_REISSUE",
                    "amount_brl": r_amount,
                    "entity_id": r_id,
                }
            ]
            actions = ["REISSUE_REFUND"]
        elif r_status == "pending":
            primary_issue = "refund_pending"
            case_status = "no_action"
            confidence = 0.95
            causes = [{"cause_code": "REFUND_PROCESSING_WITHIN_SLA", "rank": 1}]
            parties = [{"party_type": "payment_provider", "party_id": None}]
            recommended_refund_brl = 0.0
            refund_lines = []
            actions = ["INFORM_CUSTOMER_REFUND_SLA"]
        ctx.trace.emit(
            case_id=cid,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=primary_issue.upper(),
            evidence_refs=[pol["evidence_ref"]],
        )
        ctx.handoff("policy-agent", "POLICY_APPLIED")

    # Priority 2: Canceled or unavailable order that was paid
    elif order_status in ("canceled", "unavailable") and captured_total > 0:
        ctx.assign("policy-agent", "APPLY_REFUND_POLICY")
        pol = await ctx.call_and_consume("policy-agent", "get_policy", topic="refund")
        if order_status == "canceled":
            primary_issue = "canceled_order_paid"
            causes = [{"cause_code": "CANCELED_ORDER_CAPTURED", "rank": 1}]
            parties = [{"party_type": "platform", "party_id": None}]
            reason_code = "CANCELED_ORDER_FULL_REFUND"
        else:
            primary_issue = "unavailable_order_paid"
            causes = [{"cause_code": "UNAVAILABLE_ORDER_CAPTURED", "rank": 1}]
            parties = [{"party_type": "seller", "party_id": seller_id}]
            reason_code = "UNAVAILABLE_ORDER_FULL_REFUND"
        case_status = "action_required"
        confidence = 0.96
        recommended_refund_brl = captured_total
        refund_lines = [
            {
                "reason_code": reason_code,
                "amount_brl": captured_total,
                "entity_id": order_id,
            }
        ]
        actions = ["ISSUE_FULL_REFUND"]
        ctx.trace.emit(
            case_id=cid,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=primary_issue.upper(),
            evidence_refs=[pol["evidence_ref"]],
        )
        ctx.handoff("policy-agent", "POLICY_APPLIED")

    # Priority 3: Payment issues (duplicate_charge, payment_mismatch, valid_split_payment)
    elif duplicate_payments:
        ctx.assign("policy-agent", "APPLY_PAYMENTS_POLICY")
        pol = await ctx.call_and_consume("policy-agent", "get_policy", topic="payments")
        primary_issue = "duplicate_charge"
        case_status = "action_required"
        confidence = 0.96
        causes = [{"cause_code": "DUPLICATE_PAYMENT_CAPTURE", "rank": 1}]
        parties = [{"party_type": "payment_provider", "party_id": None}]
        refund_lines = [
            {
                "reason_code": "DUPLICATE_CAPTURE_REFUND",
                "amount_brl": _round2(float(dp.get("payment_value", 0.0))),
                "entity_id": dp.get("payment_reference") or order_id,
            }
            for dp in duplicate_payments
        ]
        recommended_refund_brl = _round2(sum(line["amount_brl"] for line in refund_lines))
        actions = ["REFUND_DUPLICATE_CAPTURE"]
        ctx.trace.emit(
            case_id=cid,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code="DUPLICATE_CHARGE",
            evidence_refs=[pol["evidence_ref"]],
        )
        ctx.handoff("policy-agent", "POLICY_APPLIED")

    elif items_list and captured_total > items_total + 0.01:
        ctx.assign("policy-agent", "APPLY_PAYMENTS_POLICY")
        pol = await ctx.call_and_consume("policy-agent", "get_policy", topic="payments")
        diff = _round2(captured_total - items_total)
        primary_issue = "payment_mismatch"
        case_status = "action_required"
        confidence = 0.94
        causes = [{"cause_code": "PAYMENT_OVERCHARGE", "rank": 1}]
        parties = [{"party_type": "payment_provider", "party_id": None}]
        recommended_refund_brl = diff
        refund_lines = [
            {
                "reason_code": "OVERCHARGE_DIFFERENCE_REFUND",
                "amount_brl": diff,
                "entity_id": order_id,
            }
        ]
        actions = ["REFUND_OVERCHARGE_DIFFERENCE"]
        ctx.trace.emit(
            case_id=cid,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code="PAYMENT_MISMATCH",
            evidence_refs=[pol["evidence_ref"]],
        )
        ctx.handoff("policy-agent", "POLICY_APPLIED")

    elif len(captured_payments) > 1 and items_list and abs(captured_total - items_total) <= 0.01:
        ctx.assign("policy-agent", "APPLY_PAYMENTS_POLICY")
        pol = await ctx.call_and_consume("policy-agent", "get_policy", topic="payments")
        primary_issue = "valid_split_payment"
        case_status = "no_action"
        confidence = 0.95
        causes = [{"cause_code": "VALID_SPLIT_PAYMENT", "rank": 1}]
        parties = [{"party_type": "customer", "party_id": order_data.get("customer_id")}]
        recommended_refund_brl = 0.0
        refund_lines = []
        actions = ["EXPLAIN_SPLIT_PAYMENT"]
        ctx.trace.emit(
            case_id=cid,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code="VALID_SPLIT_PAYMENT",
            evidence_refs=[pol["evidence_ref"]],
        )
        ctx.handoff("policy-agent", "POLICY_APPLIED")

    # Priority 4: Delivery checks (late_delivery_seller, late_delivery_logistics, unsupported_claim)
    elif ship_found or order_status == "delivered":
        ctx.assign("policy-agent", "APPLY_LATE_DELIVERY_POLICY")
        pol = await ctx.call_and_consume("policy-agent", "get_policy", topic="late_delivery")

        # Authoritative delivery date: shipment.delivered_at if ship_found, else order
        delivered_date = _parse_date(ship_data.get("delivered_at")) if ship_found else _parse_date(
            order_data.get("order_delivered_customer_date")
        )
        estimated_date = _parse_date(order_data.get("order_estimated_delivery_date")) or (
            _parse_date(ship_data.get("estimated_delivery_date")) if ship_found else None
        )

        if delivered_date and estimated_date and delivered_date > estimated_date:
            handed_str = (
                ship_data.get("handed_to_carrier_at")
                if ship_found
                else order_data.get("order_delivered_carrier_date")
            )
            handed_dt = _parse_dt(handed_str)
            limit_dts = [
                _parse_dt(it.get("shipping_limit_date"))
                for it in items_list
                if it.get("shipping_limit_date")
            ]
            latest_limit = (
                max(limit_dts)
                if limit_dts
                else _parse_dt(ship_data.get("shipping_limit_date"))
            )

            if handed_dt and latest_limit and handed_dt > latest_limit:
                primary_issue = "late_delivery_seller"
                causes = [{"cause_code": "SELLER_LATE_HANDOVER", "rank": 1}]
                parties = [{"party_type": "seller", "party_id": seller_id}]
            else:
                primary_issue = "late_delivery_logistics"
                causes = [{"cause_code": "LOGISTICS_CARRIER_DELAY", "rank": 1}]
                parties = [{"party_type": "logistics_provider", "party_id": carrier_id}]

            case_status = "action_required"
            confidence = 0.94
            recommended_refund_brl = freight_total
            refund_lines = [
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": freight_total,
                    "entity_id": order_id,
                }
            ]
            actions = ["REFUND_FREIGHT"]
        else:
            # Delivered on time (or not late) despite customer complaint -> unsupported_claim
            primary_issue = "unsupported_claim"
            case_status = "no_action"
            confidence = 0.9
            causes = [{"cause_code": "CLAIM_CONTRADICTED_BY_EVIDENCE", "rank": 1}]
            parties = [{"party_type": "customer", "party_id": order_data.get("customer_id")}]
            recommended_refund_brl = 0.0
            refund_lines = []
            actions = ["CLOSE_UNSUPPORTED_CLAIM"]

        ctx.trace.emit(
            case_id=cid,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=primary_issue.upper(),
            evidence_refs=[pol["evidence_ref"]],
        )
        ctx.handoff("policy-agent", "POLICY_APPLIED")

    else:
        # Fallback if none of the above matched
        if intent in ("duplicate_or_split", "payment_mismatch"):
            primary_issue = "unsupported_claim"
            case_status = "no_action"
            confidence = 0.8
            causes = [{"cause_code": "PAYMENT_MATCHES_ORDER_TOTAL", "rank": 1}]
            parties = [{"party_type": "customer", "party_id": order_data.get("customer_id")}]
            actions = ["CLOSE_UNSUPPORTED_CLAIM"]
        else:
            primary_issue = "insufficient_evidence"
            case_status = "needs_investigation"
            confidence = 0.3
            causes = [{"cause_code": "INSUFFICIENT_DOMAIN_EVIDENCE", "rank": 1}]
            parties = [{"party_type": "unknown", "party_id": None}]
            actions = ["ESCALATE_TO_MANUAL_REVIEW"]

    output: dict[str, Any] = {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": cid,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": confidence,
        },
        "affected_entities": {
            "order_ids": _unique_list(list(known_entities["order_ids"])),
            "item_ids": _unique_list(list(known_entities["item_ids"])),
            "seller_ids": _unique_list(list(known_entities["seller_ids"])),
            "payment_references": _unique_list(list(known_entities["payment_references"])),
            "shipment_ids": _unique_list(list(known_entities["shipment_ids"])),
        },
        "root_cause_analysis": {
            "ranked_causes": causes,
            "responsible_parties": parties,
        },
        "evidence_refs": _unique_list(ctx.used_refs, 30),
        "data_conflicts": data_conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _round2(recommended_refund_brl),
            "refund_lines": refund_lines,
        },
        "resolution_actions": actions,
    }

    return _verify_and_finalize(ctx, output, known_entities)
