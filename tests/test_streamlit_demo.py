import csv
import io
from pathlib import Path

import pytest

import reconcile as engine
import streamlit_app as app

HEADER = ",".join(app.TEMPLATE_COLUMNS)


def csv_text(*rows):
    return HEADER + "\n" + "\n".join(rows) + "\n"


@pytest.fixture(scope="module")
def demo_engine():
    return app.get_demo_engine()


def test_template_and_sample_files():
    root = Path(__file__).resolve().parents[1]
    template = (root / "data" / "transactions_template.csv").read_text(encoding="utf-8")
    assert next(csv.reader(io.StringIO(template))) == app.TEMPLATE_COLUMNS

    sample = (root / "data" / "transactions_synthetic_sample.csv").read_text(encoding="utf-8")
    rows, problems = app.load_transactions(sample)
    assert problems == []
    assert len(rows) == 11
    flags = app.flag_duplicates(rows)
    assert any("Duplicate-looking" in f for row_flags in flags.values() for f in row_flags)
    assert any("No bank reference" in f for row_flags in flags.values() for f in row_flags)


def test_missing_vpa_and_truncated_name_are_kept_and_ranked(demo_engine):
    rows, problems = app.load_transactions(
        csv_text("2026-01-04,12000,PRIYA SHEK,,rent A104,REF1")
    )
    assert problems == []
    assert rows[0]["payer_vpa"] == ""

    model, state, tenants = demo_engine
    tenant = next(t for t in tenants if t["name"] == "Priya Shekhawat")
    txn = app.to_engine_txn(rows[0])
    features = dict(zip(engine.FEATURES, engine.features(txn, tenant, state)))
    assert features["name_sim"] == 0.95  # truncated-name tolerance in reconcile.py
    assert features["known_vpa"] == 0.0

    result = app.rank_row(rows[0], model, state, tenants)
    assert len(result["top"]) == 3


def test_unknown_payer_has_no_strong_candidate(demo_engine):
    rows, _ = app.load_transactions(
        csv_text("2026-01-05,1500,Unknown Callback,refunddesk123@paytm,refund,REF2")
    )
    model, state, tenants = demo_engine
    result = app.rank_row(rows[0], model, state, tenants)
    assert result["status"] == "no_strong_candidate"
    assert result["top"][0][1] < 0.10


def test_multiple_plausible_candidates(demo_engine):
    rows, _ = app.load_transactions(csv_text("2026-01-05,6000,Lakshmi,,UPI,REF3"))
    model, state, tenants = demo_engine
    result = app.rank_row(rows[0], model, state, tenants)
    assert result["status"] == "multiple_plausible"
    assert result["margin"] < 0.05
    assert [t["name"].split()[0] for t, _ in result["top"]] == ["Lakshmi"] * 3


def test_duplicate_looking_transactions_flagged_not_discarded():
    rows, problems = app.load_transactions(
        csv_text(
            "2026-01-06,8000,Deepak Shekhawat,deepak2674@oksbi,rent,REF7A",
            "2026-01-06,8000,Deepak Shekhawat,deepak2674@oksbi,rent,REF7B",
        )
    )
    assert problems == []
    assert len(rows) == 2  # neither row silently discarded
    flags = app.flag_duplicates(rows)
    assert all(any("Duplicate-looking" in f for f in flags[r["row_number"]]) for r in rows)


def test_same_bank_reference_flagged_for_review():
    rows, _ = app.load_transactions(
        csv_text(
            "2026-01-06,8000,Deepak Shekhawat,deepak2674@oksbi,rent,SAMEREF",
            "2026-01-07,8000,Deepak Shekhawat,deepak2674@oksbi,rent,SAMEREF",
        )
    )
    flags = app.flag_duplicates(rows)
    assert all(any("Same bank reference" in f for f in flags[r["row_number"]]) for r in rows)


def test_missing_bank_reference_flagged_not_rejected():
    rows, _ = app.load_transactions(csv_text("2026-01-07,7500,Karan Yadav,karan7527@okicici,rent,"))
    assert len(rows) == 1
    flags = app.flag_duplicates(rows)
    assert any("No bank reference" in f for f in flags[rows[0]["row_number"]])


def test_invalid_row_is_reported_not_silently_dropped():
    rows, problems = app.load_transactions(
        csv_text(
            "2026-01-06,not-a-number,Deepak Shekhawat,deepak2674@oksbi,rent,REFX",
            "2026-01-06,8000,Deepak Shekhawat,deepak2674@oksbi,rent,REFY",
        )
    )
    assert len(rows) == 1
    assert len(problems) == 1
    assert problems[0]["row"] == 2


def test_row_round_trips_through_existing_engine_parse():
    rows, _ = app.load_transactions(csv_text("2026-01-03,6000,Sneha Agarwal,SNEHA3667@OKICICI,rent,REF9"))
    txn = app.to_engine_txn(rows[0])
    assert engine.parse(txn["narration"]) == ("SNEHA AGARWAL", "sneha3667@okicici", "RENT")


def test_selecting_a_candidate_is_not_approval():
    decisions = {}
    with pytest.raises(ValueError):
        app.record_decision(decisions, "row2", "approve")  # no selected tenant
    updated = app.record_decision(decisions, "row2", "approve", tenant_id=0)
    assert updated["row2"] == {"action": "approved", "tenant_id": 0}
    assert decisions == {}  # selection/decision helpers never mutate engine or ledger
    rejected = app.record_decision(updated, "row2", "reject")
    assert rejected["row2"]["action"] == "not_rent_or_unidentified"


def test_fractional_amount_rejected_not_truncated():
    rows, problems = app.load_transactions(
        csv_text(
            "2026-01-03,6000.50,Sneha Agarwal,sneha3667@okicici,rent,REFFRAC",
            "2026-01-03,7000.00,Sneha Agarwal,sneha3667@okicici,rent,REFWHOLE",
        )
    )
    # Fractional rupees are reported, never truncated to 6000.
    assert len(problems) == 1
    assert problems[0]["row"] == 2
    assert "whole number of rupees" in problems[0]["error"]
    # An integral decimal (7000.00) is accepted as a whole-rupee int.
    assert len(rows) == 1
    assert rows[0]["amount_inr"] == 7000
    assert isinstance(rows[0]["amount_inr"], int)


def test_to_engine_txn_rejects_fractional_amount():
    row = {
        "row_number": 2,
        "date": "2026-01-03",
        "amount_inr": 6000.50,
        "payer_name": "Sneha Agarwal",
        "payer_vpa": "sneha3667@okicici",
        "narration_note": "rent",
        "bank_reference": "REFFRAC",
    }
    with pytest.raises(ValueError, match="whole number of rupees"):
        app.to_engine_txn(row)


def test_tenant_lookup_uses_id_not_list_position():
    # Ids deliberately differ from list positions (and are unordered).
    tenants = [
        {"id": 7, "name": "Tenant Seven", "unit": "B107", "rent": 7000},
        {"id": 3, "name": "Tenant Three", "unit": "A103", "rent": 3000},
    ]
    assert app.tenant_by_id(tenants, 3) is tenants[1]
    assert app.tenant_by_id(tenants, 7) is tenants[0]
    with pytest.raises(ValueError, match="Unknown tenant id"):
        app.tenant_by_id(tenants, 99)


def test_explanations_are_existing_feature_contributions(demo_engine):
    rows, _ = app.load_transactions(
        csv_text("2026-01-03,6000,Sneha Agarwal,sneha3667@okicici,rent,REF10")
    )
    model, state, tenants = demo_engine
    result = app.rank_row(rows[0], model, state, tenants)
    tenant = result["top"][0][0]
    positives, _negatives = app.explain_candidate(result["txn"], tenant, model, state)
    assert positives
    assert all(label in app.FEATURE_LABELS.values() for label, _, _ in positives)
