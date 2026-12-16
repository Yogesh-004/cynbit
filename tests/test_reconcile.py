import random

import reconcile as r


def test_parse_keeps_slashes_in_note():
    assert r.parse("UPI/CR/1/ASHA/Asha@ybl/rent a/101") == ("ASHA", "asha@ybl", "RENT A/101")


def test_similarity_handles_truncated_and_missing_names():
    assert r.similarity("PRIYA SHA", "Priya Sharma") == 0.95
    assert r.similarity("", "Priya Sharma") == 0.0


def test_unit_hit():
    assert r.unit_hit("B-104 RENT", "B104") == 1.0
    assert r.unit_hit("FLAT 104", "B104") == 0.6
    assert r.unit_hit("RENT", "B104") == 0.0


def test_part_payment_reduces_balance_due():
    tenant = dict(id=1, name="Asha Jain", unit="A101", rent=8000, due=5)
    txn = dict(narration="UPI/CR/1/ASHA JAIN/asha@ybl/", amount=5000, day=8, month=0)
    state = r.State()
    state.learn(dict(txn, amount=3000), 1)
    f = dict(zip(r.FEATURES, r.features(txn, tenant, state)))
    assert f["exact_due"] == 1.0
    assert f["known_vpa"] == 1.0


def test_data_is_reproducible():
    def month():
        rng = random.Random(7)
        return r.make_month(rng, r.make_tenants(rng), 0)
    assert month() == month()
