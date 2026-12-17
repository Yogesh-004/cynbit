# TenantEase payment matching: Cynbit AI/ML Engineer Intern task

Matches incoming UPI and bank credits to tenants. Confident matches are auto-posted and the rest go to a review queue.

| Deliverable | File |
|---|---|
| AI Opportunity Report | [docs/opportunity_report.md](docs/opportunity_report.md) |
| Proof of concept | [reconcile.py](reconcile.py) |
| Technical Approach Report | [docs/technical_approach.md](docs/technical_approach.md) |

## Run
Python 3.9+ (tested on Python 3.9.13)

    pip install -r requirements.txt
    python reconcile.py --demo
    pytest

## Streamlit suggestion demo (synthetic data only)

**Live demo:** https://cynbit-4u7f8e5z4jgsqpksdxqdoa.streamlit.app/

    streamlit run streamlit_app.py

Upload a CSV with the columns in `data/transactions_template.csv`
(`date,amount_inr,payer_name,payer_vpa,narration_note,bank_reference`), or load
`data/transactions_synthetic_sample.csv`. For each transaction the demo shows
Top-3 tenant suggestions from the existing `reconcile.py` engine, with the
uncalibrated pair scores and feature explanations. Scores are **not**
calibrated probabilities.
Selecting a candidate records nothing: approval requires the explicit
"Approve selected candidate" action, and even then only a session decision is
recorded — **the demo writes no ledger entries and never auto-posts**.
Duplicate-looking or reference-free transactions are flagged for review, not
discarded. Monthly rent only: arrears, advances, split payments and
multi-month payments are not handled. This demo has no proven real-world
accuracy; the table below is from separate offline synthetic experiments in
which simulated auto-posting was measured.

## Results (synthetic data)
| Method | Auto-posted | Precision |
|---|---|---|
| Exact-match rules | 55.2% | 99.3% |
| Hand-written scorecard | 98.2% | 99.6% |
| Model with review queue | 95.3% | 100.0% |

These are not real-world accuracy figures. See the limitations in the technical report.

## AI assistance
Research, code and reports were drafted with Claude (Anthropic).
