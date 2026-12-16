"""Cynbit Streamlit demo: rent-payment suggestions only.

Reuses ``reconcile.py`` unchanged. Uploaded transactions are ranked against a
synthetic tenant roster/history. Nothing is posted to a ledger and nothing is
updated in the engine state from uploaded rows; a human decision is recorded
in the Streamlit session only.
"""

import csv
import hashlib
import io
import random
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import reconcile as engine

try:
    import streamlit as st
except ImportError:  # logic stays importable and testable without Streamlit
    st = None

TEMPLATE_COLUMNS = [
    "date",
    "amount_inr",
    "payer_name",
    "payer_vpa",
    "narration_note",
    "bank_reference",
]
REQUIRED_COLUMNS = ["date", "amount_inr"]

FEATURE_LABELS = {
    "name_sim": "Payer name similarity to the tenant name",
    "learned_payer_sim": "Similarity to payer names seen earlier for this tenant",
    "known_vpa": "Payer VPA matches earlier payments for this tenant",
    "unit_in_note": "Unit/flat hint found in the narration note",
    "exact_due": "Amount equals the monthly rent due",
    "due_plus_utilities": "Amount is rent plus up to Rs 1,000 (possible utilities)",
    "part_of_due": "Amount is below the monthly rent due (part payment)",
    "already_settled": "Tenant already settled for that month in demo history",
    "days_from_due": "Distance from the rent due day (higher = farther from due day)",
}


def _clean(value):
    return "" if value is None else str(value).strip()


def _parse_amount(raw):
    value = float(_clean(raw).replace(",", "").replace("₹", "").strip())
    if value <= 0:
        raise ValueError("amount must be positive")
    if not value.is_integer():
        raise ValueError(
            "amount_inr must be a whole number of rupees; "
            f"fractional amount {value} is not supported"
        )
    return int(value)


def load_transactions(text):
    """Parse CSV text into (valid_rows, problems).

    Rows failing date/amount validation are reported in ``problems`` (kept
    visible in the UI), never silently discarded. Optional columns —
    payer_name, payer_vpa, narration_note, bank_reference — may be blank.
    """
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValueError("CSV has no header row.")
    fields = [_clean(f) for f in reader.fieldnames]
    missing = [c for c in REQUIRED_COLUMNS if c not in fields]
    if missing:
        raise ValueError(
            "Missing required column(s): " + ", ".join(missing)
            + ". Expected columns: " + ", ".join(TEMPLATE_COLUMNS)
        )

    rows, problems = [], []
    for row_number, raw in enumerate(reader, start=2):
        if raw is None or all(_clean(v) == "" for v in raw.values()):
            continue
        get = lambda col: _clean(raw.get(col))  # noqa: E731
        try:
            parsed_date = datetime.strptime(get("date"), "%Y-%m-%d").date()
            amount = _parse_amount(get("amount_inr"))
        except (ValueError, TypeError) as exc:
            problems.append({"row": row_number, "error": str(exc), "raw": dict(raw)})
            continue
        rows.append(
            {
                "row_number": row_number,
                "date": parsed_date.isoformat(),
                "amount_inr": amount,
                "payer_name": get("payer_name"),
                "payer_vpa": get("payer_vpa").lower(),
                "narration_note": get("narration_note"),
                "bank_reference": get("bank_reference"),
            }
        )
    return rows, problems


def to_engine_txn(row):
    """Convert one CSV row to the dict shape reconcile.py already expects."""
    def safe(value):
        return _clean(value).replace("/", " ")

    ref = safe(row["bank_reference"]) or "NOREF"
    narration = "UPI/CR/{}/{}/{}/{}".format(
        ref,
        safe(row["payer_name"]).upper(),
        safe(row["payer_vpa"]).lower(),
        safe(row["narration_note"]).upper(),
    )
    parsed_date = datetime.strptime(row["date"], "%Y-%m-%d").date()
    amount = row["amount_inr"]
    if isinstance(amount, float) and not amount.is_integer():
        raise ValueError(
            "amount_inr must be a whole number of rupees; "
            f"fractional amount {amount} is not supported"
        )
    return {
        "tid": None,
        "amount": int(amount),
        "day": parsed_date.day,
        "month": parsed_date.year * 100 + parsed_date.month,
        "narration": narration,
    }


def flag_duplicates(rows):
    """Return {row_number: [flags]} flagging suspicious duplicates for review.

    Nothing is removed: duplicate-looking rows stay in the review list.
    """
    flags = {row["row_number"]: [] for row in rows}

    by_ref = {}
    for row in rows:
        ref = row["bank_reference"].strip()
        if ref:
            by_ref.setdefault(ref, []).append(row["row_number"])
    for row in rows:
        ref = row["bank_reference"].strip()
        if ref and len(by_ref[ref]) > 1:
            others = [n for n in by_ref[ref] if n != row["row_number"]]
            flags[row["row_number"]].append(
                f"Same bank reference as row {others[0]} — possible duplicate. "
                "Verify before approving; row kept for review."
            )
        if not ref:
            flags[row["row_number"]].append(
                "No bank reference supplied — verify manually; "
                "not rejected automatically."
            )

    by_key = {}
    for row in rows:
        key = (
            row["date"],
            row["amount_inr"],
            row["payer_name"].strip().upper(),
            row["payer_vpa"].strip().lower(),
        )
        by_key.setdefault(key, []).append(row)
    for row in rows:
        key = (
            row["date"],
            row["amount_inr"],
            row["payer_name"].strip().upper(),
            row["payer_vpa"].strip().lower(),
        )
        group = by_key[key]
        if len(group) < 2:
            continue
        refs = {g["bank_reference"].strip() for g in group}
        if len(refs) == 1 and "" not in refs:
            continue  # identical reference already flagged above
        others = [g["row_number"] for g in group if g["row_number"] != row["row_number"]]
        flags[row["row_number"]].append(
            f"Duplicate-looking: same date, amount and payer as row {others[0]}, "
            "but bank reference differs or is missing — flagged for review, not discarded."
        )
    return flags


def assess_suggestion(top_score, runner_up_score):
    """Display-only wording. Thresholds are NOT auto-posting thresholds and
    the scores are uncalibrated pair scores, not probabilities."""
    if top_score < 0.10:
        return (
            "no_strong_candidate",
            "No strong candidate — top pair score is below 0.10. "
            "Treat as unknown payer / non-rent until a reviewer verifies.",
        )
    if top_score - runner_up_score < 0.05:
        return (
            "multiple_plausible",
            "Multiple plausible candidates — top scores are close. "
            "A reviewer must choose.",
        )
    if top_score < 0.5:
        return (
            "no_strong_candidate",
            "No strong candidate — top pair score is below 0.50. "
            "Treat as unknown payer / non-rent until a reviewer verifies.",
        )
    return (
        "clearer_top_candidate",
        "Top candidate is clearer than the runner-up, but still requires "
        "explicit manual approval.",
    )


def record_decision(decisions, key, action, tenant_id=None):
    """Record a human decision. Selecting a candidate is not approval:
    approval is a separate action and requires a selected tenant."""
    updated = dict(decisions)
    if action == "approve":
        if tenant_id is None:
            raise ValueError("Approval requires a selected candidate tenant.")
        updated[key] = {"action": "approved", "tenant_id": tenant_id}
    elif action == "reject":
        updated[key] = {"action": "not_rent_or_unidentified", "tenant_id": None}
    else:
        raise ValueError(f"Unknown action: {action}")
    return updated


def tenant_by_id(tenants, tenant_id):
    """Look a tenant up by its ``id`` field, never by list position.

    Decisions store ``selected_tenant["id"]``; retrieving via
    ``tenants[tenant_id]`` would silently break if the roster were ever
    filtered or reordered.
    """
    for tenant in tenants:
        if tenant["id"] == tenant_id:
            return tenant
    raise ValueError(f"Unknown tenant id: {tenant_id}")


@lru_cache(maxsize=1)
def get_demo_engine():
    """Synthetic roster/history built with the existing engine (seed 42)."""
    rng = random.Random(42)
    tenants = engine.make_tenants(rng)
    train_months = [engine.make_month(rng, tenants, m) for m in range(6)]
    model, state = engine.train(train_months, tenants)
    return model, state, tenants


def explain_candidate(txn, tenant, model, state):
    """Top positive/negative feature contributions for one pair.

    Contributions are coef * value from the existing logistic model; the
    intercept is not allocated to any feature.
    """
    values = engine.features(txn, tenant, state)
    contributions = [
        (FEATURE_LABELS[name], float(coef * value), float(value))
        for name, coef, value in zip(engine.FEATURES, model.coef_[0], values)
    ]
    positives = sorted([c for c in contributions if c[1] > 0], key=lambda c: -c[1])[:2]
    negatives = sorted([c for c in contributions if c[1] < 0], key=lambda c: c[1])[:1]
    return positives, negatives


def rank_row(row, model, state, tenants):
    txn = to_engine_txn(row)
    confidence, top = engine.rank(model, txn, tenants, state)
    top_score = top[0][1] if top else 0.0
    runner_up = top[1][1] if len(top) > 1 else 0.0
    status, status_text = assess_suggestion(top_score, runner_up)
    return {
        "txn": txn,
        "ranking_heuristic": confidence,
        "top": top,
        "margin": top_score - runner_up,
        "status": status,
        "status_text": status_text,
    }


def _payer_label(row):
    return row["payer_name"] or "(no payer name)"


def main():
    if st is None:
        raise RuntimeError("Streamlit is not installed. Run: pip install -r requirements.txt")
    st.set_page_config(page_title="Cynbit rent-match demo — suggestions only", layout="centered")
    st.title("Cynbit rent payment matching — suggestion demo")
    st.caption(
        "Synthetic demo data only. The app suggests Top-3 candidates for manual review. "
        "It never posts automatically and writes no ledger entries; a recorded decision "
        "exists only in this browser session. Scores are uncalibrated logistic-regression "
        "pair scores, not calibrated probabilities."
    )

    with st.expander("CSV format (one generic template)"):
        st.code(",".join(TEMPLATE_COLUMNS) + "\n2026-01-05,8000,Example Payer,example@ybl,rent A101,UTR123456")
        st.write(
            "Required: `date` (YYYY-MM-DD), `amount_inr`. Optional: `payer_name`, "
            "`payer_vpa`, `narration_note`, `bank_reference` — blank values are "
            "flagged for review, not rejected."
        )

    if st.button("Load bundled synthetic sample"):
        sample = Path(__file__).resolve().parent / "data" / "transactions_synthetic_sample.csv"
        st.session_state["demo_csv_text"] = sample.read_text(encoding="utf-8")
        st.session_state["demo_csv_name"] = sample.name

    uploaded = st.file_uploader("Upload transaction CSV", type=["csv"])
    if uploaded is not None:
        text = uploaded.getvalue().decode("utf-8-sig")
        source_name = uploaded.name
    elif st.session_state.get("demo_csv_text"):
        text = st.session_state["demo_csv_text"]
        source_name = st.session_state.get("demo_csv_name", "synthetic sample")
    else:
        st.info("Upload a CSV using the template above, or load the bundled synthetic sample.")
        return

    source_key = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    try:
        rows, problems = load_transactions(text)
    except ValueError as exc:
        st.error(str(exc))
        return

    if problems:
        st.warning("Some rows could not be read and were NOT discarded silently:")
        for problem in problems:
            st.write(f"- Row {problem['row']}: {problem['error']}")
    if not rows:
        st.info("No readable transactions in this file.")
        return

    st.write(f"**{len(rows)} transaction(s) from `{source_name}` — all require human review.**")
    with st.spinner("Preparing synthetic demo history (existing reconcile.py, seed 42)…"):
        model, state, tenants = get_demo_engine()

    flags = flag_duplicates(rows)
    decisions = st.session_state.setdefault("decisions", {})

    for row in rows:
        key = f"{source_key}-row{row['row_number']}"
        result = rank_row(row, model, state, tenants)
        with st.container(border=True):
            st.subheader(
                f"Row {row['row_number']} · {row['date']} · ₹{row['amount_inr']:,} · {_payer_label(row)}"
            )
            vpa = row["payer_vpa"] or "(missing VPA)"
            note = row["narration_note"] or "(no note)"
            ref = row["bank_reference"] or "(no bank reference)"
            st.caption(f"VPA: {vpa} · Note: {note} · Bank reference: {ref}")

            for flag in flags[row["row_number"]]:
                st.warning(flag)

            st.info(result["status_text"])
            st.write("**Top-3 suggestions (pair scores are uncalibrated, not probabilities)**")
            option_labels = ["None of these"]
            option_tenants = [None]
            for rank, (tenant, score) in enumerate(result["top"], start=1):
                positives, negatives = explain_candidate(result["txn"], tenant, model, state)
                st.write(
                    f"{rank}. **{tenant['unit']} — {tenant['name']}** · rent ₹{tenant['rent']:,} · "
                    f"pair score {score:.3f}"
                )
                for label, contrib, _value in positives:
                    st.write(f"   + {label} (contribution {contrib:+.2f})")
                for label, contrib, _value in negatives:
                    st.write(f"   − {label} (contribution {contrib:+.2f})")
                option_labels.append(f"{tenant['unit']} — {tenant['name']}")
                option_tenants.append(tenant)

            st.caption(
                f"Ranking heuristic from reconcile.py: p1²/(p1+p2) = "
                f"{result['ranking_heuristic']:.3f} (uncalibrated ordering aid). "
                f"Margin p1−p2 = {result['margin']:.3f} (shown separately; no calibrated "
                f"probability is displayed)."
            )

            selected_label = st.radio(
                "1) Select a candidate (selecting alone records nothing)",
                option_labels,
                key=f"sel-{key}",
            )
            selected_tenant = option_tenants[option_labels.index(selected_label)]
            confirmed = st.checkbox(
                "2) I have reviewed this transaction and its suggestions",
                key=f"confirm-{key}",
            )
            col_approve, col_reject = st.columns(2)
            approve_clicked = col_approve.button(
                "Approve selected candidate",
                key=f"approve-{key}",
                disabled=not (confirmed and selected_tenant is not None),
                type="primary",
            )
            reject_clicked = col_reject.button(
                "Mark not rent / cannot identify",
                key=f"reject-{key}",
                disabled=not confirmed,
            )
            if approve_clicked:
                decisions = record_decision(decisions, key, "approve", selected_tenant["id"])
                st.session_state["decisions"] = decisions
                st.success(
                    "Approval recorded in this session only. No ledger entry was written "
                    "and nothing was auto-posted."
                )
            if reject_clicked:
                decisions = record_decision(decisions, key, "reject")
                st.session_state["decisions"] = decisions
                st.success("Recorded in this session only; no ledger entry was written.")

            recorded = decisions.get(key)
            if recorded:
                if recorded["action"] == "approved":
                    t = tenant_by_id(tenants, recorded["tenant_id"])
                    st.caption(
                        f"Recorded decision: Approved → {t['unit']} {t['name']} "
                        "(session only, no ledger posting)."
                    )
                else:
                    st.caption("Recorded decision: Not rent / cannot identify (session only).")

    st.divider()
    st.caption(
        "Limitations: monthly rent only. Arrears, advances, split payments and multi-month "
        "payments are not handled. Balances are not updated from uploaded rows, so each row "
        "is scored against the opening monthly rent. Demo tenants/history are synthetic "
        "(seed 42). Offline experiments in reconcile.py/result.txt simulate auto-posting "
        "on synthetic data; this demo never auto-posts."
    )


if __name__ == "__main__":
    main()
