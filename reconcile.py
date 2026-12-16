"""TenantEase payment reconciliation PoC (synthetic data).

Matches incoming bank/UPI credits to tenants. Confident matches are auto-posted,
everything else goes to a human review queue with the top suggestions.

  python reconcile.py            # evaluate on synthetic data
  python reconcile.py --demo     # also print example decisions
"""
import argparse, random, re
from difflib import SequenceMatcher
import numpy as np
from sklearn.linear_model import LogisticRegression

FIRST = "Aarav Vivaan Aditya Arjun Sai Rohan Karan Rahul Amit Suresh Ramesh Vikas Deepak Manoj Priya Neha Pooja Anjali Kavya Divya Sneha Ritu Sunita Meena Farhan Imran Ayesha Harpreet Gurpreet Lakshmi".split()
LAST = "Sharma Verma Gupta Agarwal Jain Meena Singh Rathore Shekhawat Choudhary Yadav Saini Khan Kumar Iyer Nair".split()
HANDLES = ["okhdfcbank", "okicici", "oksbi", "ybl", "paytm"]


def make_tenants(rng, n=80):
    tenants, names = [], set()
    while len(tenants) < n:
        first, last = rng.choice(FIRST), rng.choice(LAST)
        if (first, last) in names:
            continue
        names.add((first, last))
        i = len(tenants)
        # Many tenants share the same rent: the reason amount matching fails.
        rent = rng.choice([6000, 7500, 8000, 8000, 9000, 10000, 12000])
        payer = f"{first} {last}"
        if rng.random() < 0.18:  # parent or flatmate pays
            payer = f"{rng.choice(FIRST)} {last if rng.random() < 0.6 else rng.choice(LAST)}"
        tenants.append(dict(id=i, name=f"{first} {last}", unit=f"{'ABCD'[i // 20]}{101 + i % 20}",
                            rent=rent, due=rng.choice([1, 5, 10]), payer=payer,
                            vpa=f"{payer.split()[0].lower()}{rng.randint(10, 9999)}@{rng.choice(HANDLES)}",
                            lag=rng.choice([-2, 0, 0, 1, 3, 6])))
    return tenants


def make_month(rng, tenants, month, hard=1.0):
    """One month of credits. `hard` scales how messy the narrations are."""
    txns = []
    def add(tid, amount, day, payer, vpa, note):
        name = payer.upper()
        if rng.random() < 0.20 * hard:
            name = name[:rng.randint(5, 10)]        # bank truncates the name
        if rng.random() < 0.08 * hard:
            name = ""                               # no name at all
        if rng.random() < 0.05 * hard:
            vpa = f"{rng.randint(6000000000, 9999999999)}@ybl"  # different app
        txns.append(dict(tid=tid, amount=amount, day=max(1, min(28, day)), month=month,
                         narration=f"UPI/CR/{rng.randint(10**11, 10**12 - 1)}/{name}/{vpa}/{note}"))
    for t in tenants:
        if rng.random() < 0.04:
            continue                                # did not pay
        note = rng.choice(["", "", "payment", "UPI", "rent"])
        if rng.random() < 0.30 / hard:
            note = rng.choice([f"rent {t['unit']}", f"{t['unit'][0]}-{t['unit'][1:]} rent", f"flat {t['unit'][1:]}"])
        day = t["due"] + t["lag"] + rng.randint(-2, 3)
        r = rng.random()
        if r < 0.07:                                # two instalments
            first = rng.choice([3000, 4000, 5000])
            add(t["id"], first, day, t["payer"], t["vpa"], note)
            add(t["id"], t["rent"] - first, day + rng.randint(3, 9), t["payer"], t["vpa"], note)
        else:
            extra = rng.randint(2, 18) * 50 if r < 0.22 else 0   # electricity/water
            add(t["id"], t["rent"] + extra, day, t["payer"], t["vpa"], note)
    for _ in range(int(len(tenants) * 0.12)):       # credits that are NOT rent
        p = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        add(None, rng.choice([500, 1500, 6000, 8000, 10000, rng.randint(100, 20000)]),
            rng.randint(1, 28), p, f"{p.split()[0].lower()}{rng.randint(1, 999)}@oksbi",
            rng.choice(["", "refund", "UPI", "loan return"]))
    rng.shuffle(txns)
    return sorted(txns, key=lambda x: x["day"])


def parse(narration):
    _, _, _, name, vpa, note = narration.split("/", 5)
    return name, vpa.lower(), note.upper()


def similarity(a, b):
    """Name similarity that tolerates truncation."""
    a, b = a.upper().strip(), b.upper().strip()
    if not a:
        return 0.0
    if len(a) >= 5 and b.startswith(a):
        return 0.95
    return SequenceMatcher(None, a, b).ratio()


def unit_hit(note, unit):
    clean = re.sub(r"[^A-Z0-9]", "", note)
    if unit in clean:
        return 1.0
    return 0.6 if re.search(rf"FLAT\s*{unit[1:]}\b", note) else 0.0


class State:
    """What the system knows from the ledger and earlier postings."""
    def __init__(self):
        self.vpas, self.payers, self.paid = {}, {}, {}

    def learn(self, txn, tid):
        name, vpa, _ = parse(txn["narration"])
        self.vpas.setdefault(vpa, set()).add(tid)
        if name:
            self.payers.setdefault(tid, set()).add(name)
        key = (tid, txn["month"])
        self.paid[key] = self.paid.get(key, 0) + txn["amount"]


FEATURES = ["name_sim", "learned_payer_sim", "known_vpa", "unit_in_note", "exact_due",
            "due_plus_utilities", "part_of_due", "already_settled", "days_from_due"]


def features(txn, t, state):
    name, vpa, note = parse(txn["narration"])
    paid = state.paid.get((t["id"], txn["month"]), 0)
    due = t["rent"] - paid if paid < t["rent"] else 0
    amt = txn["amount"]
    return [similarity(name, t["name"]),
            max((similarity(name, p) for p in state.payers.get(t["id"], ())), default=0.0),
            float(t["id"] in state.vpas.get(vpa, ())),
            unit_hit(note, t["unit"]),
            float(amt == due),
            float(0 < due < amt <= due + 1000),
            float(0 < amt < due),
            float(due == 0),
            min(abs(txn["day"] - t["due"]), 15) / 15]


def train(months, tenants):
    state, X, y = State(), [], []
    for txns in months:
        for x in txns:
            for t in tenants:
                X.append(features(x, t, state))
                y.append(int(x["tid"] == t["id"]))
            if x["tid"] is not None:
                state.learn(x, x["tid"])
    return LogisticRegression(max_iter=2000).fit(np.array(X), y), state


def rank(model, txn, tenants, state):
    p = model.predict_proba(np.array([features(txn, t, state) for t in tenants]))[:, 1]
    order = np.argsort(-p)
    top, second = p[order[0]], p[order[1]]
    confidence = top * top / (top + second + 1e-12)   # penalise close runners-up
    return confidence, [(tenants[i], float(p[i])) for i in order[:3]]


def baseline_exact(txn, tenants, state):
    """Unit number in the note, else a unique exact rent + name match."""
    name, _, note = parse(txn["narration"])
    hits = [t for t in tenants if unit_hit(note, t["unit"]) == 1.0]
    if not hits:
        hits = [t for t in tenants if t["rent"] == txn["amount"] and name == t["name"].upper()]
    return hits[0]["id"] if len(hits) == 1 else None


def baseline_rules(txn, tenants, state):
    """A careful hand-written scorecard, including memory of past payer IDs."""
    weights = [3, 2, 4, 4, 2, 1, 0.5, -2, -0.5]
    s = sorted(((float(np.dot(weights, features(txn, t, state))), t["id"]) for t in tenants), reverse=True)
    return s[0][1] if s[0][0] >= 5 and s[0][0] - s[1][0] >= 1 else None


def run(months, tenants, state, decide):
    """Replay months in order. Reviewed items are assumed to be resolved correctly."""
    state = State() if state is None else state
    out = []
    for txns in months:
        for x in txns:
            guess = decide(x, tenants, state)
            out.append((x, guess))
            truth = guess if guess is not None else x["tid"]   # wrong auto-posts stay wrong
            if truth is not None:
                state.learn(x, truth)
    return out


def score(out):
    rent = [1 for x, _ in out if x["tid"] is not None]
    posted = [(x, g) for x, g in out if g is not None]
    right = sum(x["tid"] == g for x, g in posted)
    return dict(auto=right / len(rent), precision=right / max(1, len(posted)),
                wrong=(len(posted) - right) / len(out))


def copy_state(s):
    c = State()
    c.vpas = {k: set(v) for k, v in s.vpas.items()}
    c.payers = {k: set(v) for k, v in s.payers.items()}
    c.paid = dict(s.paid)
    return c


def experiment(seed, target=0.995):
    rng = random.Random(seed)
    tenants = make_tenants(rng)
    train_m = [make_month(rng, tenants, m) for m in range(6)]
    val_m = [make_month(rng, tenants, m) for m in range(6, 9)]
    test_m = [make_month(rng, tenants, m) for m in range(9, 12)]
    model, state = train(train_m, tenants)

    def model_at(th):
        def decide(x, ts, s):
            conf, top = rank(model, x, ts, s)
            return top[0][0]["id"] if conf >= th else None
        return decide

    # Lowest threshold that meets the precision target on validation months.
    for th in [0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.98]:
        val_state = copy_state(state)
        if score(run(val_m, tenants, val_state, model_at(th)))["precision"] >= target:
            break
    after_val = copy_state(state)
    run(val_m, tenants, after_val, model_at(th))

    res = {}
    for label, fn in [("Exact-match rules", baseline_exact), ("Hand-written scorecard", baseline_rules),
                      ("Model + review queue", model_at(th))]:
        res[label] = score(run(test_m, tenants, copy_state(after_val), fn))
    res["Model, no history (cold start)"] = score(run(test_m, tenants, None, model_at(th)))
    r2 = random.Random(seed + 999)
    hard_m = [make_month(r2, tenants, m, hard=2.0) for m in range(9, 12)]
    res["Model, messier data (2x noise)"] = score(run(hard_m, tenants, copy_state(after_val), model_at(th)))
    return res, th, (model, after_val, tenants, test_m)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--seeds", type=int, default=10)
    args = ap.parse_args()
    runs = [experiment(s) for s in range(args.seeds)]
    print(f"Test = 3 unseen months, mean over {args.seeds} synthetic portfolios of 80 tenants")
    print(f"{'':34}{'auto-posted':>12}{'precision':>11}{'wrong/all credits':>19}{'worst precision':>17}")
    for k in runs[0][0]:
        v = {m: np.mean([r[0][k][m] for r in runs]) for m in ("auto", "precision", "wrong")}
        worst = min(r[0][k]["precision"] for r in runs)
        print(f"{k:34}{v['auto']:12.1%}{v['precision']:11.1%}{v['wrong']:19.2%}{worst:17.1%}")
    print("thresholds chosen:", [r[1] for r in runs])
    model, state, tenants, test_m = runs[0][2]
    print("weights:", {f: round(float(w), 1) for f, w in zip(FEATURES, model.coef_[0])})
    if args.demo:
        th, shown = runs[0][1], {True: 0, False: 0}
        for x in test_m[0]:
            conf, top = rank(model, x, tenants, state)
            auto = bool(conf >= th)
            if shown[auto] < 3:
                shown[auto] += 1
                print(f"\n{x['narration']}  Rs {x['amount']}")
                print("  AUTO-POST" if auto else "  REVIEW", [(t["unit"], t["name"], round(p, 2)) for t, p in top])
            if x["tid"] is not None:
                state.learn(x, x["tid"])
