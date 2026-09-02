"""
Repayment Modeller — engine and route tests.

The seven acceptance cases from the build brief come first (each named
``test_acceptance_N_...``), followed by guards for splits, rate events, roll-ups,
validation and the Flask routes (dispatcher, 301, embed, API).

Run:  pytest tests -q
"""
from datetime import date

import pytest

import app
import repayment_engine as rme
import repayment_pdf as rpdf

BASE = dict(loan_amount=600000, annual_rate=0.06, term_years=30, term_months=0,
            frequency="monthly", repayment_type="pi", start_date="2026-10-01")
TODAY = date(2026, 9, 2)


def run(**over):
    return rme.calculate({**BASE, **over}, today=TODAY)


def headline(result):
    return result["current"]["headline"]


def periods(result):
    return result["current"]["periods"]


# ─────────────────────────────────────────────────────────────────────────────
#  ACCEPTANCE TESTS (brief)
# ─────────────────────────────────────────────────────────────────────────────

def test_acceptance_1_monthly_pi_600k_6pct_30y():
    r = run()
    h, rows = headline(r), periods(r)
    assert h["repayment"] == pytest.approx(3597.30, abs=0.05)
    assert h["total_interest"] == pytest.approx(695028, abs=10)
    assert h["total_cost"] == pytest.approx(600000 + h["total_interest"], abs=0.01)
    assert h["periods"] == 360
    assert h["term"] == {"years": 30, "months": 0}
    assert h["payoff_date"] == "2056-10-01"
    assert h["monthly_equivalent"] is None
    assert rows[-1]["closing"] == 0.0
    # per-period rate is annual / 12, never an effective-annual conversion
    assert r["meta"]["periods_per_year"] == 12
    assert rows[0]["rate"] == pytest.approx(0.06 / 12)
    assert rows[0]["interest"] == pytest.approx(3000.00, abs=0.005)


def test_acceptance_2_fortnightly_shorter_term_and_less_interest():
    monthly = headline(run())
    r = run(frequency="fortnightly")            # default basis: half of the monthly repayment
    h, rows = headline(r), periods(r)
    assert r["meta"]["periods_per_year"] == 26
    assert rows[0]["rate"] == pytest.approx(0.06 / 26)
    assert rows[0]["interest"] == pytest.approx(600000 * 0.06 / 26, abs=0.005)
    assert h["repayment"] == pytest.approx(1798.65, abs=0.01)
    assert h["monthly_equivalent"] == pytest.approx(3897.08, abs=0.05)
    assert 636 <= h["periods"] <= 640
    assert h["periods"] < 26 * 30 and h["term_months"] < 360
    assert h["term"]["years"] == 24
    assert h["total_interest"] < monthly["total_interest"]
    assert h["total_interest"] == pytest.approx(546158, abs=250)
    assert rows[-1]["closing"] == 0.0


def test_acceptance_2b_fortnightly_even_basis_lands_on_exact_term():
    monthly = headline(run())
    h = headline(run(frequency="fortnightly", basis="annuity"))
    assert h["repayment"] == pytest.approx(1659.50, abs=0.01)
    assert h["periods"] == 780
    assert h["term"] == {"years": 30, "months": 0}
    assert h["payoff_date"] == "2056-10-01"
    assert h["total_interest"] == pytest.approx(694406, abs=25)
    assert h["total_interest"] < monthly["total_interest"]


def test_acceptance_3_five_year_io_then_pi_over_remaining_term():
    r = run(repayment_type="io", io_years=5)
    h, rows = headline(r), periods(r)
    assert h["io_repayment"] == pytest.approx(3000.00, abs=0.005)
    assert h["repayment"] == pytest.approx(3000.00, abs=0.005)
    assert all(row["principal"] == 0.0 for row in rows[:60])
    assert rows[59]["closing"] == 600000.0
    assert h["pi_repayment"] == pytest.approx(3865.81, abs=0.05)
    assert h["pi_repayment"] == pytest.approx(rme.pmt(600000, 0.06 / 12, 300), abs=0.01)
    assert rows[60]["scheduled"] == pytest.approx(3865.81, abs=0.05)
    assert h["periods"] == 360
    assert rows[-1]["closing"] == 0.0
    steps = h["repayment_steps"]
    assert steps[0]["label"] == "Interest only" and steps[0]["from_period"] == 1
    assert steps[1]["label"] == "Principal & interest" and steps[1]["from_period"] == 61


def test_acceptance_4_extra_100_per_month_from_period_1():
    base = headline(run())
    r = run(extra_amount=100, extra_start_month=1)
    h, rows = headline(r), periods(r)
    assert h["periods"] < 360
    assert 333 <= h["periods"] <= 337
    assert h["total_interest"] < base["total_interest"]
    assert h["total_interest"] == pytest.approx(636608, abs=60)
    assert rows[-1]["closing"] == 0.0
    assert all(row["closing"] >= 0.0 for row in rows)
    # final repayment = residual balance + that period's interest
    assert rows[-1]["payment"] == pytest.approx(rows[-2]["closing"] + rows[-1]["interest"], abs=0.01)
    # the scheduled repayment never changes; the extra sits on top of it
    assert {row["scheduled"] for row in rows} == {3597.30}
    assert all(row["extra"] == 100.0 for row in rows[:-1])
    s = r["savings"]
    assert s["interest_saved"] == pytest.approx(58423, abs=60)
    assert s["time_saved_months"] == 25
    assert s["new_payoff_date"] < base["payoff_date"]


def test_acceptance_5_full_offset_charges_no_interest_repayment_unchanged():
    r = run(offset_balance=600000)
    h, rows = headline(r), periods(r)
    assert all(row["interest"] == 0.0 for row in rows)
    assert h["repayment"] == pytest.approx(3597.30, abs=0.005)
    assert rows[0]["scheduled"] == pytest.approx(3597.30, abs=0.005)
    assert rows[0]["principal"] == pytest.approx(3597.30, abs=0.005)      # repayment fully reduces principal
    assert h["periods"] == 167
    assert h["final_payment"] == pytest.approx(2848.2, abs=1.0)
    assert rows[-1]["closing"] == 0.0
    assert all(row["offset"] <= row["opening"] + 0.005 for row in rows)   # benefit capped at the balance
    assert r["savings"]["interest_saved"] == pytest.approx(695028, abs=10)


def test_acceptance_6_zero_rate_no_division_by_zero():
    r = run(annual_rate=0)
    h = headline(r)
    assert h["repayment"] == pytest.approx(600000 / 360, abs=0.01)
    assert h["total_interest"] == 0.0
    assert h["periods"] == 360
    assert periods(r)[-1]["closing"] == 0.0
    assert rme.pmt(600000, 0, 360) == pytest.approx(600000 / 360, abs=1e-6)
    h2 = headline(run(annual_rate=0, frequency="fortnightly"))
    assert h2["total_interest"] == 0.0 and h2["periods"] > 0
    h3 = headline(run(annual_rate=0, repayment_type="io", io_years=5))
    assert h3["io_repayment"] == 0.0 and h3["pi_repayment"] == pytest.approx(2000.0, abs=0.01)


def test_acceptance_7_io_longer_than_term_is_a_validation_error(client):
    errs = rme.validate_inputs({**BASE, "repayment_type": "io", "io_years": 35})
    assert any(e["key"] == "io_years" for e in errs)
    errs = rme.validate_inputs({**BASE, "term_years": 8, "repayment_type": "io", "io_years": 10})
    assert [e["key"] for e in errs] == ["io_years"]
    with pytest.raises(rme.RepaymentInputError):
        rme.calculate({**BASE, "term_years": 8, "repayment_type": "io", "io_years": 10})
    resp = client.post("/api/repayment/calculate",
                       json={**BASE, "term_years": 8, "repayment_type": "io", "io_years": 10})
    assert resp.status_code == 200
    d = resp.get_json()
    assert "error" in d and d["fields"][0]["key"] == "io_years"


# ─────────────────────────────────────────────────────────────────────────────
#  ENGINE GUARDS
# ─────────────────────────────────────────────────────────────────────────────

def test_base_equals_current_without_extras():
    r = run()
    assert r["base"]["headline"]["total_interest"] == r["current"]["headline"]["total_interest"]
    assert r["base"]["headline"]["periods"] == r["current"]["headline"]["periods"]
    assert r["savings"] is None
    assert r["meta"]["extras_active"] is False


def test_term_in_years_and_months():
    h = headline(run(term_years=25, term_months=6))
    assert h["periods"] == 306
    assert h["term"] == {"years": 25, "months": 6}


def test_pi_ignores_io_years():
    assert headline(run(repayment_type="pi", io_years=10))["io_repayment"] is None


def test_splits_must_sum_to_loan_amount():
    errs = rme.validate_inputs({**BASE, "splits_enabled": True, "split1_amount": 250000, "split2_amount": 300000})
    assert [e["key"] for e in errs] == ["split2_amount"]
    assert rme.validate_inputs({**BASE, "splits_enabled": True, "split1_amount": 300000, "split2_amount": 300000}) == []


def test_split_fixed_reverts_and_resets_repayment():
    r = run(splits_enabled=True,
            split1_amount=300000, split1_rate=0.055, split1_fixed=True, split1_fixed_years=3, split1_revert_rate=0.065,
            split2_amount=300000, split2_rate=0.06)
    h, rows = headline(r), periods(r)
    p1 = rme.pmt(300000, 0.055 / 12, 360)
    p2 = rme.pmt(300000, 0.06 / 12, 360)
    assert h["repayment"] == pytest.approx(round(p1, 2) + round(p2, 2), abs=0.01)   # aggregated headline
    # blended per-period rate steps up when split 1 reverts from 5.5% to 6.5% at period 37
    assert rows[35]["rate"] * 12 == pytest.approx(0.0575, abs=0.0005)
    assert rows[36]["rate"] * 12 > rows[35]["rate"] * 12
    step = h["repayment_steps"][1]
    assert step["from_period"] == 37 and step["label"] == "Fixed rate ends" and step["amount"] > h["repayment"]
    assert h["periods"] == 360 and rows[-1]["closing"] == 0.0
    assert len(r["current"]["splits"]) == 2 and r["current"]["splits"][0]["revert_rate"] == 0.065
    assert h["total_interest"] == pytest.approx(sum(s["total_interest"] for s in r["current"]["splits"]), abs=0.05)


def test_extras_go_to_the_variable_split_first():
    r = run(splits_enabled=True,
            split1_amount=300000, split1_rate=0.055, split1_fixed=True, split1_fixed_years=5, split1_revert_rate=0.065,
            split2_amount=300000, split2_rate=0.06, extra_amount=500)
    splits = r["current"]["splits"]
    assert splits[1]["payoff_period"] < splits[0]["payoff_period"]     # variable split paid off first
    assert r["current"]["warnings"] == []


def test_both_splits_fixed_warns():
    r = run(splits_enabled=True, split1_amount=300000, split1_fixed=True, split1_fixed_years=2,
            split2_amount=300000, split2_fixed=True, split2_fixed_years=3, extra_amount=200)
    assert any("Both splits are fixed" in w for w in r["current"]["warnings"])


def test_rate_change_from_month_61():
    plain = periods(run())
    r = run(rate_change_bps=100, rate_change_month=61)
    h, rows = headline(r), periods(r)
    assert rows[59]["rate"] * 12 == pytest.approx(0.06)
    assert rows[60]["rate"] * 12 == pytest.approx(0.07)
    for a, b in zip(rows[:60], plain[:60]):
        assert a["interest"] == b["interest"] and a["closing"] == b["closing"]
    assert h["periods"] == 360 and rows[-1]["closing"] == 0.0            # repayment re-set keeps the term
    assert h["total_interest"] > r["base"]["headline"]["total_interest"]
    assert r["savings"] is None                                           # a rate change is not a saving
    assert any(s["label"] == "Rate change" and s["from_period"] == 61 for s in h["repayment_steps"])


def test_rate_change_during_fixed_term_waits_for_revert():
    r = run(splits_enabled=True,
            split1_amount=300000, split1_rate=0.055, split1_fixed=True, split1_fixed_years=3, split1_revert_rate=0.065,
            split2_amount=300000, split2_rate=0.06, rate_change_bps=100, rate_change_month=13)
    rows = periods(r)
    # month 13: variable split moves to 7%, fixed split stays at 5.5%  -> blended ≈ 6.25%
    assert rows[12]["rate"] * 12 == pytest.approx(0.0625, abs=0.0006)
    # month 37: fixed split reverts to 6.5% + 1% -> blended ≈ 7.25%
    assert rows[36]["rate"] * 12 == pytest.approx(0.0725, abs=0.0006)


def test_stress_scenario_adds_300_bps():
    r = run()
    assert r["comparison"]["stress_repayment_delta"] == pytest.approx(1230.44, abs=0.05)
    assert r["stress"]["headline"]["repayment"] == pytest.approx(rme.pmt(600000, 0.09 / 12, 360), abs=0.01)
    assert r["stress"]["headline"]["total_interest"] > r["current"]["headline"]["total_interest"]
    assert r["meta"]["stress_bps"] == 300
    assert [row["key"] for row in r["comparison"]["rows"]][:2] == ["repayment", "monthly_equivalent"]


def test_lump_larger_than_balance_clamps():
    r = run(lump_amount=600000, lump_month=1)
    h, rows = headline(r), periods(r)
    assert h["periods"] == 1 and rows[0]["closing"] == 0.0
    assert rows[0]["payment"] == pytest.approx(600000 + 3000, abs=0.01)
    assert any("lump sum was not needed" in w for w in r["current"]["warnings"])
    r2 = run(lump_amount=100000, lump_month=1)
    assert periods(r2)[0]["lump"] == 100000.0 and r2["current"]["warnings"] == []
    assert headline(r2)["periods"] < 360


def test_lump_month_lands_where_asked():
    r = run(lump_amount=50000, lump_month=24, frequency="fortnightly")
    rows = periods(r)
    hit = [row for row in rows if row["lump"] > 0]
    assert len(hit) == 1 and hit[0]["month"] == 24


def test_extra_start_month_offset():
    rows = periods(run(extra_amount=200, extra_start_month=13))
    assert all(row["extra"] == 0.0 for row in rows[:12])
    assert rows[12]["extra"] == 200.0


@pytest.mark.parametrize("bad,key", [
    ({"loan_amount": -1}, "loan_amount"),
    ({"annual_rate": 0.5}, "annual_rate"),
    ({"term_years": 0}, "term_years"),
    ({"extra_amount": -5}, "extra_amount"),
    ({"frequency": "daily"}, "frequency"),
    ({"basis": "weird"}, "basis"),
    ({"lump_amount": 700000}, "lump_amount"),
    ({"rate_change_bps": 100, "rate_change_month": 400}, "rate_change_month"),
    ({"start_date": "not-a-date"}, "start_date"),
    ({"loan_amount": "abc"}, "loan_amount"),
])
def test_rejects_bad_inputs(bad, key):
    errs = rme.validate_inputs({**BASE, **bad})
    assert key in [e["key"] for e in errs]


def test_rollups_foot_to_period_rows():
    for freq in ("monthly", "fortnightly", "weekly"):
        r = run(frequency=freq, extra_amount=50)
        c = r["current"]
        total = c["headline"]["total_interest"]
        assert sum(y["interest"] for y in c["years"]) == pytest.approx(total, abs=0.02)
        assert sum(m["interest"] for m in c["months"]) == pytest.approx(total, abs=0.02)
        assert sum(m["principal"] for m in c["months"]) == pytest.approx(600000, abs=0.02)
        assert all(len(y["months"]) <= 12 for y in c["years"])
        assert c["years"][0]["periods"] == rme.PERIODS_PER_YEAR[freq]
        assert c["years"][-1]["closing"] == 0.0


def test_offset_contribution_maps_to_frequency():
    rows = periods(run(frequency="weekly", offset_balance=1000, offset_monthly=1000))
    assert rows[0]["offset"] == pytest.approx(1000.0)
    assert rows[1]["offset"] == pytest.approx(1000 + 1000 * 12 / 52, abs=0.01)
    rows = periods(run(frequency="monthly", offset_balance=1000, offset_monthly=1000))
    assert rows[1]["offset"] == pytest.approx(2000.0)


def test_io_instalment_reflects_offset_but_principal_stays_flat():
    rows = periods(run(repayment_type="io", io_years=5, offset_balance=200000))
    assert rows[0]["scheduled"] == pytest.approx(2000.0, abs=0.005)
    assert rows[0]["principal"] == 0.0 and rows[59]["closing"] == 600000.0


def test_default_start_is_first_of_next_month():
    r = rme.calculate({"loan_amount": 600000}, today=date(2026, 9, 2))
    assert r["meta"]["start_date"] == "2026-10-01"
    assert r["current"]["headline"]["payoff_date"] == "2056-10-01"


def test_series_align_with_months():
    r = run(extra_amount=100)
    s = r["series"]
    n = len(s["labels"])
    assert s["labels"][0] == "Start" and s["balance"]["current"][0] == 600000
    assert len(s["balance"]["base"]) == len(s["balance"]["current"]) == len(s["cum_interest"]["stress"]) == n
    assert s["balance"]["current"][-1] == 0.0 and s["balance"]["base"][-1] == 0.0
    assert s["cum_interest"]["current"][-1] == pytest.approx(r["current"]["headline"]["total_interest"], abs=0.02)
    assert len(s["years"]["principal"]) == len(r["current"]["years"])


def test_never_a_negative_balance_across_a_grid():
    for freq in ("monthly", "fortnightly", "weekly"):
        for extra in (0, 137, 2500):
            for rt, io in (("pi", 5), ("io", 5)):
                r = run(frequency=freq, extra_amount=extra, repayment_type=rt, io_years=io,
                        offset_balance=25000, offset_monthly=300, lump_amount=20000, lump_month=30)
                rows = periods(r)
                assert all(row["closing"] >= 0.0 for row in rows)
                assert rows[-1]["closing"] == 0.0
                assert r["current"]["headline"]["periods"] <= r["meta"]["n_periods_contractual"]


# ─────────────────────────────────────────────────────────────────────────────
#  EXTERNAL CALCULATOR ANCHORS
#  Figures read from the live CommBank and MoneySmart calculators on 2 Sep 2026
#  (see REPAYMENT_MODELLER.md). They pin the engine to the same answers.
# ─────────────────────────────────────────────────────────────────────────────

def test_matches_commbank_monthly_totals():
    h = headline(run())
    assert h["total_cost"] == pytest.approx(1_295_030, abs=5)          # CBA total loan repayments
    assert h["total_interest"] == pytest.approx(695_030, abs=5)        # CBA total interest charged
    h2 = headline(run(loan_amount=500000, annual_rate=0.055, term_years=25))
    assert h2["repayment"] == pytest.approx(3070.44, abs=0.05)         # CBA shows $3,071
    assert h2["total_interest"] == pytest.approx(421_132, abs=5)


def test_matches_commbank_extra_repayments():
    h = headline(run(extra_amount=200))
    assert h["total_interest"] == pytest.approx(588_337, abs=5)
    assert h["total_cost"] == pytest.approx(1_188_337, abs=5)
    assert 360 - h["term_months"] == 47                                # "Potential loan term reduction 3 years, 11 months"


def test_matches_commbank_interest_only():
    r = run(repayment_type="io", io_years=5)
    h = headline(r)
    assert h["io_repayment"] == 3000.0
    assert round(h["pi_repayment"]) == 3866                            # CBA "$3,866 after interest only period"
    assert h["total_cost"] == pytest.approx(1_339_743, abs=5)
    assert h["total_interest"] == pytest.approx(739_743, abs=5)
    # CBA's table snapshots each "years remaining" row one repayment after the loan-year boundary
    months = {m["month"]: m["closing"] for m in r["current"]["months"]}
    for years_left, balance in {24: 588400, 20: 538424, 15: 456536, 10: 346081, 5: 197095, 1: 41275}.items():
        assert months[(30 - years_left) * 12 + 1] == pytest.approx(balance, abs=1.0)


def test_matches_moneysmart_even_split():
    assert headline(run(frequency="fortnightly", basis="annuity"))["total_cost"] == pytest.approx(1_294_408, abs=10)
    assert headline(run(frequency="weekly", basis="annuity"))["total_cost"] == pytest.approx(1_294_142, abs=10)
    assert headline(run())["total_cost"] == pytest.approx(1_295_029, abs=10)


def test_matches_moneysmart_repay_sooner_loop():
    """MoneySmart's 'repay sooner' answers for a fixed repayment, reproduced with the engine's period loop."""
    def loop(pay, ppy):
        n = rme.normalise({**BASE, "frequency": {12: "monthly", 26: "fortnightly", 52: "weekly"}[ppy]}, today=TODAY)
        n["n_contract"] = 10 ** 6
        sc = rme.build_scenario(n, "current")
        sc["splits"][0].recalc = {1}
        sc["splits"][0].payment = pay
        # replace the scheduled-payment setter with the fixed repayment
        orig = rme._payment_for
        rme._payment_for = lambda split, k, nn: pay
        try:
            out = rme.amortise(n, sc)
        finally:
            rme._payment_for = orig
        return out["headline"]
    assert loop(1799, 26)["total_cost"] == pytest.approx(1_145_873, abs=2)   # 24 yrs 6 mths
    assert loop(899, 52)["total_cost"] == pytest.approx(1_146_027, abs=2)    # 24 yrs 7 mths
    assert loop(1660, 26)["total_cost"] == pytest.approx(1_293_704, abs=2)   # 30 yrs
    assert loop(1660, 26)["periods"] == 780


# ─────────────────────────────────────────────────────────────────────────────
#  ROUTES
# ─────────────────────────────────────────────────────────────────────────────

def test_retired_route_redirects_preserving_params(client):
    resp = client.get("/?calc=repayments&amt=500000&embed=1")
    assert resp.status_code == 301
    loc = resp.headers["Location"]
    assert "calc=repayment-model" in loc and "calc=repayments" not in loc
    assert "amt=500000" in loc and "embed=1" in loc


def test_repayment_page_renders(client):
    html = client.get("/?calc=repayment-model").get_data(as_text=True)
    assert "Repayment Modeller" in html
    assert "/static/vendor/chart.umd.min.js" in html
    assert "/static/vendor/tailwind.js" in html and "cdn.tailwindcss.com" not in html
    assert "ABN 43 695 325 430" in html
    assert "NCCP" in html
    assert "comparison rate" not in html.lower()
    assert "calendly.com/strideloans-info/30min" in html
    assert 'id="modeSeg"' in html and 'data-mode="quick"' in html
    assert 'id="pdfBtn"' in html and "csv" not in html.lower()


def test_embed_page_renders(client, monkeypatch):
    monkeypatch.setattr(app, "PUBLIC_MODE", True)
    html = client.get("/?calc=repayment-model&embed=1").get_data(as_text=True)
    assert 'class="embed"' in html
    assert "stride:resize" in html
    assert 'id="disc-ok"' not in html          # no disclaimer modal inside an iframe
    plain = client.get("/?calc=repayment-model").get_data(as_text=True)
    assert 'class="embed"' not in plain and 'id="disc-ok"' in plain


def test_root_still_serves_property_model(client):
    html = client.get("/").get_data(as_text=True)
    assert "Property Investment Analyser" in html


def test_unknown_calc_is_404(client):
    assert client.get("/?calc=nope").status_code == 404


def test_property_model_defaults_untouched(client):
    d = client.get("/api/defaults").get_json()
    assert {"defaults", "validation", "public_mode"} <= set(d)
    assert "loan_amount" not in d["defaults"]


def test_repayment_defaults_endpoint(client):
    d = client.get("/api/repayment/defaults").get_json()
    assert d["defaults"]["loan_amount"] == 600000
    assert d["validation"]["annual_rate"]["type"] == "pct"
    assert d["stress_bps"] == 300
    assert "frequency" in d["enums"]


def test_pdf_report_builds():
    result = run(extra_amount=150, offset_balance=20000, splits_enabled=True, split1_amount=300000,
                 split1_fixed=True, split1_fixed_years=2, split2_amount=300000, stress=True, frequency="fortnightly")
    pdf = rpdf.build_repayment_pdf({**BASE, "extra_amount": 150, "offset_balance": 20000, "splits_enabled": True,
                                    "split1_amount": 300000, "split1_fixed": True, "split1_fixed_years": 2,
                                    "split2_amount": 300000, "stress": True, "frequency": "fortnightly"},
                                   result, "Alex & Sam")
    assert pdf[:5] == b"%PDF-"
    assert pdf.count(b"/Type /Page") >= 5 or pdf.count(b"/Type/Page") >= 5
    assert b"Prepared for Alex & Sam" in pdf or b"Prepared for Alex \\& Sam" in pdf   # PDF subject metadata
    plain = rpdf.build_repayment_pdf(BASE, run(), "")
    assert plain[:5] == b"%PDF-" and b"Prepared for" not in plain


def test_pdf_prepared_for_is_sanitised():
    assert rpdf.clean_prepared_for("  Alex   Smith \n") == "Alex Smith"
    assert len(rpdf.clean_prepared_for("x" * 200)) == rpdf.PREPARED_FOR_MAX
    assert rpdf.clean_prepared_for(None) == ""


def test_api_export_pdf(client):
    resp = client.post("/api/repayment/export_pdf", json={**BASE, "prepared_for": "Test Client"})
    assert resp.status_code == 200 and resp.mimetype == "application/pdf"
    body = resp.get_data()
    assert body[:5] == b"%PDF-" and len(body) > 20000
    assert "repayment-report.pdf" in resp.headers.get("Content-Disposition", "")
    bad = client.post("/api/repayment/export_pdf", json={**BASE, "loan_amount": -1}).get_json()
    assert "error" in bad and bad["fields"][0]["key"] == "loan_amount"


def test_api_calculate_roundtrip(client):
    d = client.post("/api/repayment/calculate", json=BASE).get_json()
    assert d["current"]["headline"]["repayment"] == pytest.approx(3597.30, abs=0.05)
    assert "periods" not in d["current"]                   # per-period rows only on request
    assert "months" in d["current"] and "months" not in d["base"]
    d2 = client.post("/api/repayment/calculate", json={**BASE, "include_periods": True}).get_json()
    assert len(d2["current"]["periods"]) == 360
    bad = client.post("/api/repayment/calculate", json={**BASE, "loan_amount": -1}).get_json()
    assert "error" in bad and bad["fields"][0]["key"] == "loan_amount"
