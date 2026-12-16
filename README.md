# TenantEase payment matching: Cynbit AI/ML Engineer Intern task

Matches incoming UPI and bank credits to tenants. Confident matches are auto-posted and the rest go to a review queue.

| Deliverable | File |
|---|---|
| AI Opportunity Report | [docs/opportunity_report.md](docs/opportunity_report.md) |
| Proof of concept | [reconcile.py](reconcile.py) |
| Technical Approach Report | [docs/technical_approach.md](docs/technical_approach.md) |

## Run
Python 3.10+

    pip install -r requirements.txt
    python reconcile.py --demo
    pytest

## Results (synthetic data)
| Method | Auto-posted | Precision |
|---|---|---|
| Exact-match rules | 55.2% | 99.3% |
| Hand-written scorecard | 98.2% | 99.6% |
| Model with review queue | 95.3% | 100.0% |

These are not real-world accuracy figures. See the limitations in the technical report.

## AI assistance
Research, code and reports were drafted with Claude (Anthropic).
