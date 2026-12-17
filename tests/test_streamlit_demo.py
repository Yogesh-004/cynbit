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


SESSION_KEY = "testsource"


def _session_rows():
    rows, problems = app.load_transactions(
        csv_text(
            "2026-01-03,6000,Sneha Agarwal,sneha3667@okicici,rent,REFS1",
            "2026-01-04,6000,Sneha Agarwal,sneha3667@okicici,rent,REFS2",
        )
    )
    assert problems == []
    return rows


def _tenant(tenants, name):
    return next(t for t in tenants if t["name"] == name)


def test_selecting_candidate_does_not_change_balances(demo_engine):
    _model, state, _tenants = demo_engine
    rows = _session_rows()
    # Selection alone records no decision, so balances stay at opening state.
    assert app.session_paid_map(rows, {}, SESSION_KEY) == {}
    copied = app.session_state_for_row(state, rows, {}, SESSION_KEY, 1)
    assert copied.paid == state.paid
    assert copied.paid is not state.paid  # a copy — cached state is never mutated


def test_explicit_approval_updates_session_state(demo_engine):
    _model, state, tenants = demo_engine
    rows = _session_rows()
    sneha = _tenant(tenants, "Sneha Agarwal")
    decisions = app.record_decision({}, f"{SESSION_KEY}-row2", "approve", sneha["id"])

    assert app.session_paid_map(rows, decisions, SESSION_KEY) == {(sneha["id"], 202601): 6000}
    copied = app.session_state_for_row(state, rows, decisions, SESSION_KEY, 1)
    assert copied.paid[(sneha["id"], 202601)] == 6000
    assert (sneha["id"], 202601) not in state.paid  # base trained state untouched

    summary = app.session_summary(rows, decisions, SESSION_KEY, tenants)
    assert summary["tenants_paid"][0]["remaining"] == 0
    assert summary["tenants_paid"][0]["opening_rent"] == sneha["rent"]


def test_subsequent_transaction_recognizes_already_paid_tenant(demo_engine):
    model, state, tenants = demo_engine
    rows = _session_rows()
    sneha = _tenant(tenants, "Sneha Agarwal")
    decisions = app.record_decision({}, f"{SESSION_KEY}-row2", "approve", sneha["id"])
    copied = app.session_state_for_row(state, rows, decisions, SESSION_KEY, 1)

    txn = app.to_engine_txn(rows[1])
    before = dict(zip(engine.FEATURES, engine.features(txn, sneha, state)))
    after = dict(zip(engine.FEATURES, engine.features(txn, sneha, copied)))
    assert before["already_settled"] == 0.0
    assert after["already_settled"] == 1.0
    assert after["exact_due"] == 0.0  # nothing remains due in the session copy

    result = app.rank_row(rows[1], model, state, tenants, copied)
    assert result["top"]  # ranking still produced for human review


def test_duplicate_looking_payments_flagged_and_not_double_counted_silently(demo_engine):
    _model, _state, tenants = demo_engine
    rows, _problems = app.load_transactions(
        csv_text(
            "2026-01-06,8000,Deepak Shekhawat,deepak2674@oksbi,rent,REFD1",
            "2026-01-06,8000,Deepak Shekhawat,deepak2674@oksbi,rent,REFD2",
        )
    )
    flags = app.flag_duplicates(rows)
    assert all(any("Duplicate-looking" in f for f in flags[r["row_number"]]) for r in rows)

    deepak = _tenant(tenants, "Deepak Shekhawat")
    decisions = app.record_decision({}, f"{SESSION_KEY}-row2", "approve", deepak["id"])
    decisions = app.record_decision(decisions, f"{SESSION_KEY}-row3", "approve", deepak["id"])
    summary = app.session_summary(rows, decisions, SESSION_KEY, tenants)
    # Both human approvals are reported (16,000 vs 8,000 opening) — excess is
    # surfaced via remaining=0/excess, never silently allocated or hidden.
    assert summary["paid_map"] == {(deepak["id"], 202601): 16000}
    assert summary["tenants_paid"][0]["remaining"] == 0
    assert summary["tenants_paid"][0]["excess"] == 8000
    assert len(summary["approved"]) == 2


def test_unapproved_transactions_do_not_change_balances(demo_engine):
    _model, state, tenants = demo_engine
    rows = _session_rows()
    sneha = _tenant(tenants, "Sneha Agarwal")
    decisions = app.record_decision({}, f"{SESSION_KEY}-row2", "reject")
    assert app.session_paid_map(rows, decisions, SESSION_KEY) == {}
    copied = app.session_state_for_row(state, rows, decisions, SESSION_KEY, 1)
    assert (sneha["id"], 202601) not in copied.paid
    summary = app.session_summary(rows, decisions, SESSION_KEY, tenants)
    assert summary["approved"] == []
    assert summary["pending"] == 1  # only the undecided second row


def test_session_restart_clears_decisions_and_balances(demo_engine):
    _model, _state, tenants = demo_engine
    rows = _session_rows()
    sneha = _tenant(tenants, "Sneha Agarwal")
    decisions = app.record_decision({}, f"{SESSION_KEY}-row2", "approve", sneha["id"])
    assert app.session_paid_map(rows, decisions, SESSION_KEY) != {}

    fresh_session_decisions = {}  # a restarted Streamlit session starts empty
    assert app.session_paid_map(rows, fresh_session_decisions, SESSION_KEY) == {}
    summary = app.session_summary(rows, fresh_session_decisions, SESSION_KEY, tenants)
    assert summary["approved"] == []
    assert summary["tenants_paid"] == []
    assert summary["pending"] == len(rows)


def test_invalid_transactions_cannot_update_balances(demo_engine):
    _model, _state, tenants = demo_engine
    rows, problems = app.load_transactions(
        csv_text(
            "2026-01-03,6000.50,Sneha Agarwal,sneha3667@okicici,rent,REFBAD",
            "2026-01-03,6000,Sneha Agarwal,sneha3667@okicici,rent,REFOK",
        )
    )
    assert len(problems) == 1  # fractional row rejected during validation
    sneha = _tenant(tenants, "Sneha Agarwal")
    # Even a hand-crafted decision for the invalid row 2 cannot contribute:
    # balances are derived only from readable rows.
    decisions = {f"{SESSION_KEY}-row2": {"action": "approved", "tenant_id": sneha["id"]}}
    assert app.session_paid_map(rows, decisions, SESSION_KEY) == {}
    assert app.session_summary(rows, decisions, SESSION_KEY, tenants)["approved"] == []


def _report_dicts(text):
    return list(csv.DictReader(io.StringIO(text)))


def _fake_rankings():
    return {
        2: {
            "top_tenant_id": 0,
            "top_unit": "A101",
            "top_name": "Sneha Agarwal",
            "top_pair_score": 0.999,
            "ranking_margin": 0.938,
            "ranking_heuristic": 0.942,
            "match_status": "clearer_top_candidate",
            "strongest_evidence": "Payer VPA matches earlier payments (+8.10)",
            "selected_evidence": "Payer VPA matches earlier payments (+8.10)",
        }
    }


def test_correct_approved_transaction_export(demo_engine):
    _model, _state, tenants = demo_engine
    rows = _session_rows()
    sneha = _tenant(tenants, "Sneha Agarwal")
    decisions = app.record_decision({}, f"{SESSION_KEY}-row2", "approve", sneha["id"])

    out = app.build_report_csv(rows, [], decisions, SESSION_KEY, tenants, _fake_rankings())
    by_row = {int(r["row_number"]): r for r in _report_dicts(out)}
    approved = by_row[2]
    assert approved["status"] == "approved"
    assert approved["selected_tenant_id"] == str(sneha["id"])
    assert approved["selected_tenant_unit"] == "A101"
    assert approved["selected_tenant_name"] == "Sneha Agarwal"
    assert approved["opening_monthly_rent_inr"] == "6000"
    assert approved["session_approved_total_inr"] == "6000"
    assert approved["remaining_rent_inr"] == "0"
    assert approved["excess_inr"] == "0"
    assert approved["top_suggested_name"] == "Sneha Agarwal"
    assert approved["top_pair_score"] == "0.999"
    assert "Payer VPA" in approved["strongest_evidence"]


def test_pending_and_flagged_transaction_export(demo_engine):
    _model, _state, tenants = demo_engine
    rows = _session_rows()
    decisions = app.record_decision({}, f"{SESSION_KEY}-row2", "reject")

    out = app.build_report_csv(rows, [], decisions, SESSION_KEY, tenants, _fake_rankings())
    by_row = {int(r["row_number"]): r for r in _report_dicts(out)}
    assert by_row[2]["status"] == "flagged"
    assert by_row[2]["selected_tenant_name"] == ""
    assert by_row[3]["status"] == "pending"
    assert by_row[3]["selected_tenant_name"] == ""
    assert by_row[3]["opening_monthly_rent_inr"] == ""

    counts = app.report_summary(rows, [], decisions, SESSION_KEY)
    assert counts == {"approved": 0, "flagged": 1, "pending": 1, "invalid": 0}


def test_report_balance_calculations(demo_engine):
    _model, _state, tenants = demo_engine
    rows, problems = app.load_transactions(
        csv_text(
            "2026-01-03,6000,Sneha Agarwal,sneha3667@okicici,rent,REFB1",
            "2026-01-03,9000,Pooja Sharma,pooja8938@ybl,rent,REFB2",
            "2026-01-03,3000,Rohan Rathore,rohan9135@okicici,rent,REFB3",
        )
    )
    assert problems == []
    decisions = {}
    for row_number, name in [(2, "Sneha Agarwal"), (3, "Pooja Sharma"), (4, "Rohan Rathore")]:
        tenant = _tenant(tenants, name)
        decisions = app.record_decision(
            decisions, f"{SESSION_KEY}-row{row_number}", "approve", tenant["id"]
        )
    by_row = {int(r["row_number"]): r for r in _report_dicts(
        app.build_report_csv(rows, [], decisions, SESSION_KEY, tenants)
    )}
    assert by_row[2]["remaining_rent_inr"] == "0"
    assert by_row[3]["remaining_rent_inr"] == "0"
    # 3,000 approved against a 7,500 opening rent: arithmetic only, no
    # part-payment/advance allocation is claimed by the report.
    assert by_row[4]["session_approved_total_inr"] == "3000"
    assert by_row[4]["remaining_rent_inr"] == "4500"
    assert by_row[4]["excess_inr"] == "0"


def test_report_excess_payment_handling(demo_engine):
    _model, _state, tenants = demo_engine
    rows, _problems = app.load_transactions(
        csv_text(
            "2026-01-06,8000,Deepak Shekhawat,deepak2674@oksbi,rent,REFD1",
            "2026-01-06,8000,Deepak Shekhawat,deepak2674@oksbi,rent,REFD2",
        )
    )
    deepak = _tenant(tenants, "Deepak Shekhawat")
    decisions = app.record_decision({}, f"{SESSION_KEY}-row2", "approve", deepak["id"])
    decisions = app.record_decision(decisions, f"{SESSION_KEY}-row3", "approve", deepak["id"])

    by_row = {int(r["row_number"]): r for r in _report_dicts(
        app.build_report_csv(rows, [], decisions, SESSION_KEY, tenants)
    )}
    assert by_row[2]["session_approved_total_inr"] == "16000"
    assert by_row[2]["remaining_rent_inr"] == "0"
    assert by_row[2]["excess_inr"] == "8000"
    assert "Duplicate-looking" in by_row[2]["duplicate_or_validation_warnings"]


def test_report_reassignment_and_reversal_updates(demo_engine):
    _model, _state, tenants = demo_engine
    rows = _session_rows()
    sneha = _tenant(tenants, "Sneha Agarwal")
    priya = _tenant(tenants, "Priya Shekhawat")

    decisions = app.record_decision({}, f"{SESSION_KEY}-row2", "approve", sneha["id"])
    first = _report_dicts(app.build_report_csv(rows, [], decisions, SESSION_KEY, tenants))[0]
    assert first["selected_tenant_name"] == "Sneha Agarwal"

    # Reassignment: approving a different tenant for the same row replaces it.
    decisions = app.record_decision(decisions, f"{SESSION_KEY}-row2", "approve", priya["id"])
    reassigned = _report_dicts(app.build_report_csv(rows, [], decisions, SESSION_KEY, tenants))[0]
    assert reassigned["selected_tenant_name"] == "Priya Shekhawat"
    assert reassigned["opening_monthly_rent_inr"] == "12000"
    assert reassigned["remaining_rent_inr"] == "6000"

    # Reversal: flagging the row clears the selected-tenant balances again.
    decisions = app.record_decision(decisions, f"{SESSION_KEY}-row2", "reject")
    reversed_row = _report_dicts(app.build_report_csv(rows, [], decisions, SESSION_KEY, tenants))[0]
    assert reversed_row["status"] == "flagged"
    assert reversed_row["selected_tenant_name"] == ""
    assert reversed_row["session_approved_total_inr"] == ""


def test_report_includes_invalid_rows(demo_engine):
    _model, _state, tenants = demo_engine
    rows, problems = app.load_transactions(
        csv_text(
            "2026-01-03,6000.50,Sneha Agarwal,sneha3667@okicici,rent,REFBAD",
            "2026-01-03,6000,Sneha Agarwal,sneha3667@okicici,rent,REFOK",
        )
    )
    by_row = {int(r["row_number"]): r for r in _report_dicts(
        app.build_report_csv(rows, problems, {}, SESSION_KEY, tenants)
    )}
    assert by_row[2]["status"] == "invalid"
    assert by_row[2]["amount_inr"] == "6000.50"  # raw value preserved, not truncated
    assert "whole number of rupees" in by_row[2]["duplicate_or_validation_warnings"]
    assert by_row[3]["status"] == "pending"
    assert app.report_summary(rows, problems, {}, SESSION_KEY)["invalid"] == 1


def test_report_export_after_fresh_session(demo_engine):
    _model, _state, tenants = demo_engine
    rows = _session_rows()
    out = app.build_report_csv(rows, [], {}, SESSION_KEY, tenants)
    report_rows = _report_dicts(out)
    assert [r["status"] for r in report_rows] == ["pending", "pending"]
    assert all(r["selected_tenant_name"] == "" for r in report_rows)
    assert all(r["top_suggested_name"] == "" for r in report_rows)  # nothing invented
    # Deterministic: identical inputs produce byte-identical reports.
    assert out == app.build_report_csv(rows, [], {}, SESSION_KEY, tenants)


def test_no_persistence_after_restart(demo_engine):
    _model, _state, tenants = demo_engine
    rows = _session_rows()
    sneha = _tenant(tenants, "Sneha Agarwal")
    decisions = app.record_decision({}, f"{SESSION_KEY}-row2", "approve", sneha["id"])
    before = _report_dicts(app.build_report_csv(rows, [], decisions, SESSION_KEY, tenants))
    assert before[0]["status"] == "approved"

    # A restarted session has no decisions dict: the same rows export pending.
    after = _report_dicts(app.build_report_csv(rows, [], {}, SESSION_KEY, tenants))
    assert after[0]["status"] == "pending"
    assert after[0]["session_approved_total_inr"] == ""


def test_assessment_reports_match_repository_files():
    root = Path(__file__).resolve().parents[1]
    for name, relative in app.ASSESSMENT_DOCUMENTS.items():
        original = (root / relative).read_bytes()
        assert app.assessment_file_bytes(relative) == original
        assert app.load_assessment_document(name).encode("utf-8") == original


def test_assessment_csv_downloads_match_repository_files():
    root = Path(__file__).resolve().parents[1]
    for relative in ("data/transactions_template.csv", "data/transactions_synthetic_sample.csv"):
        assert app.assessment_file_bytes(relative) == (root / relative).read_bytes()
    rows, problems = app.load_transactions(
        app.assessment_file_bytes("data/transactions_synthetic_sample.csv").decode("utf-8")
    )
    assert problems == []
    assert len(rows) == 11


def test_github_url_is_configuration_only_not_invented():
    url = app.github_repo_url()
    # No remote is configured locally, so the hub must not invent a URL.
    assert url == "" or url.startswith("https://github.com/")
    assert app.github_readme_url() == (f"{url}/blob/main/README.md" if url else "")


def _two_row_apptest():
    from streamlit.testing.v1 import AppTest

    text = csv_text(
        "2026-01-03,6000,Sneha Agarwal,sneha3667@okicici,rent,REFS1",
        "2026-01-04,6000,Sneha Agarwal,sneha3667@okicici,rent,REFS2",
    )
    at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=120)
    at.session_state["demo_csv_text"] = text
    at.session_state["demo_csv_name"] = "two.csv"
    at.session_state["last_csv_text"] = text
    at.run()
    assert list(at.exception) == []
    return at


def test_approving_row2_preserves_row4_selection_and_checkbox():
    # Row indices in AppTest: radio[0]=Row2 candidate, radio[1]=Row3 candidate
    # (the sidebar Workspace radio is last), checkbox[1]=Row3 confirm,
    # button[1]=Row2 Approve, button[3]=Row3 Approve.
    at = _two_row_apptest()
    sneha_option = at.radio[1].options[1]
    at.radio[1].set_value(sneha_option)
    at.run()
    at.checkbox[1].set_value(True)
    at.run()
    assert at.button[3].proto.disabled is False

    at.radio[0].set_value(at.radio[0].options[1])
    at.run()
    at.checkbox[0].set_value(True)
    at.run()
    at.button[1].click().run()

    assert list(at.exception) == []
    assert at.radio[1].value == sneha_option
    assert at.checkbox[1].value is True
    assert at.button[3].proto.disabled is False
    decisions = at.session_state["decisions"]
    assert list(decisions.values())[0]["action"] == "approved"


def test_flagging_row2_preserves_row4_selection_and_checkbox():
    at = _two_row_apptest()
    sneha_option = at.radio[1].options[1]
    at.radio[1].set_value(sneha_option)
    at.run()
    at.checkbox[1].set_value(True)
    at.run()
    assert at.button[3].proto.disabled is False

    at.checkbox[0].set_value(True)
    at.run()
    at.button[2].click().run()  # Row2 "Flag as not rent / cannot identify"

    assert list(at.exception) == []
    assert at.radio[1].value == sneha_option
    assert at.checkbox[1].value is True
    assert at.button[3].proto.disabled is False
    decisions = at.session_state["decisions"]
    assert list(decisions.values())[0]["action"] == "not_rent_or_unidentified"


def test_hub_switch_preserves_selection_and_checkbox():
    at = _two_row_apptest()
    sneha_option = at.radio[0].options[1]
    at.radio[0].set_value(sneha_option)
    at.run()
    at.checkbox[0].set_value(True)
    at.run()
    assert at.button[1].proto.disabled is False

    at.radio[-1].set_value("Assessment Hub")
    at.run()
    assert list(at.exception) == []
    at.radio[-1].set_value("Reconciliation")
    at.run()

    assert list(at.exception) == []
    assert at.radio[0].value == sneha_option
    assert at.checkbox[0].value is True
    assert at.button[1].proto.disabled is False
    at.button[1].click().run()
    decisions = at.session_state["decisions"]
    assert list(decisions.values())[0]["action"] == "approved"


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
