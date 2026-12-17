# AI Opportunity & Product Research Report: TenantEase Intelligent Rent Reconciliation

**Prepared for:** Cynbit Technologies · **Subject:** TenantEase (rent & tenant management)
**Date:** 17 December 2026 · **Status:** Research and implementation proposal based on a working proof of concept
**Companion document:** *AI/ML Technical Research & Implementation Blueprint* (`technical_approach.md`)

> **How to read this report.** Statements are tagged by evidence class: **[Published evidence]** (sourced), **[Engineering recommendation]** (our judgement), **[Assumption]** (illustrative input, not measured), **[Proposed target]** (acceptance criterion to be validated), **[Experiment required]** (not yet established for Cynbit customers). Nothing in this report presents synthetic PoC results as real-world accuracy.

## Contents

1. [Executive summary](#1-executive-summary)
2. [Industry and operational problem](#2-industry-and-operational-problem)
3. [AI opportunity landscape for Cynbit](#3-ai-opportunity-landscape-for-cynbit)
4. [Proposed product: Intelligent Rent Reconciliation](#4-proposed-product-intelligent-rent-reconciliation)
5. [Competitive and alternative approach analysis](#5-competitive-and-alternative-approach-analysis)
6. [Business case](#6-business-case)
7. [Product roadmap](#7-product-roadmap)
8. [Risk and governance](#8-risk-and-governance)
9. [Assumptions and unverified claims register](#9-assumptions-and-unverified-claims-register)
10. [Bibliography](#10-bibliography)

---

## 1. Executive summary

**Business problem.** When tenants pay rent by direct bank transfer or UPI to a landlord's account — rather than through a payment link — someone must decide, for every credit, which tenant and rent period it belongs to. Narrations are often truncated, payer names differ from tenant names (relatives and flatmates pay), many tenants owe identical rent amounts, and references are frequently missing. Staff do this matching by hand, transaction by transaction. **[Published evidence]** NPCI publishes monthly UPI product statistics (volume and value) through its official statistics portal [S1]; the *share* of studies' rent collected by direct transfer is not published and must be measured with Indian landlords before investment is committed **[Experiment required]**.

**Proposed AI opportunity.** Rank, for each incoming credit, the likely tenant + rent-period candidates; explain the ranking in terms a reviewer can check; and route everything uncertain to a human. The system proposes, a person disposes. **[Engineering recommendation]**

**Why it matters.** Reminders, arrears letters and the rent ledger are only as correct as the matching underneath them. A wrong match is not a cosmetic error: it sends a payment reminder to a tenant who has paid, or credits one tenant with another's money. The matching step is also the bottleneck that keeps rent ledgers stale — so automating the *suggestion* (never the posting) attacks the highest-friction, highest-frequency task first.

**Recommended first product.** *Intelligent Rent Reconciliation for TenantEase* in suggestion-only form: CSV/bank-feed import → validation and duplicate flagging → Top-3 ranked candidates with evidence → explicit human approve/flag → session balances and a downloadable closeout report. A working version of exactly this exists today as the TenantEase Streamlit demo (synthetic data only). **[Engineering recommendation]**

**Expected value and major risks.** Value is primarily time saved on manual matching plus fewer wrong-reminder incidents; §6 provides a transparent formula with clearly-labelled illustrative scenarios — **no measured Cynbit savings are claimed**. Major risks: false matches posted to the wrong tenant (mitigated by human approval), learning from a biased synthetic generator instead of real data (mitigated by labelled-data discovery in months 0–3), privacy obligations for bank-statement data (DPDP Act assessment required [S2]), and adoption risk if most collections already flow through payment links where matching is trivial.

## 2. Industry and operational problem

### 2.1 What manual reconciliation looks like today

For direct-transfer rent collection, the operator's recurring work is:

| Pain point | Mechanism | Consequence |
|---|---|---|
| Fragmented transaction information | Credits arrive split across bank statements and UPI apps; formats differ per bank | Re-keying and format handling before matching even starts |
| Unstructured payer descriptions | Narrations truncate names, omit flat/unit numbers, or carry free-text notes | Name evidence is partial or absent |
| Missing/inconsistent references | Many UPI credits carry no usable flat/reference field | Amount becomes the only signal — and amounts collide |
| Payer ≠ tenant | Parents, flatmates or employers are frequent payers | Exact name matching fails on legitimate payments |
| Duplicate-looking transactions | Same amount/date/payer with different or missing references | Risk of double-counting or wrongly discarding a real payment |
| Partial & delayed payments | Instalments, utilities added to rent, payments days after the due date | Single-amount matching breaks; balances need care |
| Manual exception investigation | Every ambiguous credit needs a human to cross-check ledger, history and the tenant | Queue grows with portfolio size; errors surface as wrong reminders |

**[Published evidence]** UPI transaction volumes and values are published monthly by NPCI [S1] — direct-transfer rent is necessarily a subset of that flow, but the rent-specific share is not a published statistic we could verify; any figure would be invented, so this report does not use one. **[Experiment required]** Discovery interviews and anonymised statement samples from landlords are required to measure: (a) share of rent received by direct transfer vs gateway/cash, (b) minutes spent per 100 payments today, (c) correction/reminder-error rates. Until then, all sizing in §6 is assumption-driven.

### 2.2 Why automation vendors do not close this gap

Where rent is collected through a payment link/gateway, the payment is already bound to a tenant at checkout — no matching problem exists. The residual problem is specifically **direct transfers into a landlord account/UPI ID**, where the only evidence is the credit's amount, date, payer string, VPA and any note/reference. That is the segment this proposal targets, and it is also the segment where an explainable candidate-ranking system (not a black-box auto-poster) fits the risk profile.

## 3. AI opportunity landscape for Cynbit

Scoring: 1–5, **5 = most favourable** (for effort, 5 = least effort; for risk, 5 = lowest operational risk). Scores are **[Engineering recommendation]** judgements for prioritisation discussion, not measurements.

| Opportunity | Business impact | Tech. feasibility | Data availability today | Effort (5=easy) | Operational safety (5=safe) | Time to value | Total |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Payment-to-tenant matching (suggestion + human approval)** | 5 | 5 | 4 | 4 | 4 | 5 | **27** |
| Bank statement / document intelligence (extraction) | 4 | 3 | 2 | 2 | 3 | 2 | 16 |
| Duplicate & anomaly detection | 3 | 4 | 3 | 3 | 4 | 4 | 21 |
| Partial-payment & arrears allocation | 4 | 2 | 2 | 2 | 2 | 2 | 14 |
| Intelligent exception investigation (copilot summaries) | 3 | 3 | 2 | 3 | 3 | 3 | 17 |
| Reconciliation reporting automation | 3 | 5 | 5 | 5 | 5 | 5 | 28* |
| Tenant payment-behaviour analytics | 2 | 3 | 1 | 3 | 3 | 2 | 14 |
| Rent-collection forecasting | 2 | 3 | 1 | 3 | 3 | 2 | 14 |

\* Reporting automation scores high only because the PoC already produces a session CSV; on its own it has low standalone value — it is a *component* of the matching product, not a separate opportunity.

**Why payment matching is first.** (1) It is **verifiable**: every suggestion is right or wrong against a human decision, producing labelled data from day one. (2) It **generates its own training data**: each approval/rejection is a label for the next model iteration. (3) It is **deployable without bank integration**: CSV import works today; feeds are an optimisation later. (4) Risk is **containable**: suggestion-only mode cannot mis-post money. (5) It is a **prerequisite** for the others: anomaly detection, arrears allocation and behaviour analytics all presume payments are correctly attributed first. Alternatives either need long histories Cynbit does not yet have (analytics, forecasting), carry allocation/accounting risk (partial/arrears), or depend on document pipelines that only matter once matching volume justifies them (extraction).

## 4. Proposed product: Intelligent Rent Reconciliation

**Target users.** Landlords and property managers using TenantEase who collect rent by direct bank/UPI transfer; secondarily, Cynbit's own services team delivering reconciliation automation to clients.

**User journey (current PoC → product).** Upload transactions → validate (whole-rupee amounts, parseable dates; invalid rows reported, never silently dropped) → review ranked Top-3 tenant suggestions with evidence → explicitly approve or flag each transaction → session balances update for later rows → download closeout CSV.

**Inputs / outputs.** *Inputs:* transaction rows (date, amount, payer name, VPA/UPI ID, note, bank reference), tenant/unit master data, opening monthly rent per lease. *Outputs:* ranked candidates with uncalibrated pair scores, margin and feature evidence; session-approved totals and remaining rent; a downloadable session report. **No ledger entries are written by the PoC.**

**Existing PoC capabilities (verified in the running demo).** Generic CSV template + synthetic sample; pairwise logistic-regression ranking over the features in §5 of the technical blueprint; duplicate-looking and missing-reference flagging; fractional-amount rejection; explicit approve/flag with session-only state that drives later rows' already-settled features; deterministic closeout CSV reflecting latest decisions (including reassignment/reversal).

**Future capabilities (not implemented — do not read as available).** Bank-feed/statement-PDF ingestion, multi-charge ledgers with arrears/advance allocation, persistent audit log, authentication and multi-tenant isolation, monitored shadow-mode evaluation, and only then restricted auto-posting.

**Human approval requirements.** Every posting decision requires an explicit human action in the PoC and in the proposed suggestion-only and human-approved stages. Auto-posting, if ever introduced, is a later gated stage (§7 of the blueprint), never a default.

**Integration opportunities.** TenantEase ledger (approved matches only), reminder workflows, bank/UPI statement feeds, document storage for source statements, and reuse of the same matching pattern for fees/invoices in Cynbit services engagements.

## 5. Competitive and alternative approach analysis

No method below is universally best; suitability depends on data volume, label availability and error costs. (Technical detail: blueprint §5.)

| Approach | When it is useful | Limitations |
|---|---|---|
| **Deterministic rules** (exact reference/VPA/unit) | Highest-precision first pass; exact identifiers are near-decisive when present | Brittle on truncated names/missing references; coverage ceiling |
| **Weighted scorecard** (hand-tuned weights) | Cold start with no labels; transparent; strong baseline in our synthetic experiments | Weights are opinion until tuned on labelled data; maintenance burden |
| **Supervised pairwise ranking (logistic regression)** | Small labelled sets; interpretable coefficients; currently implemented PoC model | Linear boundaries; needs calibration work before probabilities are shown |
| **Probabilistic record linkage** (Fellegi–Sunter family [S4]) | Explainable match evidence with incomplete identifiers; unsupervised variants need no labels | Threshold/parameter estimation effort; pairwise independence assumptions need care |
| **Gradient-boosted tree rankers** | Non-linear feature interactions on tabular data; strong tabular performance generally [S5][S10] | Needs more labelled data, hyperparameter care, drift monitoring; less transparent |
| **Text similarity / embeddings** | Noisy free-text payer names/notes where string metrics fail [S6] | Cost/latency and explainability overhead; unjustified for short structured fields |
| **LLM extraction / exception summaries** | Messy documents (PDF statements) and human-facing investigation summaries | Extraction must be schema-validated; **never** an authoritative posting mechanism [Engineering recommendation] |

**[Engineering recommendation]** Sequence: rules + scorecard baselines → pairwise logistic regression (current) → calibrated probabilities only after validation → gradient-boosted challenger once labelled data is sufficient → embeddings/LLM only where a measured error class justifies them.

## 6. Business case

### 6.1 ROI framework (all variables to be measured in discovery)

| Variable | Meaning | How to measure |
|---|---|---|
| `N` | Transactions reconciled per month | TenantEase/bank exports |
| `t_before`, `t_after` | Operator minutes per transaction, before vs with assisted matching (incl. review of uncertain items) | Time-and-motion sampling in pilot |
| `w` | Loaded operator cost (₹/hour) | Finance assumption per customer segment |
| `r` | Share of transactions needing human review under the system | Shadow-mode evaluation |
| `e` | Cost per wrong posting/reminder incident (staff time + tenant friction) | Support/operations log |
| `C_run` | Monthly run cost (support, compute, model monitoring) | Platform costing |

Monthly net benefit ≈ `N · (t_before − t_after)/60 · w  −  C_run  −  Δerror_cost`, where `Δerror_cost` credits avoided wrong-reminder incidents at rate `e`. If `t_after ≥ t_before` (e.g. review burden too high), the benefit is negative — the formula is deliberately capable of saying *don't build it*.

### 6.2 Illustrative scenarios — **[Assumption]**, not measured Cynbit results

| Input (assumed) | Conservative | Base | Optimistic |
|---|---:|---:|---:|
| `N` transactions/month | 500 | 1,000 | 5,000 |
| `t_before` | 4 min | 4 min | 4 min |
| `t_after` (incl. review) | 2.5 min | 1.2 min | 0.8 min |
| `w` | ₹400/hr | ₹600/hr | ₹800/hr |
| Gross time saving | ₹2,500/mo | ₹28,000/mo | ₹213,333/mo |
| `C_run` (assumed) | ₹5,000/mo | ₹8,000/mo | ₹20,000/mo |
| **Illustrative net** | **−₹2,500/mo** | **+₹20,000/mo** | **+₹193,333/mo** |

Reading: at small portfolios or high review burden the product does not pay for itself — the pilot must measure `t_after` and review rate before pricing. One-off adoption costs (discovery, labelling effort, TenantEase integration) are engineering estimates in the roadmap (§7), likewise **[Assumption]** until scoped.

## 7. Product roadmap

### Months 0–3 — Validate data, improve matching, build labelled evaluation
- **Deliverables:** landlord discovery (share of direct transfers, minutes/100 payments); anonymised statement corpus; labelled dataset (human decisions as labels, tenant/time-aware splits); tuned baselines (rules/scorecard/LR) evaluated per blueprint §7; improved candidate generation that never excludes the correct tenant.
- **Dependencies:** customer access to statements; consent & retention terms.
- **Risks:** direct-transfer share too low → stop/pivot (see §8 kill criteria).
- **Acceptance criteria [Proposed targets]:** labelled set covering ≥3 rent cycles; measured `t_after` and review rate from shadow mode; Precision@1 and Recall@3 reported with confidence intervals on a held-out period.

### Months 3–6 — Harden the workflow
- **Deliverables:** statement/PDF extraction pipeline with confidence-based review; partial-payment handling with explicit allocation rules; duplicate/anomaly detection tuned on labelled duplicates; persistent audit log + reversible postings in TenantEase.
- **Dependencies:** months 0–3 labels; TenantEase ledger API.
- **Risks:** extraction errors on messy PDFs; allocation disputes.
- **Acceptance criteria [Proposed targets]:** extraction field accuracy measured against source documents; duplicate-detection precision/recall reported; **shadow-mode precision target ≥99.5%** on a pre-registered held-out set before any assisted posting (target, not a current claim).

### Months 6–12 — Controlled production
- **Deliverables:** monitored production workflows (drift, calibration, incident runbooks); bank-feed integrations; behaviour analytics/forecasting *only if* history depth justifies them; restricted auto-posting for a narrow, high-precision slice with one-click rollback.
- **Dependencies:** sustained precision/calibration evidence; legal sign-off (§8).
- **Risks:** drift after portfolio changes; automation surprises.
- **Acceptance criteria [Proposed targets]:** calibration error within pre-set bounds on rolling holdouts; wrong-posting rate at/below target with automatic rollback triggers; operator time saving measured ≥ business-case base case.

## 8. Risk and governance

| Risk | Impact | Mitigation (engineering) |
|---|---|---|
| False match posted to wrong tenant | Wrong reminders, ledger corruption | Suggestion-only first; explicit approval; reversible entries; shadow gate before any auto-posting |
| Duplicate approvals | Double-counted rent | Duplicate/reference flags; idempotency keys per posting (proposed); already-paid session warnings |
| Privacy & consent (bank data is personal data) | Legal exposure, trust loss | Consent, minimisation, encryption, retention limits — **[Experiment required]** legal assessment of DPDP applicability [S2] |
| Data leakage (model/features) | Cross-tenant contamination | Tenant/time-aware splits; per-landlord isolation in production design |
| Model drift | Silent quality decay | Rolling holdout evaluation, calibration monitoring, rollback triggers |
| Human override / automation bias | Rubber-stamping suggestions | Evidence-first UI, margin display, periodic blind checks |
| Auditability gaps | Disputes unresolvable | Append-only decision audit (proposed); session CSV in PoC is *not* an audit log |
| Access control failures | Cross-customer exposure | AuthN/Z and tenant isolation required before any multi-customer deployment |
| Incident handling | Slow recovery from bad postings | Reversal tooling, incident runbook, kill-switch back to suggestion-only |

**Regulatory applicability — requires legal and organisational assessment.** The DPDP Act, 2023 [S2] and CERT-In's 2022 directions under the IT Act [S3] set obligations whose precise applicability to a SaaS provider of Cynbit's profile must be confirmed by counsel; RBI/NPCI rules bind regulated payment-system participants and banks — **this report does not claim Cynbit is such an entity**, and no production launch should assume either full applicability or full exemption without that assessment.

**Kill criteria [Engineering recommendation].** Stop or pivot if discovery finds: direct transfers are a small minority of collections; measured review burden erases time savings; or labelled precision at acceptable coverage cannot approach the proposed shadow target after two model iterations.

## 9. Assumptions and unverified claims register

| # | Statement | Class | Where used |
|---|---|---|---|
| A1 | Minutes/transaction and loaded cost figures in §6.2 | Assumption | Illustrative ROI only |
| A2 | Share of rent paid by direct transfer | Unverified | Sizing; discovery required (§2) |
| A3 | ≥99.5% shadow precision as a gate | Proposed target | Roadmap acceptance, not a result |
| A4 | Effort ranges in roadmap/blueprint | Assumption | Planning, to be scoped |
| A5 | Competitor capabilities | Vendor claims only | §2.2; not independently tested |
| A6 | Synthetic PoC benchmarks (95.3% etc.) | Synthetic experiment | Offline simulation only; generator written by the author — see limitations |

## 10. Bibliography

Accessed 17 December 2026 unless stated otherwise. “Supports” = the recommendation/statement in this report that relies on the source.

- **[S1]** National Payments Corporation of India (NPCI). *UPI Product Statistics* (monthly volume/value statistics portal). https://www.npci.org.in/what-we-do/upi/product-statistics — Supports: UPI scale is published monthly by NPCI; current figures should be taken from the portal, not frozen into reports.
- **[S2]** Government of India / MeitY. *The Digital Personal Data Protection Act, 2023*. https://www.meity.gov.in/static/uploads/2024/02/Digital-Personal-Data-Protection-Act-2023.pdf — Supports: privacy/consent/retention must be legally assessed before handling bank-statement personal data.
- **[S3]** CERT-In (Indian Computer Emergency Response Team). *Directions under Section 70B of the IT Act, 28 April 2022* (incident reporting and log-retention directions). https://www.cert-in.org.in/ — Supports: incident-handling/logging are design requirements to assess with counsel; applicability to Cynbit is not asserted.
- **[S4]** Linacre, R. et al. (2022). *Splink: Free software for probabilistic record linkage at scale.* International Journal of Population Data Science, 7(3). https://doi.org/10.23889/ijpds.v7i3.1794 — Supports: probabilistic linkage (Fellegi–Sunter family) as a credible alternative/complement to supervised ranking.
- **[S5]** Chen, T. & Guestrin, C. (2016). *XGBoost: A Scalable Tree Boosting System.* KDD '16. https://arxiv.org/abs/1603.02754 — Supports: gradient-boosted trees as the challenger model class for tabular pairwise features.
- **[S6]** Reimers, N. & Gurevych, I. (2019). *Sentence-BERT: Sentence Embeddings using Siamese BERT-Networks.* EMNLP 2019. https://arxiv.org/abs/1908.10084 — Supports: embeddings only where free-text similarity search is measured to help.
- **[S7]** Niculescu-Mizil, A. & Caruana, R. (2005). *Predicting Good Probabilities with Supervised Learning.* ICML 2005. https://www.cs.cornell.edu/~alexn/papers/calibration.icml05.crc.rev3.pdf — Supports: calibrate before displaying probabilities; calibrator must be fit on held-out data.
- **[S8]** Guo, C., Pleiss, G., Sun, Y. & Weinberger, K. Q. (2017). *On Calibration of Modern Neural Networks.* ICML 2017. https://arxiv.org/abs/1706.04599 — Supports: temperature scaling as a low-parameter calibration option.
- **[S9]** scikit-learn developers. *Probability calibration* (User Guide §1.16) incl. `CalibratedClassifierCV`, Brier score / log loss as proper scoring rules. https://scikit-learn.org/stable/modules/calibration.html — Supports: calibration method choice (sigmoid vs isotonic, sample-size caveats) and evaluation practice.
- **[S10]** scikit-learn developers. *HistGradientBoostingClassifier* API reference. https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.HistGradientBoostingClassifier.html — Supports: practical gradient-boosting implementation option in the existing Python stack.

*Repository originals of the pre-upgrade reports are preserved under `docs/archive/`.*
