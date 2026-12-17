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

# Confirmed public repository (published 17 Dec 2026). The hub's GitHub and
# README links derive from this single configuration value.
GITHUB_REPO_URL = "https://github.com/Yogesh-004/cynbit"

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


def _row_month(row):
    return int(row["date"].replace("-", "")[:6])


def _approved_tenant_id(rows_decisions_key, decisions):
    decision = decisions.get(rows_decisions_key)
    if decision and decision.get("action") == "approved" and decision.get("tenant_id") is not None:
        return decision["tenant_id"]
    return None


def session_paid_map(rows, decisions, source_key, upto=None):
    """{(tenant_id, YYYYMM): approved amount} derived from decisions + rows.

    Derived fresh on every rerun (never stored separately), so reruns are
    idempotent, changing a decision updates balances, and a new session
    starts from zero. Only rows present in ``rows`` (i.e. valid, readable
    transactions) can contribute; invalid rows are never in this list.
    """
    paid = {}
    for row in rows[:upto]:
        tenant_id = _approved_tenant_id(f"{source_key}-row{row['row_number']}", decisions)
        if tenant_id is None:
            continue
        key = (tenant_id, _row_month(row))
        paid[key] = paid.get(key, 0) + int(row["amount_inr"])
    return paid


def session_state_for_row(base_state, rows, decisions, source_key, current_index):
    """Copy of the trained engine state plus approved payments before
    ``current_index`` (file order), learned into the copy only.

    The cached trained state is never mutated. Selecting a candidate or an
    unapproved suggestion contributes nothing.
    """
    copied = engine.copy_state(base_state)
    for row in rows[:current_index]:
        tenant_id = _approved_tenant_id(f"{source_key}-row{row['row_number']}", decisions)
        if tenant_id is not None:
            copied.learn(to_engine_txn(row), tenant_id)
    return copied


def session_summary(rows, decisions, source_key, tenants):
    """Approved/pending/review counts and per-tenant remaining status.

    Remaining = opening monthly rent minus session-approved payments for
    that rent period. Amounts above/below the opening rent are reported
    as totals only — no part-payment, advance or arrears allocation is
    assumed.
    """
    flags = flag_duplicates(rows)
    approved = []
    paid_map = {}
    pending = 0
    review = 0
    for row in rows:
        key = f"{source_key}-row{row['row_number']}"
        tenant_id = _approved_tenant_id(key, decisions)
        if tenant_id is not None:
            tenant = tenant_by_id(tenants, tenant_id)
            month_key = (tenant_id, _row_month(row))
            paid_map[month_key] = paid_map.get(month_key, 0) + int(row["amount_inr"])
            approved.append(
                {
                    "row_number": row["row_number"],
                    "tenant_id": tenant_id,
                    "unit": tenant["unit"],
                    "name": tenant["name"],
                    "amount": int(row["amount_inr"]),
                    "month": row["date"][:7],
                    "opening_rent": tenant["rent"],
                    "session_paid_after": paid_map[month_key],
                    "remaining_after": max(0, tenant["rent"] - paid_map[month_key]),
                }
            )
        elif key not in decisions:
            pending += 1
            if flags[row["row_number"]]:
                review += 1
    tenants_paid = []
    for (tenant_id, month), paid in sorted(paid_map.items()):
        tenant = tenant_by_id(tenants, tenant_id)
        tenants_paid.append(
            {
                "tenant_id": tenant_id,
                "unit": tenant["unit"],
                "name": tenant["name"],
                "month": f"{month // 100:04d}-{month % 100:02d}",
                "opening_rent": tenant["rent"],
                "session_paid": paid,
                "remaining": max(0, tenant["rent"] - paid),
                "excess": max(0, paid - tenant["rent"]),
            }
        )
    return {
        "approved": approved,
        "paid_map": paid_map,
        "tenants_paid": tenants_paid,
        "pending": pending,
        "review": review,
        "decided": len(rows) - pending,
    }


REPORT_COLUMNS = [
    "row_number",
    "date",
    "amount_inr",
    "payer_name",
    "payer_vpa",
    "narration_note",
    "bank_reference",
    "status",
    "selected_tenant_id",
    "selected_tenant_unit",
    "selected_tenant_name",
    "opening_monthly_rent_inr",
    "session_approved_total_inr",
    "remaining_rent_inr",
    "excess_inr",
    "top_suggested_tenant_id",
    "top_suggested_unit",
    "top_suggested_name",
    "top_pair_score",
    "ranking_margin",
    "ranking_heuristic",
    "match_status",
    "strongest_evidence",
    "selected_evidence",
    "duplicate_or_validation_warnings",
]


def report_summary(rows, problems, decisions, source_key):
    """Counts for the closeout panel, derived from current decisions."""
    approved = flagged = 0
    for row in rows:
        decision = decisions.get(f"{source_key}-row{row['row_number']}")
        if decision and decision.get("action") == "approved":
            approved += 1
        elif decision:
            flagged += 1
    return {
        "approved": approved,
        "flagged": flagged,
        "pending": len(rows) - approved - flagged,
        "invalid": len(problems),
    }


def build_report_csv(rows, problems, decisions, source_key, tenants, rankings=None, warnings_by_row=None):
    """Deterministic CSV of the current session for download.

    Balances are derived from the current decisions on every call, so
    approval, flagging and reassignment are reflected immediately.
    Missing information stays blank — nothing is invented. This is a
    session snapshot, not a persistent accounting record.
    """
    rankings = rankings or {}
    if warnings_by_row is None:
        warnings_by_row = flag_duplicates(rows)
    paid_map = session_paid_map(rows, decisions, source_key)

    records = []
    for row in rows:
        decision = decisions.get(f"{source_key}-row{row['row_number']}")
        if decision and decision.get("action") == "approved":
            status = "approved"
            selected = tenant_by_id(tenants, decision["tenant_id"])
        elif decision:
            status = "flagged"
            selected = None
        else:
            status = "pending"
            selected = None
        if selected is not None:
            opening = selected["rent"]
            total = paid_map.get((selected["id"], _row_month(row)), 0)
            remaining = max(0, opening - total)
            excess = max(0, total - opening)
        else:
            opening = total = remaining = excess = ""
        top = rankings.get(row["row_number"], {})
        records.append(
            (
                row["row_number"],
                {
                    "row_number": row["row_number"],
                    "date": row["date"],
                    "amount_inr": row["amount_inr"],
                    "payer_name": row["payer_name"],
                    "payer_vpa": row["payer_vpa"],
                    "narration_note": row["narration_note"],
                    "bank_reference": row["bank_reference"],
                    "status": status,
                    "selected_tenant_id": selected["id"] if selected else "",
                    "selected_tenant_unit": selected["unit"] if selected else "",
                    "selected_tenant_name": selected["name"] if selected else "",
                    "opening_monthly_rent_inr": opening,
                    "session_approved_total_inr": total,
                    "remaining_rent_inr": remaining,
                    "excess_inr": excess,
                    "top_suggested_tenant_id": top.get("top_tenant_id", ""),
                    "top_suggested_unit": top.get("top_unit", ""),
                    "top_suggested_name": top.get("top_name", ""),
                    "top_pair_score": top.get("top_pair_score", ""),
                    "ranking_margin": top.get("ranking_margin", ""),
                    "ranking_heuristic": top.get("ranking_heuristic", ""),
                    "match_status": top.get("match_status", ""),
                    "strongest_evidence": top.get("strongest_evidence", ""),
                    "selected_evidence": top.get("selected_evidence", ""),
                    "duplicate_or_validation_warnings": "; ".join(
                        warnings_by_row.get(row["row_number"], [])
                    ),
                },
            )
        )
    for problem in problems:
        raw = problem.get("raw", {}) or {}
        records.append(
            (
                problem["row"],
                {
                    "row_number": problem["row"],
                    "date": raw.get("date", "") or "",
                    "amount_inr": raw.get("amount_inr", "") or "",
                    "payer_name": raw.get("payer_name", "") or "",
                    "payer_vpa": raw.get("payer_vpa", "") or "",
                    "narration_note": raw.get("narration_note", "") or "",
                    "bank_reference": raw.get("bank_reference", "") or "",
                    "status": "invalid",
                    "selected_tenant_id": "",
                    "selected_tenant_unit": "",
                    "selected_tenant_name": "",
                    "opening_monthly_rent_inr": "",
                    "session_approved_total_inr": "",
                    "remaining_rent_inr": "",
                    "excess_inr": "",
                    "top_suggested_tenant_id": "",
                    "top_suggested_unit": "",
                    "top_suggested_name": "",
                    "top_pair_score": "",
                    "ranking_margin": "",
                    "ranking_heuristic": "",
                    "match_status": "",
                    "strongest_evidence": "",
                    "selected_evidence": "",
                    "duplicate_or_validation_warnings": problem["error"],
                },
            )
        )

    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=REPORT_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for _row_number, record in sorted(records, key=lambda item: item[0]):
        writer.writerow(record)
    return out.getvalue()


ASSESSMENT_DOCUMENTS = {
    "opportunity": "docs/opportunity_report.md",
    "technical": "docs/technical_approach.md",
}


def _repo_path(relative_path):
    return Path(__file__).resolve().parent / relative_path


def load_assessment_document(name):
    """Exact repository text of an assessment report (never rewritten here)."""
    return _repo_path(ASSESSMENT_DOCUMENTS[name]).read_text(encoding="utf-8")


def assessment_file_bytes(relative_path):
    """Exact repository bytes for downloads (reports and CSV templates)."""
    return _repo_path(relative_path).read_bytes()


def github_repo_url():
    """Configured public repository URL, or '' until publication."""
    return GITHUB_REPO_URL.strip()


def github_readme_url():
    base = github_repo_url()
    return f"{base}/blob/main/README.md" if base else ""


def _switch_workspace(view):
    # on_click callbacks run before the rerun, so setting the sidebar
    # radio's key here is legal (direct assignment after instantiation is not).
    st.session_state["nav_view"] = view


def _store_selection(widget_key, store_key):
    st.session_state.setdefault("selections", {})[store_key] = st.session_state.get(widget_key)


def _store_confirm(widget_key, store_key):
    st.session_state.setdefault("confirms", {})[store_key] = bool(st.session_state.get(widget_key))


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


def rank_row(row, model, state, tenants, session_state=None):
    txn = to_engine_txn(row)
    confidence, top = engine.rank(model, txn, tenants, session_state if session_state is not None else state)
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


_CSS = """
<style>
:root{
  --ink:#F5F7FA; --ink2:#C7D0DC; --muted:#8D99A9; --border:rgba(255,255,255,0.09);
  --bg:#0B0E14; --surface:#121826; --accent:#2DD4BF; --accent2:#38BDF8;
  --green-bg:rgba(52,211,153,0.14); --green-tx:#6EE7B7;
  --amber-bg:rgba(251,191,36,0.13); --amber-tx:#FCD34D;
  --red-bg:rgba(248,113,113,0.13); --red-tx:#FCA5A5;
  --blue-bg:rgba(56,189,248,0.13); --blue-tx:#7DD3FC;
}
html,body,[class*="css"]{font-family:"Geist Sans","SF Pro Display","Segoe UI",system-ui,sans-serif;}
.stApp{
  background:
    radial-gradient(900px 520px at 88% -10%, rgba(45,212,191,0.13), transparent 60%),
    radial-gradient(760px 460px at -12% 8%, rgba(56,189,248,0.10), transparent 55%),
    var(--bg);
  color:var(--ink2);
}
section[data-testid="stSidebar"]{background:rgba(10,13,20,0.94);border-right:1px solid var(--border);color:var(--ink2);min-width:288px;max-width:324px;}
section[data-testid="stSidebar"] p,section[data-testid="stSidebar"] li,section[data-testid="stSidebar"] [data-testid="stMarkdownContainer"]{color:var(--ink2);}
section[data-testid="stSidebar"] [data-testid="stCaptionContainer"],section[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p{color:var(--muted) !important;}
.block-container{max-width:1320px !important;padding:2rem 2.5rem 3rem !important;}
[data-testid="stHeader"]{background:transparent !important;}
h1{font-size:clamp(1.7rem,2.3vw,2rem) !important;line-height:1.15 !important;letter-spacing:-0.03em !important;color:var(--ink) !important;font-weight:800 !important;max-width:640px;}
h2{color:var(--ink) !important;letter-spacing:-0.02em !important;}
[data-testid="stVerticalBlockBorderWrapper"]{
  border:1px solid var(--border);border-radius:16px;
  background:linear-gradient(180deg, rgba(255,255,255,0.045), rgba(255,255,255,0.018));
  box-shadow:0 14px 36px rgba(0,0,0,0.38), inset 0 1px 0 rgba(255,255,255,0.06);
  transition:border-color .25s cubic-bezier(.32,.72,0,1), transform .25s cubic-bezier(.32,.72,0,1);
}
[data-testid="stVerticalBlockBorderWrapper"]:hover{border-color:rgba(45,212,191,0.38);}
.stButton>button{
  min-height:48px;border-radius:10px;font-weight:650;font-size:14px;
  transition:transform .18s cubic-bezier(.32,.72,0,1), filter .18s ease, background .18s ease;
}
.stButton>button:hover{transform:translateY(-1px);}
.stButton>button:active{transform:scale(0.98);}
.stButton>button[kind="primary"]{background:linear-gradient(135deg,#2DD4BF,#38BDF8);border-color:transparent;color:#03202B;}
.stButton>button[kind="primary"]:hover{background:linear-gradient(135deg,#5EEAD4,#7DD3FC);color:#03202B;}
.stButton>button[kind="primary"]:disabled{color:#03202B !important;opacity:0.55;}
.stButton>button[kind="secondary"]{background:rgba(255,255,255,0.06);border:1px solid rgba(255,255,255,0.13);color:var(--ink);}
.stButton>button[kind="secondary"]:hover{background:rgba(255,255,255,0.10);color:var(--ink);}
button:focus-visible, a:focus-visible, [tabindex]:focus-visible{outline:3px solid var(--accent) !important;outline-offset:2px;}
[data-testid="stCaptionContainer"]{font-variant-numeric:tabular-nums;color:var(--muted) !important;}
[data-testid="stCaptionContainer"] p{color:var(--muted) !important;}
.logo{display:inline-flex;align-items:center;justify-content:center;width:38px;height:38px;border-radius:10px;background:linear-gradient(135deg,#2DD4BF,#38BDF8);color:#03202B;font-weight:800;font-size:19px;margin-bottom:8px;box-shadow:0 8px 22px rgba(45,212,191,0.35);}
.brand{font-size:21px;font-weight:750;letter-spacing:-0.02em;color:var(--ink);line-height:1.15;}
.brand-sub{font-size:13px;color:var(--muted);margin-top:2px;}
.sstep{display:flex;gap:10px;align-items:center;margin:11px 0;font-size:13.5px;color:var(--ink2);white-space:nowrap;}
.snum{flex:none;display:inline-flex;align-items:center;justify-content:center;width:23px;height:23px;border-radius:999px;border:1px solid rgba(45,212,191,0.55);color:var(--accent);font-size:11px;font-weight:700;}
.sidepanel{border:1px solid var(--border);background:rgba(255,255,255,0.04);border-radius:12px;padding:12px 14px;margin:14px 0;font-size:13px;line-height:1.6;color:var(--ink2);}
.sidepanel b{color:var(--ink);}
.eyebrow{display:inline-block;padding:5px 12px;border-radius:999px;border:1px solid rgba(45,212,191,0.4);background:rgba(45,212,191,0.10);color:#5EEAD4;font-size:11px;font-weight:700;letter-spacing:0.14em;margin-bottom:14px;}
.flow{display:flex;gap:8px;flex-wrap:wrap;margin:18px 0 4px;}
.fstep{flex:1 1 150px;border:1px solid var(--border);border-radius:12px;padding:10px 12px;background:rgba(255,255,255,0.035);font-size:12.5px;color:var(--muted);line-height:1.45;}
.fstep b{display:block;color:var(--ink);font-size:13px;margin-bottom:2px;}
.fstep.done{border-color:rgba(45,212,191,0.45);}
.fstep.done b{color:#5EEAD4;}
.pill{display:inline-block;padding:3px 11px;border-radius:999px;font-size:12px;font-weight:650;letter-spacing:0.01em;white-space:nowrap;border:1px solid transparent;}
.pill-ok{background:var(--green-bg);color:var(--green-tx);border-color:rgba(52,211,153,0.35);}
.pill-warn{background:var(--amber-bg);color:var(--amber-tx);border-color:rgba(251,191,36,0.35);}
.pill-bad{background:var(--red-bg);color:var(--red-tx);border-color:rgba(248,113,113,0.35);}
.pill-info{background:var(--blue-bg);color:var(--blue-tx);border-color:rgba(56,189,248,0.35);}
.scorebar{height:6px;background:rgba(255,255,255,0.10);border-radius:3px;overflow:hidden;margin:5px 0 3px;max-width:360px;}
.scorebar>div{height:100%;background:linear-gradient(90deg,#2DD4BF,#38BDF8);}
.scorebar.ok>div{background:#34D399;}
.scorebar.warn>div{background:#FBBF24;}
.scorebar.bad>div{background:#F87171;}
.flagline{border-left:3px solid #FBBF24;background:rgba(251,191,36,0.08);padding:8px 11px;border-radius:0 8px 8px 0;font-size:13px;line-height:1.5;margin:7px 0;color:#FCE9B8;}
.strip{border:1px solid var(--border);background:rgba(255,255,255,0.04);border-radius:12px;padding:11px 15px;font-size:13px;color:var(--ink2);margin:12px 0 16px;}
.strip b{color:var(--ink);}
.num{font-variant-numeric:tabular-nums;}
.detail-h{font-size:14px;font-weight:700;color:var(--ink);margin-bottom:4px;}
.txnbox{border:1px solid rgba(255,255,255,0.10);background:rgba(0,0,0,0.32);border-radius:10px;padding:10px 12px;margin:8px 0;}
.txnbox .lbl{font-size:11px;font-weight:700;letter-spacing:0.12em;color:var(--muted);margin-bottom:4px;}
.mono{font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;font-size:12px;line-height:1.55;color:#A5BDD4;word-break:break-all;}
.cbar{height:6px;background:rgba(255,255,255,0.09);border-radius:3px;overflow:hidden;width:170px;max-width:100%;margin:2px 0 8px;}
.cbar>div{height:100%;}
.cbar .pos{background:#2DD4BF;} .cbar .neg{background:#F87171;}
.bound{font-size:13px;line-height:1.65;color:var(--ink2);}
.bound h4{margin:0 0 6px;font-size:13px;color:var(--ink);letter-spacing:0.01em;}
.bound ul{margin:0;padding-left:17px;}
.bound table{border-collapse:collapse;font-size:12.5px;width:100%;}
.bound td,.bound th{padding:3px 6px 3px 0;text-align:left;color:var(--ink2);}
.bound th{color:var(--muted);font-weight:600;}
.deliv-num{font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;font-size:12px;font-weight:700;letter-spacing:0.18em;color:var(--accent);}
.deliv-title{font-size:19px;font-weight:750;letter-spacing:-0.02em;color:var(--ink);margin:6px 0 8px;line-height:1.25;}
.deliv-desc{font-size:13px;line-height:1.65;color:var(--ink2);min-height:88px;}
.hero-img{border-radius:16px;border:1px solid var(--border);box-shadow:0 18px 44px rgba(0,0,0,0.45);}
@media (prefers-reduced-motion: reduce){*{transition:none !important;animation:none !important;}}
@media (max-width:900px){
  .block-container{padding:1.25rem 1rem 2.5rem !important;}
  section[data-testid="stSidebar"]{min-width:240px;max-width:280px;}
  h1{font-size:2rem !important;}
}
</style>
"""

STATUS_META = {
    "clearer_top_candidate": ("Top candidate clearer", "pill-ok", "ok"),
    "multiple_plausible": ("Uncertain — close scores", "pill-warn", "warn"),
    "no_strong_candidate": ("No strong candidate", "pill-bad", "bad"),
}

_HERO_SVG = """
<svg viewBox="0 0 520 340" width="100%" role="img" aria-label="Isometric apartment building linked to a payment card and verification nodes" style="display:block;border-radius:16px;border:1px solid rgba(255,255,255,0.09);background:radial-gradient(420px 240px at 70% 20%, rgba(45,212,191,0.18), transparent 60%), #0D121E;">
  <defs><linearGradient id="g1" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2DD4BF"/><stop offset="1" stop-color="#38BDF8"/></linearGradient></defs>
  <polygon points="260,300 430,262 430,292 260,330" fill="#131B2A"/>
  <polygon points="90,262 260,300 260,330 90,292" fill="#0E141F"/>
  <polygon points="150,262 260,224 370,262 260,300" fill="#182238"/>
  <polygon points="205,262 205,150 320,112 320,224" fill="#2B3C5E"/>
  <polygon points="320,224 320,112 375,132 375,244" fill="#1E2C48"/>
  <polygon points="205,150 320,112 375,132 260,170" fill="#3D5480"/>
  <g fill="#2DD4BF">
    <rect x="228" y="178" width="15" height="11"/><rect x="258" y="168" width="15" height="11"/>
    <rect x="228" y="204" width="15" height="11"/><rect x="288" y="158" width="15" height="11"/>
    <rect x="232" y="230" width="15" height="11"/>
  </g>
  <g fill="#7DD3FC"><rect x="338" y="160" width="13" height="10"/><rect x="338" y="184" width="13" height="10"/><rect x="338" y="208" width="13" height="10"/></g>
  <rect x="252" y="236" width="17" height="28" fill="#2DD4BF" opacity="0.85"/>
  <circle cx="118" cy="128" r="17" fill="none" stroke="#2DD4BF" stroke-width="2.5"/>
  <path d="M109 128 l7 7 l13 -14" fill="none" stroke="#2DD4BF" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="410" cy="96" r="15" fill="none" stroke="#38BDF8" stroke-width="2.5"/>
  <path d="M403 96 l6 6 l11 -12" fill="none" stroke="#38BDF8" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M135 128 C 180 140, 200 165, 222 190" fill="none" stroke="#2DD4BF" stroke-width="1.6" stroke-dasharray="5 5" opacity="0.8"/>
  <path d="M398 108 C 372 126, 360 142, 352 162" fill="none" stroke="#38BDF8" stroke-width="1.6" stroke-dasharray="5 5" opacity="0.8"/>
  <g transform="translate(356,232) skewY(-12)"><rect x="0" y="0" width="86" height="52" rx="7" fill="url(#g1)" opacity="0.92"/><rect x="10" y="10" width="26" height="6" rx="3" fill="#04202B" opacity="0.75"/><rect x="10" y="30" width="48" height="5" rx="2.5" fill="#04202B" opacity="0.55"/></g>
  <circle cx="120" cy="256" r="4" fill="#2DD4BF"/><circle cx="404" cy="250" r="4" fill="#38BDF8"/>
</svg>
"""


def _inject_styles():
    st.markdown(_CSS, unsafe_allow_html=True)


def _pill(text, cls):
    import html as _html

    return f'<span class="pill {cls}">{_html.escape(str(text))}</span>'


def _score_bar(score, tone):
    pct = max(0.0, min(100.0, score * 100))
    return (
        f'<div class="scorebar {tone}" role="img" aria-label="Pair score {score:.3f}">'
        f'<div style="width:{pct:.1f}%"></div></div>'
    )


def _esc(text):
    import html as _html

    return _html.escape(str(text))


def _peek_overview():
    """Counts from the last loaded CSV text in this session (no model work)."""
    text = st.session_state.get("last_csv_text") or st.session_state.get("demo_csv_text")
    if not text:
        return None
    try:
        rows, problems = load_transactions(text)
    except ValueError:
        return None
    flagged = sum(1 for v in flag_duplicates(rows).values() if v)
    return {"rows": len(rows), "problems": len(problems), "flagged": flagged}


def _render_sidebar(overview):
    with st.sidebar:
        st.markdown('<div class="logo">C</div>', unsafe_allow_html=True)
        st.markdown('<div class="brand">Cynbit</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="brand-sub">TenantEase — rent reconciliation</div>',
            unsafe_allow_html=True,
        )
        st.markdown(_pill("Synthetic demo · suggestions only", "pill-info"), unsafe_allow_html=True)
        view = st.radio(
            "Workspace",
            ["Reconciliation", "Assessment Hub"],
            key="nav_view",
        )
        if view == "Assessment Hub":
            current_page = st.session_state.get("hub_page", "landing")
            hub_nav = [
                ("landing", "Overview"),
                ("opportunity", "01 · Opportunity Report"),
                ("poc", "02 · Proof of Concept"),
                ("technical", "03 · Technical Approach"),
                ("github", "04 · GitHub Repository"),
            ]
            for page_id, label in hub_nav:
                prefix = "▸ " if page_id == current_page else ""
                st.button(
                    f"{prefix}{label}",
                    key=f"hubnav-{page_id}",
                    use_container_width=True,
                    on_click=_switch_hub_page,
                    args=(page_id,),
                )
            st.caption(
                "Reports below are the repository originals — synthetic demo, no private data."
            )
            return
        loaded = overview is not None
        steps = [
            ("Upload transactions", loaded),
            ("Validate CSV", loaded),
            ("Review Top-3 matches", loaded),
            ("Approve or flag", False),
        ]
        html_steps = "".join(
            f'<div class="sstep"><span class="snum">{i}</span><span>{"<b>" + _esc(label) + "</b>" if done else _esc(label)}</span></div>'
            for i, (label, done) in enumerate(steps, start=1)
        )
        st.markdown(html_steps, unsafe_allow_html=True)
        decisions = {}
        if "decisions" in st.session_state:
            decisions = st.session_state["decisions"]
        approved = sum(1 for v in decisions.values() if v.get("action") == "approved")
        flagged_n = sum(1 for v in decisions.values() if v.get("action") != "approved")
        st.markdown(
            '<div class="sidepanel"><b>Session decisions</b><br>'
            f"Approved: <b>{approved}</b> &middot; Flagged: <b>{flagged_n}</b><br>"
            "Session only — never posted, never saved.</div>",
            unsafe_allow_html=True,
        )
        st.caption(
            "Scores are uncalibrated pair scores, not probabilities. "
            "Monthly rent only; synthetic tenants (seed 42)."
        )


def _render_hero(overview):
    import html as _html

    left, right = st.columns([1.45, 0.9], gap="large")
    with left:
        st.markdown(
            '<span class="eyebrow">CYNBIT · TENANTEASE</span> '
            + _pill("Synthetic demo", "pill-info"),
            unsafe_allow_html=True,
        )
        st.title("Rent payments, matched with evidence.")
        st.write(
            "AI-assisted rent-payment reconciliation with human approval. Upload bank/UPI "
            "credits, inspect ranked tenant suggestions and the evidence behind them, then "
            "approve or flag each transaction yourself — nothing posts automatically."
        )
        if st.button("Load synthetic sample →", type="primary"):
            sample = Path(__file__).resolve().parent / "data" / "transactions_synthetic_sample.csv"
            st.session_state["demo_csv_text"] = sample.read_text(encoding="utf-8")
            st.session_state["demo_csv_name"] = sample.name
            st.session_state["last_csv_text"] = st.session_state["demo_csv_text"]
            st.rerun()
        if overview:
            st.caption(
                f"Loaded: {overview['rows']} transaction(s) · {overview['flagged']} flagged · "
                f"{overview['problems']} unreadable. Next: review the queue below."
            )
        else:
            st.caption("Next: load the synthetic sample, or upload your own CSV below.")
        loaded = overview is not None
        steps = [
            ("Upload CSV", "Bank/UPI credits file" if loaded else "Start here"),
            ("Validate", "Whole-rupee amounts, dates" if loaded else "Checked on load"),
            ("Rank Top-3", "Tenants with evidence" if loaded else "After validation"),
            ("Human decision", "Approve or flag — always" if loaded else "Never automatic"),
        ]
        flow = (
            '<div class="flow">'
            + "".join(
                f'<div class="fstep{" done" if loaded else ""}"><b>{i}. {_esc(t)}</b>{_esc(s)}</div>'
                for i, (t, s) in enumerate(steps, start=1)
            )
            + "</div>"
        )
        st.markdown(flow, unsafe_allow_html=True)
    with right:
        assets = sorted((Path(__file__).resolve().parent / "assets").glob("hero_reconciliation.*"))
        if assets:
            st.image(str(assets[0]), use_container_width=True)
        else:
            st.markdown(_HERO_SVG, unsafe_allow_html=True)


def _render_closeout(rows, problems, decisions, source_key, tenants, rankings, warnings_by_row):
    counts = report_summary(rows, problems, decisions, source_key)
    st.subheader("Reconciliation closeout")
    with st.container(border=True):
        st.markdown(
            '<div class="strip" style="margin-top:0">'
            f"<b>Approved: {counts['approved']}</b> &middot; "
            f"<b>Pending: {counts['pending']}</b> &middot; "
            f"<b>Flagged: {counts['flagged']}</b> &middot; "
            f"<b>Invalid: {counts['invalid']}</b>"
            "</div>",
            unsafe_allow_html=True,
        )
        st.caption(
            "This report reflects decisions made in this session only. It is not a persistent "
            "accounting record, posts nothing to a ledger, and disappears when the session ends. "
            "Synthetic demo data — monthly rent only; see Demo Boundaries below. Pending "
            "transactions are never approved automatically."
        )
        st.download_button(
            "Download session report (CSV)",
            data=build_report_csv(rows, problems, decisions, source_key, tenants, rankings, warnings_by_row),
            file_name="tenease_session_report.csv",
            mime="text/csv",
            type="primary",
            use_container_width=True,
        )


def _switch_hub_page(page):
    st.session_state["hub_page"] = page


def _render_assessment_hub():
    page = st.session_state.get("hub_page", "landing")
    if page == "opportunity":
        _render_report_preview("opportunity")
    elif page == "technical":
        _render_report_preview("technical")
    elif page == "poc":
        _render_poc_preview()
    elif page == "github":
        _render_github_preview()
    else:
        _render_hub_landing()


def _hub_back_button(key="hub-back-top"):
    st.button(
        "← Back to Assessment Hub",
        key=key,
        on_click=_switch_hub_page,
        args=("landing",),
    )


def _render_hub_landing():
    st.markdown(
        '<span class="eyebrow">ASSESSMENT HUB</span> '
        + _pill("Synthetic demo", "pill-info"),
        unsafe_allow_html=True,
    )
    st.title("Cynbit assessment — TenantEase deliverables")
    st.caption(
        "All four assessment deliverables in one place. Open any section to read it in full "
        "or download the original file — the repository originals are never rewritten here."
    )

    # 01 — AI Opportunity Report
    with st.container(border=True):
        tcol, acol = st.columns([2.2, 1], gap="large")
        with tcol:
            st.markdown('<div class="deliv-num">01</div>', unsafe_allow_html=True)
            st.markdown('<div class="deliv-title">AI Opportunity Report</div>', unsafe_allow_html=True)
            st.markdown(_pill("Available · Markdown", "pill-ok"), unsafe_allow_html=True)
            st.markdown(
                '<p class="deliv-desc" style="min-height:0">Evidence-based product research: the '
                "operational problem, an eight-opportunity prioritisation matrix, why payment "
                "matching beats the alternatives, a transparent ROI framework with labelled "
                "assumptions, a 3/6/12-month roadmap, risk &amp; governance, and a full bibliography.</p>",
                unsafe_allow_html=True,
            )
        with acol:
            st.button(
                "View report",
                key="hub-view-opportunity",
                type="primary",
                use_container_width=True,
                on_click=_switch_hub_page,
                args=("opportunity",),
            )
            st.download_button(
                "Download (.md)",
                data=assessment_file_bytes(ASSESSMENT_DOCUMENTS["opportunity"]),
                file_name="cynbit_opportunity_report.md",
                mime="text/markdown",
                use_container_width=True,
            )

    # 02 — AI/ML Proof of Concept
    with st.container(border=True):
        tcol, acol = st.columns([2.2, 1], gap="large")
        with tcol:
            st.markdown('<div class="deliv-num">02</div>', unsafe_allow_html=True)
            st.markdown('<div class="deliv-title">AI/ML Proof of Concept</div>', unsafe_allow_html=True)
            st.markdown(_pill("Live demo · synthetic data", "pill-ok"), unsafe_allow_html=True)
            st.markdown(
                '<p class="deliv-desc" style="min-height:0">The working Streamlit demo: upload rent '
                "credits, validate, inspect Top-3 ranked tenants with evidence, approve or flag "
                "explicitly, then download a session closeout report.</p>",
                unsafe_allow_html=True,
            )
        with acol:
            st.button(
                "View details",
                key="hub-view-poc",
                type="primary",
                use_container_width=True,
                on_click=_switch_hub_page,
                args=("poc",),
            )
            st.download_button(
                "Synthetic sample CSV",
                data=assessment_file_bytes("data/transactions_synthetic_sample.csv"),
                file_name="transactions_synthetic_sample.csv",
                mime="text/csv",
                use_container_width=True,
            )
            st.download_button(
                "Generic CSV template",
                data=assessment_file_bytes("data/transactions_template.csv"),
                file_name="transactions_template.csv",
                mime="text/csv",
                use_container_width=True,
            )

    # 03 — Technical Approach Report
    with st.container(border=True):
        tcol, acol = st.columns([2.2, 1], gap="large")
        with tcol:
            st.markdown('<div class="deliv-num">03</div>', unsafe_allow_html=True)
            st.markdown('<div class="deliv-title">Technical Approach Report</div>', unsafe_allow_html=True)
            st.markdown(_pill("Available · Markdown", "pill-ok"), unsafe_allow_html=True)
            st.markdown(
                '<p class="deliv-desc" style="min-height:0">Implementation blueprint: current vs proposed '
                "architecture, data strategy, model comparison, leakage-safe evaluation, calibrated "
                "confidence policy, production infrastructure and a technical decision record. Evaluation targets "
                "in the report are <b>proposed validation criteria, not achieved results</b>.</p>",
                unsafe_allow_html=True,
            )
        with acol:
            st.button(
                "View report",
                key="hub-view-technical",
                type="primary",
                use_container_width=True,
                on_click=_switch_hub_page,
                args=("technical",),
            )
            st.download_button(
                "Download (.md)",
                data=assessment_file_bytes(ASSESSMENT_DOCUMENTS["technical"]),
                file_name="cynbit_technical_approach.md",
                mime="text/markdown",
                use_container_width=True,
            )

    # 04 — GitHub Repository
    with st.container(border=True):
        tcol, acol = st.columns([2.2, 1], gap="large")
        with tcol:
            st.markdown('<div class="deliv-num">04</div>', unsafe_allow_html=True)
            st.markdown('<div class="deliv-title">GitHub Repository</div>', unsafe_allow_html=True)
            repo_url = github_repo_url()
            if repo_url:
                st.markdown(_pill("Published · Public repository", "pill-ok"), unsafe_allow_html=True)
                st.markdown(
                    f'<p class="deliv-desc" style="min-height:0">Public source repository with README, '
                    f'reports and code at {_esc(repo_url.replace("https://", ""))}.</p>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(_pill("Pending publication", "pill-warn"), unsafe_allow_html=True)
                st.markdown(
                    '<p class="deliv-desc" style="min-height:0">Public source repository with README, '
                    "reports and code. No URL is shown until publication is confirmed — this local "
                    "demo has no configured remote.</p>",
                    unsafe_allow_html=True,
                )
        with acol:
            st.button(
                "View details",
                key="hub-view-github",
                type="primary",
                use_container_width=True,
                on_click=_switch_hub_page,
                args=("github",),
            )

    # Roadmap vs reality
    st.subheader("Implemented, limitations & proposed roadmap")
    with st.container(border=True):
        c1, c2, c3 = st.columns([1, 1, 1], gap="large")
        with c1:
            st.markdown(
                '<div class="bound"><h4>Implemented in this PoC</h4><ul>'
                "<li>CSV import & validation (whole-rupee amounts, invalid rows reported)</li>"
                "<li>Top-3 ranked suggestions with per-feature evidence</li>"
                "<li>Explicit human approval/flagging; session balances & closeout CSV</li>"
                "</ul></div>",
                unsafe_allow_html=True,
            )
        with c2:
            st.markdown(
                '<div class="bound"><h4>Current PoC limitations</h4><ul>'
                "<li>Monthly rent only; synthetic tenants and transactions</li>"
                "<li>No arrears, advances, split or multi-month payments</li>"
                "<li>Scores are uncalibrated; decisions are session-only</li>"
                "</ul></div>",
                unsafe_allow_html=True,
            )
        with c3:
            st.markdown(
                '<div class="bound"><h4>Proposed roadmap (not implemented)</h4><ul>'
                "<li><b>Proposed validation target:</b> ≥99.5% precision in shadow mode "
                "before assisted posting — a target, not an achieved result</li>"
                "<li>Assisted posting with undo, audit log and receipts</li>"
                "<li>Bank-format integrations, authentication, database & tenant isolation</li>"
                "</ul></div>",
                unsafe_allow_html=True,
            )


def _render_report_preview(name):
    titles = {
        "opportunity": "AI Opportunity Report",
        "technical": "Technical Approach Report",
    }
    _hub_back_button()
    st.title(titles[name])
    st.markdown(_pill("Exact repository original · Markdown", "pill-info"), unsafe_allow_html=True)
    st.download_button(
        "Download original Markdown file",
        data=assessment_file_bytes(ASSESSMENT_DOCUMENTS[name]),
        file_name="cynbit_opportunity_report.md" if name == "opportunity" else "cynbit_technical_approach.md",
        mime="text/markdown",
        type="primary",
    )
    with st.container(border=True):
        st.markdown(load_assessment_document(name))
    _hub_back_button("hub-back-bottom")


def _render_poc_preview():
    _hub_back_button()
    st.title("AI/ML Proof of Concept")
    st.markdown(_pill("Live demo · synthetic data", "pill-ok"), unsafe_allow_html=True)
    st.caption(
        "The demonstration running in this app. Every match it suggests is synthetic-data "
        "only and still requires a person to approve it."
    )
    st.button(
        "Open live reconciliation demo",
        type="primary",
        on_click=_switch_workspace,
        args=("Reconciliation",),
    )
    with st.container(border=True):
        st.markdown("<b>Workflow</b>", unsafe_allow_html=True)
        st.markdown(
            "1. Upload bank/UPI rent credits (generic CSV template, or the bundled synthetic sample)\n"
            "2. Validation flags invalid rows, duplicates and missing bank references — nothing is discarded silently\n"
            "3. Each transaction gets Top-3 ranked tenant suggestions with per-feature evidence\n"
            "4. A person selects a candidate, reviews the evidence, then explicitly approves or flags it\n"
            "5. Approved payments update session balances for later rows; a closeout CSV can be downloaded"
        )
        st.markdown("<b>Technical summary</b>", unsafe_allow_html=True)
        st.markdown(
            "- Pairwise logistic-regression ranking (existing `reconcile.py` engine): name similarity, "
            "learned payer names, known VPA, unit in note, amount vs opening rent, days from due date\n"
            "- Scores are **uncalibrated pair scores**; ranking margin is shown separately — neither is a probability\n"
            "- Selecting a candidate never approves it; approvals are explicit and session-only\n"
            "- No ledger posting, database, authentication or bank integration in this PoC"
        )
    col_a, col_b = st.columns([1, 1], gap="large")
    with col_a:
        st.download_button(
            "Synthetic sample CSV",
            data=assessment_file_bytes("data/transactions_synthetic_sample.csv"),
            file_name="transactions_synthetic_sample.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with col_b:
        st.download_button(
            "Generic CSV template",
            data=assessment_file_bytes("data/transactions_template.csv"),
            file_name="transactions_template.csv",
            mime="text/csv",
            use_container_width=True,
        )
    _hub_back_button("hub-back-bottom")


def _render_github_preview():
    _hub_back_button()
    st.title("GitHub Repository")
    repo_url = github_repo_url()
    if repo_url:
        st.markdown(_pill("Published · Public repository", "pill-ok"), unsafe_allow_html=True)
        with st.container(border=True):
            st.markdown(
                "This repository is public. Open the source, README, reports and demo code directly: "
                f"`{_esc(repo_url)}`"
            )
            link_cols = st.columns([1, 1], gap="large")
            with link_cols[0]:
                st.link_button("View public repository ↗", repo_url, use_container_width=True)
            with link_cols[1]:
                st.link_button("README on GitHub ↗", github_readme_url(), use_container_width=True)
    else:
        st.markdown(_pill("Pending publication", "pill-warn"), unsafe_allow_html=True)
        with st.container(border=True):
            st.markdown(
                "The public repository link will appear here after publication. Until then, no URL "
                "is shown — this local demo has no configured remote and inventing an address would "
                "mislead reviewers."
            )
            st.markdown(
                "To enable it, set `GITHUB_REPO_URL` in `streamlit_app.py` to the confirmed public "
                "repository URL. The hub then automatically shows links to the repository and its README."
            )
            st.button("GitHub repository — pending publication", disabled=True, use_container_width=True)
    _hub_back_button("hub-back-bottom")


def _render_boundaries():
    st.subheader("Demo boundaries")
    with st.container(border=True):
        c1, c2, c3 = st.columns([1, 1.15, 1], gap="large")
        with c1:
            st.markdown(
                '<div class="bound"><h4>Live demo</h4><ul>'
                "<li>Suggestions only — a person must approve every match</li>"
                "<li>Decisions live in this session only</li>"
                "<li>No ledger posting, ever</li>"
                "<li>Scores are uncalibrated pair scores</li>"
                "</ul></div>",
                unsafe_allow_html=True,
            )
        with c2:
            st.markdown(
                '<div class="bound"><h4>Offline experiment</h4>'
                "<p style='margin:0 0 6px'>Historical synthetic benchmarks from the offline "
                "engine (reconcile.py simulation):</p>"
                "<table><tr><th style='white-space:nowrap'>Method</th><th style='white-space:nowrap'>Auto-posted*</th><th style='white-space:nowrap'>Precision*</th></tr>"
                "<tr><td>Exact rules</td><td>55.2%</td><td>99.3%</td></tr>"
                "<tr><td>Scorecard</td><td>98.2%</td><td>99.6%</td></tr>"
                "<tr><td>Model + review</td><td>95.3%</td><td>100.0%</td></tr></table>"
                "<p style='margin:6px 0 0'>*Synthetic offline results — not live production "
                "results or real-world accuracy guarantees.</p></div>",
                unsafe_allow_html=True,
            )
        with c3:
            st.markdown(
                '<div class="bound"><h4>Known limitations</h4><ul>'
                "<li>Monthly rent only</li>"
                "<li>No arrears, advances, split or multi-month payments</li>"
                "<li>Uploaded rows do not update tenant balances</li>"
                "<li>Synthetic tenant data throughout</li>"
                "</ul></div>",
                unsafe_allow_html=True,
            )


def main():
    if st is None:
        raise RuntimeError("Streamlit is not installed. Run: pip install -r requirements.txt")
    st.set_page_config(
        page_title="Cynbit TenantEase — rent matching demo",
        page_icon="C",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    _inject_styles()
    overview = _peek_overview()
    _render_sidebar(overview)
    if st.session_state.get("nav_view") == "Assessment Hub":
        _render_assessment_hub()
        return
    _render_hero(overview)

    st.subheader("Upload transactions")
    with st.expander("CSV template (one generic format)"):
        st.code(",".join(TEMPLATE_COLUMNS) + "\n2026-01-05,8000,Example Payer,example@ybl,rent A101,UTR123456")
        st.write(
            "Required: `date` (YYYY-MM-DD), `amount_inr` (whole rupees). Optional: `payer_name`, "
            "`payer_vpa`, `narration_note`, `bank_reference` — blank values are flagged for review, "
            "not rejected."
        )
    uploaded = st.file_uploader("Upload transaction CSV", type=["csv"])
    if uploaded is not None:
        text = uploaded.getvalue().decode("utf-8-sig")
        source_name = uploaded.name
        st.session_state["last_csv_text"] = text
    elif st.session_state.get("demo_csv_text"):
        text = st.session_state["demo_csv_text"]
        source_name = st.session_state.get("demo_csv_name", "synthetic sample")
    else:
        st.markdown(
            '<div class="strip"><b>No file loaded yet.</b> Load the synthetic sample above, '
            "or upload a CSV using the template.</div>",
            unsafe_allow_html=True,
        )
        _render_boundaries()
        return

    source_key = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    try:
        rows, problems = load_transactions(text)
    except ValueError as exc:
        st.error(str(exc))
        _render_boundaries()
        return

    if problems:
        st.warning("Some rows could not be read and were NOT discarded silently:")
        for problem in problems:
            st.markdown(f"- Row {problem['row']}: {problem['error']}")
    if not rows:
        st.info("No readable transactions in this file.")
        _render_boundaries()
        return

    flags = flag_duplicates(rows)
    decisions = st.session_state.setdefault("decisions", {})
    flagged_count = sum(1 for r in rows if flags[r["row_number"]])
    decided_count = sum(1 for k in decisions if k.startswith(source_key))

    st.markdown(
        '<div class="strip">'
        f"<b>{len(rows)} transaction(s)</b> from <b>{_esc(source_name)}</b> &middot; "
        f"<b>{flagged_count}</b> flagged for review &middot; "
        f"<b>{len(problems)}</b> unreadable row(s) &middot; "
        f"<b>{decided_count}</b> decided this session"
        "</div>",
        unsafe_allow_html=True,
    )
    with st.spinner("Preparing synthetic demo history (existing reconcile.py, seed 42)…"):
        model, state, tenants = get_demo_engine()

    summary = session_summary(rows, decisions, source_key, tenants)
    if "flash" in st.session_state:
        st.success(st.session_state["flash"])
        del st.session_state["flash"]
    st.subheader("Session reconciliation")
    with st.container(border=True):
        sum_left, sum_right = st.columns([1, 1], gap="large")
        with sum_left:
            st.markdown("<b>Approved payments (this session)</b>", unsafe_allow_html=True)
            if summary["approved"]:
                for entry in summary["approved"]:
                    st.markdown(
                        f"- Row {entry['row_number']} · {_esc(entry['unit'])} {_esc(entry['name'])} "
                        f"(ID {entry['tenant_id']}) · ₹{entry['amount']:,} · {entry['month']}"
                    )
            else:
                st.caption("None approved yet. Approvals update the balances below for later rows in this file.")
        with sum_right:
            st.markdown("<b>Tenants paid in this session — remaining rent</b>", unsafe_allow_html=True)
            if summary["tenants_paid"]:
                for entry in summary["tenants_paid"]:
                    excess_note = (
                        f" (₹{entry['excess']:,} above opening rent — not allocated)"
                        if entry["excess"]
                        else ""
                    )
                    st.markdown(
                        f"- {_esc(entry['unit'])} {_esc(entry['name'])} ({entry['month']}): "
                        f"opening ₹{entry['opening_rent']:,} − session-approved ₹{entry['session_paid']:,} "
                        f"= remaining ₹{entry['remaining']:,}{excess_note}"
                    )
            else:
                st.caption("No tenant has an approved payment yet in this session.")
        st.caption(
            f"Pending: {summary['pending']} · Requiring review (undecided & flagged): "
            f"{summary['review']} · Decided: {summary['decided']}. "
            "Opening balance is the tenant's monthly rent; remaining = opening − session-approved "
            "payments for that period. No part-payment, advance or arrears allocation is assumed. "
            "All of this disappears when the session restarts."
        )

    st.subheader("Review queue")
    st.caption(
        "Original transaction first, then ranked suggestions and their evidence. "
        "Selecting a candidate never approves it."
    )
    report_rankings = {}
    report_warnings = {}
    rerun_after_queue = False
    for row_index, row in enumerate(rows):
        key = f"{source_key}-row{row['row_number']}"
        row_session_state = session_state_for_row(state, rows, decisions, source_key, row_index)
        prior_paid = session_paid_map(rows, decisions, source_key, upto=row_index)
        result = rank_row(row, model, state, tenants, row_session_state)
        pill_text, pill_cls, tone = STATUS_META[result["status"]]
        top_score = result["top"][0][1] if result["top"] else 0.0
        with st.container(border=True):
            head_left, head_right = st.columns([3, 1.2])
            with head_left:
                st.subheader(
                    f"Row {row['row_number']} · {row['date']} · ₹{row['amount_inr']:,} · {_payer_label(row)}"
                )
            with head_right:
                st.markdown(_pill(pill_text, pill_cls), unsafe_allow_html=True)
            st.markdown(
                '<div class="txnbox"><div class="lbl">ORIGINAL TRANSACTION</div>'
                f'<div class="mono">{_esc(result["txn"]["narration"])}</div></div>',
                unsafe_allow_html=True,
            )
            vpa = row["payer_vpa"] or "(missing VPA)"
            note = row["narration_note"] or "(no note)"
            ref = row["bank_reference"] or "(no bank reference)"
            st.caption(f"VPA: {vpa} · Note: {note} · Bank reference: {ref}")
            for flag in flags[row["row_number"]]:
                st.markdown(f'<div class="flagline">{_esc(flag)}</div>', unsafe_allow_html=True)
            already_paid_texts = []
            for tenant, _score in result["top"]:
                paid_before = prior_paid.get((tenant["id"], _row_month(row)), 0)
                if paid_before:
                    text = (
                        f"Already paid in this session: {tenant['unit']} {tenant['name']} has approved "
                        f"payment(s) totalling ₹{paid_before:,} for {row['date'][:7]} "
                        f"(opening rent ₹{tenant['rent']:,}). "
                        "Possible duplicate or repeat payment — verify before approving."
                    )
                    already_paid_texts.append(text)
                    st.markdown(f'<div class="flagline">{_esc(text)}</div>', unsafe_allow_html=True)
            report_warnings[row["row_number"]] = list(flags[row["row_number"]]) + already_paid_texts

            left, right = st.columns([1.15, 1], gap="large")
            option_labels = ["None of these"]
            option_tenants = [None]
            with left:
                st.markdown(f"<b>Ranked suggestions</b> &middot; {_esc(result['status_text'])}", unsafe_allow_html=True)
                for rank, (tenant, score) in enumerate(result["top"], start=1):
                    positives, _negatives = explain_candidate(result["txn"], tenant, model, row_session_state)
                    st.markdown(
                        f'<b>{rank}. {_esc(tenant["unit"])} — {_esc(tenant["name"])}</b> '
                        f'<span class="num">opening rent ₹{tenant["rent"]:,}</span>',
                        unsafe_allow_html=True,
                    )
                    st.markdown(_score_bar(score, tone), unsafe_allow_html=True)
                    reason = ""
                    if positives:
                        label, contrib, _value = positives[0]
                        reason = f"Strongest evidence: {label} ({contrib:+.2f}). "
                    gap = "" if rank == 1 else f" Gap to top: {score - top_score:+.3f}."
                    paid_before = prior_paid.get((tenant["id"], _row_month(row)), 0)
                    session_note = (
                        f" Session-approved already: ₹{paid_before:,} of opening rent."
                        if paid_before
                        else ""
                    )
                    st.caption(f"Pair score {score:.3f} (uncalibrated).{gap}{session_note} {reason}")
                    option_labels.append(f"{tenant['unit']} — {tenant['name']}")
                    option_tenants.append(tenant)
                st.caption(
                    f"Ranking heuristic {result['ranking_heuristic']:.3f} · "
                    f"margin {result['margin']:.3f} — separate values: the margin is how far "
                    "the top score leads the runner-up. Both are uncalibrated ordering aids."
                )

            with right:
                st.markdown('<div class="detail-h">Matching evidence &amp; decision</div>', unsafe_allow_html=True)
                # Mirror widget state so selections survive workspace switches
                # (Streamlit prunes widget state for widgets not rendered in a run).
                sel_key = f"sel-{key}"
                confirm_key = f"confirm-{key}"
                mirrored_selection = st.session_state.setdefault("selections", {}).get(key)
                if sel_key not in st.session_state and mirrored_selection in option_labels:
                    st.session_state[sel_key] = mirrored_selection
                mirrored_confirm = st.session_state.setdefault("confirms", {}).get(key)
                if confirm_key not in st.session_state and mirrored_confirm is not None:
                    st.session_state[confirm_key] = bool(mirrored_confirm)
                selected_label = st.radio(
                    "Select a candidate (selecting alone records nothing)",
                    option_labels,
                    key=sel_key,
                    on_change=_store_selection,
                    args=(sel_key, key),
                )
                selected_tenant = option_tenants[option_labels.index(selected_label)]
                evidence_tenant = selected_tenant if selected_tenant is not None else result["top"][0][0]
                st.markdown(
                    f"**{_esc(evidence_tenant['unit'])} — {_esc(evidence_tenant['name'])}** "
                    f'<span class="num">· Tenant ID {evidence_tenant["id"]} · rent ₹{evidence_tenant["rent"]:,}</span>',
                    unsafe_allow_html=True,
                )
                if selected_tenant is None:
                    st.caption("Top candidate shown. Select a candidate above to inspect that candidate instead.")
                positives, negatives = explain_candidate(result["txn"], evidence_tenant, model, row_session_state)
                shown = positives + negatives
                max_abs = max((abs(c[1]) for c in shown), default=0.0) or 1.0
                for label, contrib, _value in shown:
                    cls = "pos" if contrib > 0 else "neg"
                    width = min(100.0, abs(contrib) / max_abs * 100)
                    st.markdown(
                        f'<div>{_esc(label)} <span class="num">({contrib:+.2f})</span></div>'
                        f'<div class="cbar"><div class="{cls}" style="width:{width:.1f}%"></div></div>',
                        unsafe_allow_html=True,
                    )
                if result["top"]:
                    top_tenant, top_value = result["top"][0]
                    top_positives, _top_negatives = explain_candidate(
                        result["txn"], top_tenant, model, row_session_state
                    )
                    report_rankings[row["row_number"]] = {
                        "top_tenant_id": top_tenant["id"],
                        "top_unit": top_tenant["unit"],
                        "top_name": top_tenant["name"],
                        "top_pair_score": round(top_value, 6),
                        "ranking_margin": round(result["margin"], 6),
                        "ranking_heuristic": round(result["ranking_heuristic"], 6),
                        "match_status": result["status"],
                        "strongest_evidence": (
                            f"{top_positives[0][0]} ({top_positives[0][1]:+.2f})" if top_positives else ""
                        ),
                        "selected_evidence": "; ".join(
                            f"{label} ({contrib:+.2f})" for label, contrib, _value in positives + negatives
                        ),
                    }
                confirmed = st.checkbox(
                    "I have reviewed this transaction and its suggestions",
                    key=confirm_key,
                    on_change=_store_confirm,
                    args=(confirm_key, key),
                )
                if selected_tenant is None and not confirmed:
                    st.caption("Select a candidate and tick the review checkbox to enable approval.")
                elif selected_tenant is None:
                    st.caption("Select a candidate to enable approval.")
                elif not confirmed:
                    st.caption("Tick the review checkbox to enable approval or flagging.")
                approve_clicked = st.button(
                    "Approve selected candidate",
                    key=f"approve-{key}",
                    disabled=not (confirmed and selected_tenant is not None),
                    type="primary",
                    use_container_width=True,
                )
                reject_clicked = st.button(
                    "Flag as not rent / cannot identify",
                    key=f"reject-{key}",
                    disabled=not confirmed,
                    use_container_width=True,
                )
                if approve_clicked:
                    decisions = record_decision(decisions, key, "approve", selected_tenant["id"])
                    st.session_state["decisions"] = decisions
                    st.session_state["flash"] = (
                        "Approval recorded in this session only. No ledger entry was written "
                        "and nothing was auto-posted."
                    )
                    # Do NOT rerun mid-loop: aborting here would prune widget
                    # state (selections/checkboxes) for rows not yet rendered.
                    rerun_after_queue = True
                if reject_clicked:
                    decisions = record_decision(decisions, key, "reject")
                    st.session_state["decisions"] = decisions
                    st.session_state["flash"] = "Recorded in this session only; no ledger entry was written."
                    rerun_after_queue = True
                recorded_now = decisions.get(key)
                if recorded_now:
                    if recorded_now["action"] == "approved":
                        t = tenant_by_id(tenants, recorded_now["tenant_id"])
                        st.markdown(
                            _pill(f"Approved in session — {t['unit']} {t['name']} (ID {t['id']})", "pill-ok"),
                            unsafe_allow_html=True,
                        )
                    else:
                        st.markdown(
                            _pill("Flagged: not rent / cannot identify", "pill-info"),
                            unsafe_allow_html=True,
                        )

    if rerun_after_queue:
        # Every card/widget above has now rendered in this run, so no
        # widget state is pruned; rerun to refresh summaries/report.
        st.rerun()
    _render_closeout(rows, problems, decisions, source_key, tenants, report_rankings, report_warnings)
    _render_boundaries()


if __name__ == "__main__":
    main()
