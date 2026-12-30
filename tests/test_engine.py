"""
Engine safety net + correctness tests for the AU property model.

Phase 0 establishes a regression baseline of CURRENT behaviour so later
refactors (AssetProjection extraction, portfolio engine) cannot silently
move headline numbers. Later phases extend this file with returns-rigour
and portfolio tie-out tests.

Run:  pytest au_property/tests -q
"""
import math

import pytest

import app


# ─────────────────────────────────────────────────────────────────────────────
#  1. KNOWN-VALUE TAX
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("income,expected_tax", [
    (18_200, 0.0),          # tax-free threshold
    (45_000, 3_963.0),      # FY2025-26 (16%): 26800*0.16 = 4288, less LITO 325 = 3963
    (135_000, 31_288.0),    # base of 37% bracket (Stage 3)
    (190_000, 51_638.0),    # base of 45% bracket (Stage 3)
    (200_000, 56_138.0),    # 51638 + 10000*0.45
])
def test_income_tax_bracket_values(income, expected_tax):
    """Net income tax (after LITO, before levies) at FY2025-26 bracket boundaries."""
    assert app.income_tax(income, year=2025)["tax"] == pytest.approx(expected_tax, abs=1.0)


@pytest.mark.parametrize("year,income,expected_tax", [
    (2025, 45_000, 3_963.0),   # 16% bottom bracket
    (2026, 45_000, 3_695.0),   # 15% from 1 Jul 2026 (4020 - 325 LITO)
    (2027, 45_000, 3_427.0),   # 14% from 1 Jul 2027 (3752 - 325 LITO)
])
def test_income_tax_year_aware_brackets(year, income, expected_tax):
    assert app.income_tax(income, year=year)["tax"] == pytest.approx(expected_tax, abs=1.0)


def test_brackets_for_year_selection():
    assert app.brackets_for_year(2025) is app.BRACKET_SETS[2024]
    assert app.brackets_for_year(2026) is app.BRACKET_SETS[2026]
    assert app.brackets_for_year(2030) is app.BRACKET_SETS[2027]


def test_medicare_levy_applies_above_threshold():
    assert app.income_tax(120_000)["medicare"] == pytest.approx(2_400.0, abs=1.0)
    # Below the low-income floor, no levy.
    assert app.income_tax(20_000)["medicare"] == 0.0


def test_lito_full_below_37500():
    assert app.lito(30_000) == pytest.approx(700.0)
    assert app.lito(100_000) == 0.0


def test_marginal_rate_includes_medicare():
    # 100k sits in the 30% bracket (Stage 3); +2% medicare.
    assert app.marginal_rate(100_000, year=2025) == pytest.approx(0.30 + 0.02, abs=1e-6)
    assert app.marginal_rate(200_000, year=2025) == pytest.approx(0.45 + 0.02, abs=1e-6)


def test_division_293_above_threshold():
    # 30k concessional contributions, income 300k -> all 30k above the $250k threshold.
    assert app.income_tax(300_000, super_contribution=30_000)["div293"] == pytest.approx(4_500.0, abs=1.0)
    # Below threshold: no Div293.
    assert app.income_tax(150_000, super_contribution=25_000)["div293"] == 0.0


def test_mls_applies_without_private_health():
    # No private health, income in a surcharge tier -> non-zero surcharge.
    t = app.income_tax(150_000, private_health=False)
    assert t["surcharge"] > 0
    # With private health, zero surcharge.
    assert app.income_tax(150_000, private_health=True)["surcharge"] == 0.0


# ─────────────────────────────────────────────────────────────────────────────
#  2. STAMP DUTY
# ─────────────────────────────────────────────────────────────────────────────

def test_stamp_duty_known_values():
    # VIC verified against the published SRO figure for a $750k investment purchase.
    assert app.stamp_duty(750_000, "VIC")["duty"] == pytest.approx(40_070.0, abs=1.0)
    assert app.stamp_duty(750_000, "NSW")["duty"] == pytest.approx(27_937.0, abs=1.0)   # contracts from 1 Jul 2026


def test_nsw_foreign_surcharge_9pct():
    base = app.stamp_duty(750_000, "NSW")["duty"]
    foreign = app.stamp_duty(750_000, "NSW", foreign_purchaser=True)["duty"]
    assert foreign == pytest.approx(base + 750_000 * 0.09, abs=1.0)


def test_monthly_payment_matches_pmt_formula():
    # The universal amortisation formula every online mortgage calculator uses.
    m = app.loan_schedule_monthly(600_000, 0.0625, 30, 0, "Principal and Interest")
    r = 0.0625 / 12
    pmt = 600_000 * r / (1 - (1 + r) ** -360)
    assert m[0]["annual_payment"] / 12 == pytest.approx(pmt, abs=0.5)


def test_fhb_full_exemption_under_600k():
    assert app.stamp_duty(550_000, "VIC", first_home_buyer=True)["duty"] == 0.0


def test_fhb_phasing_between_600_and_750k():
    full = app.stamp_duty(700_000, "VIC")["duty"]
    concession = app.stamp_duty(700_000, "VIC", first_home_buyer=True)["duty"]
    assert 0 < concession < full


def test_foreign_purchaser_surcharge_added():
    base = app.stamp_duty(750_000, "VIC")["duty"]
    foreign = app.stamp_duty(750_000, "VIC", foreign_purchaser=True)["duty"]
    assert foreign == pytest.approx(base + 750_000 * 0.08, abs=1.0)


# ─────────────────────────────────────────────────────────────────────────────
#  3. LOAN
# ─────────────────────────────────────────────────────────────────────────────

def test_io_period_keeps_balance_flat():
    sched = app.loan_schedule(600_000, 0.06, 30, 5, "Interest Only")
    for y in range(5):
        assert sched[y]["closing_balance"] == pytest.approx(600_000)
        assert sched[y]["interest"] == pytest.approx(600_000 * 0.06, abs=1.0)
        assert sched[y]["principal_paid"] == 0.0


def test_pi_loan_amortises_to_zero():
    sched = app.loan_schedule(600_000, 0.06, 30, 0, "Principal and Interest")
    assert sched[29]["closing_balance"] == pytest.approx(0.0, abs=50.0)


def test_principal_repaid_reconciles():
    sched = app.loan_schedule(600_000, 0.06, 30, 0, "Principal and Interest")
    total_principal = sum(r["principal_paid"] for r in sched)
    assert total_principal + sched[29]["closing_balance"] == pytest.approx(600_000, abs=50.0)


# ─────────────────────────────────────────────────────────────────────────────
#  4. DEPRECIATION
# ─────────────────────────────────────────────────────────────────────────────

def test_div43_constant_for_40_years_then_zero():
    sched = app.depreciation_schedule(200_000, 0.025, 18_000, 8, "Prime Cost", False, True, years=45)
    assert sched[0]["div43"] == pytest.approx(5_000.0)
    assert sched[39]["div43"] == pytest.approx(5_000.0)   # year 40 still claims
    assert sched[40]["div43"] == 0.0                       # year 41 exhausted


def test_second_hand_kills_div40():
    sched = app.depreciation_schedule(200_000, 0.025, 18_000, 8, "Prime Cost", True, True)
    assert all(r["div40"] == 0.0 for r in sched)


def test_prime_cost_div40_runs_for_life():
    sched = app.depreciation_schedule(200_000, 0.025, 16_000, 8, "Prime Cost", False, True)
    assert sched[0]["div40"] == pytest.approx(2_000.0)
    assert sched[7]["div40"] == pytest.approx(2_000.0)
    assert sched[8]["div40"] == 0.0


def test_reno_event_adds_depreciation_from_reno_year():
    base = app.depreciation_schedule(200_000, 0.025, 16_000, 8, "Prime Cost", False, True)
    reno = app.depreciation_schedule(
        200_000, 0.025, 16_000, 8, "Prime Cost", False, True,
        reno_events=[{"year": 3, "div43_capex": 100_000, "div40_capex": 10_000, "div40_life": 5}])
    # Years before the reno are unchanged.
    assert reno[1]["total"] == pytest.approx(base[1]["total"])
    # From year 3: +100k*2.5% Div43 and +10k/5 Div40.
    assert reno[2]["div43"] == pytest.approx(base[2]["div43"] + 2_500.0)
    assert reno[2]["div40"] == pytest.approx(base[2]["div40"] + 2_000.0)


def test_reno_div40_claimable_on_second_hand():
    # Established/second-hand kills original plant, but NEW reno plant still depreciates.
    sched = app.depreciation_schedule(
        200_000, 0.025, 18_000, 8, "Prime Cost", True, True,
        reno_events=[{"year": 1, "div43_capex": 0, "div40_capex": 10_000, "div40_life": 5}])
    assert sched[0]["div40"] == pytest.approx(2_000.0)


# ─────────────────────────────────────────────────────────────────────────────
#  3b. MONTHLY LOAN CORE (Phase 2)
# ─────────────────────────────────────────────────────────────────────────────

def test_monthly_io_keeps_balance_flat():
    sched = app.loan_schedule_monthly(600_000, 0.06, 30, 5, "Interest Only")
    for y in range(5):
        assert sched[y]["closing_balance"] == pytest.approx(600_000, abs=1.0)
        assert sched[y]["interest"] == pytest.approx(600_000 * 0.06, abs=5.0)


def test_monthly_pi_amortises_and_reconciles():
    sched = app.loan_schedule_monthly(600_000, 0.06, 30, 0, "Principal and Interest")
    assert sched[29]["closing_balance"] == pytest.approx(0.0, abs=5.0)
    total_principal = sum(r["principal_paid"] for r in sched)
    assert total_principal + sched[29]["closing_balance"] == pytest.approx(600_000, abs=5.0)


def test_monthly_interest_below_annual_compounding():
    monthly = app.loan_schedule_monthly(600_000, 0.06, 30, 0, "Principal and Interest")
    annual = app.loan_schedule(600_000, 0.06, 30, 0, "Principal and Interest")
    # Monthly amortisation pays principal down faster -> less total interest.
    assert sum(r["interest"] for r in monthly) < sum(r["interest"] for r in annual)


def test_monthly_offset_reduces_interest():
    no_offset = app.loan_schedule_monthly(600_000, 0.06, 30, 5, "Interest Only")
    with_offset = app.loan_schedule_monthly(600_000, 0.06, 30, 5, "Interest Only",
                                            offset_balance=100_000)
    assert with_offset[0]["interest"] < no_offset[0]["interest"]
    assert with_offset[0]["offset_benefit"] > 0


def test_balance_injection_raises_debt():
    sched = app.loan_schedule_monthly(600_000, 0.06, 30, 5, "Interest Only",
                                      balance_injections={3: 50_000})
    assert sched[2]["opening_balance"] == pytest.approx(650_000, abs=1.0)


# ─────────────────────────────────────────────────────────────────────────────
#  5. CGT
# ─────────────────────────────────────────────────────────────────────────────

def test_cgt_adjusted_cost_base_reduced_by_div43():
    r = app.cgt_calculation(800_000, 1_200_000, 30_000, 50_000, 0, 10, 0.47, 0.50)
    assert r["adjusted_cost_base"] == pytest.approx(800_000 - 50_000)


def test_cgt_discount_only_when_held():
    held = app.cgt_calculation(800_000, 1_200_000, 30_000, 0, 0, 10, 0.47, 0.50)
    assert held["discount_eligible"] is True
    assert held["cgt_discount_applied"] == 0.50


def test_combined_cgt_equals_sum_of_investors(model_result):
    cgt = model_result["cgt"]
    assert cgt["combined"]["cgt_tax"] == pytest.approx(
        cgt["inv1"]["cgt_tax"] + cgt["inv2"]["cgt_tax"], abs=1.0)


# ─────────────────────────────────────────────────────────────────────────────
#  6. IRR / NPV IDENTITIES
# ─────────────────────────────────────────────────────────────────────────────

def test_npv_at_irr_is_zero():
    cfs = [-100_000, 20_000, 25_000, 30_000, 50_000]
    r = app.irr(cfs)
    assert app.npv(cfs, r) == pytest.approx(0.0, abs=1.0)


# ─────────────────────────────────────────────────────────────────────────────
#  6b. RETURNS-RIGOUR IDENTITIES (Phase 1)
# ─────────────────────────────────────────────────────────────────────────────

def test_xirr_reduces_to_irr_when_annually_spaced():
    cfs = [-100_000, 20_000, 25_000, 30_000, 50_000]
    dated = list(enumerate(cfs))  # t = 0,1,2,3,4
    assert app.xirr(dated) == pytest.approx(app.irr(cfs), abs=1e-4)


def test_equity_multiple_identity():
    cfs = [-100_000, 30_000, 30_000, 90_000]
    assert app.equity_multiple(cfs) == pytest.approx(150_000 / 100_000, abs=1e-6)


def test_real_return_fisher_identity():
    assert app.real_return(0.10, 0.03) == pytest.approx((1.10 / 1.03) - 1, abs=1e-4)
    assert app.real_return(None, 0.03) is None


def test_attribution_pct_sums_to_one():
    a = app.return_attribution(40_000, 60_000)
    assert a["income_pct"] + a["capital_pct"] == pytest.approx(1.0, abs=1e-9)


def test_terminal_value_growth_is_legacy():
    tv = app.terminal_value(1_000_000, 30_000, "growth", 0.045)
    assert tv["value_used"] == 1_000_000
    assert tv["value_exit_yield"] == pytest.approx(30_000 / 0.045, abs=1.0)
    assert tv["implied_exit_cap_rate"] == pytest.approx(0.03, abs=1e-4)


def test_levered_unlevered_spread(model_result):
    r = model_result["returns"]
    assert r["irr_levered"] is not None and r["irr_unlevered"] is not None
    # Default scenario is growth-driven & negatively geared: leverage should add return.
    assert r["leverage_contribution"] == pytest.approx(
        r["irr_levered"] - r["irr_unlevered"], abs=1.5e-4)   # each side is rounded


def test_returns_block_present(model_result):
    for key in ("equity_multiple", "yield_on_cost", "benchmark_terminal_wealth",
                "attribution", "terminal_value"):
        assert key in model_result["returns"]


# ─────────────────────────────────────────────────────────────────────────────
#  7a. ASSET PROJECTION TIE-OUT (Phase 3)
# ─────────────────────────────────────────────────────────────────────────────

def test_asset_projection_matches_property_model(model_result):
    proj = app.AssetProjection({})
    for i, row in enumerate(model_result["years"]):
        assert proj.years[i]["equity"] == pytest.approx(row["equity"], abs=0.01)
        assert proj.years[i]["loan_balance"] == pytest.approx(row["loan_balance"], abs=0.01)
        assert proj.years[i]["after_tax_cf"] == pytest.approx(row["after_tax_cf"], abs=0.01)


def test_asset_projection_calendar_year_offset():
    proj = app.AssetProjection({}, acquisition_year=2030)
    assert proj.years[0]["calendar_year"] == 2030
    assert proj.years[9]["calendar_year"] == 2039


# ─────────────────────────────────────────────────────────────────────────────
#  7b. PORTFOLIO TIE-OUTS (Phase 4 / 5)
# ─────────────────────────────────────────────────────────────────────────────

def _single_portfolio():
    body = {"properties": [{**app.DEFAULTS, "acquisition_year": 2025, "label": "A"}],
            "portfolio": {}}
    return app.PortfolioModel(body).run()


def test_single_asset_portfolio_equity_debt_ties_to_property_model(model_result):
    port = _single_portfolio()
    tl0 = port["timeline"][0]
    y1 = model_result["years"][0]
    # Equity, debt and value tie out exactly (tax method differs by design -> ATCF/IRR may not).
    assert tl0["portfolio_equity"] == pytest.approx(y1["equity"], abs=0.5)
    assert tl0["total_debt"] == pytest.approx(y1["loan_balance"], abs=0.5)
    assert tl0["portfolio_value"] == pytest.approx(y1["property_value"], abs=0.5)


def test_portfolio_total_debt_equals_sum_of_assets():
    props = [{**app.DEFAULTS, "acquisition_year": 2025, "label": "A"},
             {**app.DEFAULTS, "acquisition_year": 2025, "label": "B"}]
    port = app.PortfolioModel({"properties": props, "portfolio": {"recycling_enabled": False}}).run()
    # Two identical assets bought same year -> debt is exactly 2x a single asset.
    single = app.PropertyModel({}).run()
    assert port["timeline"][0]["total_debt"] == pytest.approx(
        2 * single["years"][0]["loan_balance"], abs=1.0)


def test_recycling_reduces_out_of_pocket_cash():
    props = [
        {**app.DEFAULTS, "acquisition_year": 2025, "label": "A", "deposit_source": "cash"},
        {**app.DEFAULTS, "acquisition_year": 2029, "label": "B", "deposit_source": "released_equity"},
    ]
    recyc = app.PortfolioModel({"properties": props, "portfolio": {"recycling_enabled": True}}).run()
    cash = app.PortfolioModel({"properties": props, "portfolio": {"recycling_enabled": False}}).run()
    # Recycling funds B's deposit from A's equity -> less genuine cash deployed.
    assert recyc["kpis"]["total_cash_invested"] < cash["kpis"]["total_cash_invested"]
    # The release shows up as an acquisition event for B.
    b_event = [e for e in recyc["acquisition_events"] if e["label"] == "B"][0]
    assert b_event["released_used"] > 0


def test_serviceability_check_flags_overleverage():
    pcfg = dict(app.PORTFOLIO_DEFAULTS)
    healthy = app.serviceability_check(600_000, 0.0625, 31_200, pcfg)
    stretched = app.serviceability_check(6_000_000, 0.0625, 120_000, pcfg)
    assert healthy["ok"] is True
    assert stretched["ok"] is False


def test_velocity_acquires_properties():
    v = app.portfolio_velocity({"portfolio": {"velocity_starting_cash": 250_000,
                                              "horizon_years": 20}})
    assert v["max_properties"] >= 1
    assert len(v["acquisition_years"]) == v["max_properties"]


def test_velocity_recycling_enables_more_properties():
    on = app.portfolio_velocity({"portfolio": {"velocity_starting_cash": 250_000,
                                               "horizon_years": 25, "recycling_enabled": True}})
    off = app.portfolio_velocity({"portfolio": {"velocity_starting_cash": 250_000,
                                                "horizon_years": 25, "recycling_enabled": False}})
    assert on["max_properties"] >= off["max_properties"]


def test_portfolio_equity_invariants_hold_every_year():
    props = [{**app.DEFAULTS, "acquisition_year": 2025, "target_sale_year": 8,
              "hold_period_years": 8, "label": "A"},
             {**app.DEFAULTS, "acquisition_year": 2030, "target_sale_year": 15,
              "hold_period_years": 15, "label": "B"}]
    port = app.PortfolioModel({"properties": props, "portfolio": {}}).run()
    for r in port["timeline"]:
        assert r["portfolio_equity"] == pytest.approx(
            r["portfolio_value"] - r["total_debt"], abs=0.5)
        if r["portfolio_value"] > 0:
            assert r["portfolio_lvr"] == pytest.approx(
                r["total_debt"] / r["portfolio_value"], abs=1e-3)
    # Overlap year has 2 active properties; non-overlap years have 1.
    assert max(r["n_active_properties"] for r in port["timeline"]) == 2


def test_single_excess_vs_benchmark_is_a_rate(model_result):
    # Guards the Overview display: this field is an IRR delta, not a dollar amount.
    r = model_result["returns"]
    assert abs(r["excess_vs_benchmark"]) < 1.0
    assert r["beats_benchmark"] == (r["property_terminal_wealth"] > r["benchmark_terminal_wealth"])


# ─────────────────────────────────────────────────────────────────────────────
#  7c. SMART-MONEY LEVERS (Phase 5)
# ─────────────────────────────────────────────────────────────────────────────

def test_instant_equity_from_buying_below_market():
    r = app.PropertyModel({"market_value_at_purchase": 820_000}).run()
    assert r["returns"]["instant_equity"] == pytest.approx(70_000.0, abs=1.0)


def test_reno_lifts_value_rent_and_capital_gain():
    base = app.PropertyModel({}).run()
    reno = app.PropertyModel({"reno_events": [
        {"year": 2, "capex": 60_000, "value_uplift": 120_000, "weekly_rent_uplift": 80,
         "div43_capex": 50_000, "div40_capex": 10_000}]}).run()
    assert reno["years"][2]["property_value"] > base["years"][2]["property_value"]
    assert reno["years"][2]["effective_rental"] > base["years"][2]["effective_rental"]


def test_exit_yield_terminal_value_differs_from_growth():
    growth = app.PropertyModel({"terminal_valuation_method": "growth"}).run()
    exit_y = app.PropertyModel({"terminal_valuation_method": "exit_yield",
                                "exit_yield": 0.035}).run()
    assert exit_y["kpis"]["sale_price"] != growth["kpis"]["sale_price"]
    assert growth["kpis"]["implied_exit_cap_rate"] > 0


# ─────────────────────────────────────────────────────────────────────────────
#  9b. PORTFOLIO API SMOKE
# ─────────────────────────────────────────────────────────────────────────────

def test_api_portfolio(client):
    body = {"properties": [
        {**app.DEFAULTS, "acquisition_year": 2025, "label": "A"},
        {**app.DEFAULTS, "acquisition_year": 2028, "label": "B", "deposit_source": "released_equity"},
    ], "portfolio": {}}
    resp = client.post("/api/portfolio", json=body)
    assert resp.status_code == 200
    data = resp.get_json()
    assert "error" not in data
    assert data["kpis"]["n_properties"] == 2


def test_api_velocity(client):
    resp = client.post("/api/velocity", json={"portfolio": {"velocity_starting_cash": 250_000}})
    assert resp.status_code == 200
    assert "max_properties" in resp.get_json()


def test_api_portfolio_defaults(client):
    resp = client.get("/api/portfolio_defaults")
    assert resp.status_code == 200
    assert "portfolio_defaults" in resp.get_json()


# ─────────────────────────────────────────────────────────────────────────────
#  8. REGRESSION SNAPSHOT — freezes current headline behaviour
# ─────────────────────────────────────────────────────────────────────────────

# NOTE: updated deliberately, twice:
# (1) latest tax rules — revised Stage 3 brackets (FY2025-26: 16/30/37/45%) and the
#     2026-27 Budget reforms (year-aware brackets, NG grandfathering, CGT
#     indexation+30%-min apportionment);
# (2) income_growth_rate default 3% — wages now grow across the projection, so
#     marginal rates drift up through the brackets (higher late-year NG savings but a
#     higher marginal rate at the year-10 sale, lowering after_tax_cg). Flat-wage
#     values were: after_tax_cg 463963.3, irr 0.0951, total_return 336135.35,
#     roi 1.7269, npv7 59968.71. combined_ng_saving is year-1 and doesn't move.
# (3) VIC stamp duty corrected to the published SRO schedule ($130k-$960k band =
#     $2,870 + 6% over $130k -> $40,070 on the default $750k, verified online).
#     Duty down $1,180 -> cash_invested 194,650 -> 193,470 and downstream KPIs.
# (4) External review corrections: default is second-hand (no phantom Div 40 ->
#     ng 8,001 -> 7,281 and no recapture at sale), NG computed by exact two-scenario
#     tax (not flat marginal), and equity CAGR measured on cash actually invested
#     (0.1827 -> 0.1529 — the review's "honest figure").
# (5) Pre-launch audit, December 2026 (460,611 -> 425,036 after-tax gain): the gain is taxed
#     through the sale-year brackets instead of at the salary's marginal rate, building
#     depreciation reduces the part of the gain it was claimed in, and loans run monthly.
#     Checked against a separate hand calculation from the Act (test_cgt_matches_hand_calculation).
GOLDEN_KPIS = {
    "loan_amount": 600000.0,
    "lvr": 0.8,
    "cash_invested": 193470.0,
    "total_acquisition_cost": 793470.0,
    "gross_yield": 0.0416,
    "net_yield": -0.0235,
    "combined_ng_saving": 7281.34,
    "sale_price": 1343135.77,
    "after_tax_cg": 425035.68,
    "irr": 0.0866,
    "total_return": 296060.39,
    "roi": 1.5303,
    "npv7": 38484.95,
    "equity_cagr": 0.1528,
}


def test_regression_snapshot(model_result):
    k = model_result["kpis"]
    for key, expected in GOLDEN_KPIS.items():
        assert k[key] == pytest.approx(expected, rel=1e-4, abs=0.01), (
            f"kpi '{key}' moved: {k[key]} != {expected}")


# ─────────────────────────────────────────────────────────────────────────────
#  9. API SMOKE
# ─────────────────────────────────────────────────────────────────────────────

def test_api_defaults(client):
    resp = client.get("/api/defaults")
    assert resp.status_code == 200
    assert "defaults" in resp.get_json()


def test_api_calculate(client):
    resp = client.post("/api/calculate", json={})
    assert resp.status_code == 200
    data = resp.get_json()
    assert "error" not in data
    assert "kpis" in data


@pytest.mark.parametrize("path,body", [
    ("/api/scenario", {"base_inputs": {}}),
    ("/api/sensitivity", {"base_inputs": {}, "table_id": 1}),
    ("/api/optimise_split", {}),
])
def test_api_endpoints_smoke(client, path, body):
    resp = client.post(path, json=body)
    assert resp.status_code == 200
    assert "error" not in resp.get_json()


# ─────────────────────────────────────────────────────────────────────────────
#  FULL-ANALYSIS FEATURES (land tax, borrowing costs, structures, repairs/capital,
#  rate path, stress, buy-vs-rent, portfolio Monte Carlo)
# ─────────────────────────────────────────────────────────────────────────────

# Feature 1 — land tax
@pytest.mark.parametrize("state,land,expected", [
    ("VIC", 700_000, 2_850.0),    # 2250 + (700k-600k)*0.6%
    ("NSW", 1_200_000, 2_100.0),  # 100 + (1.2m-1.075m)*1.6%
    ("QLD", 800_000, 2_500.0),    # 500 + (800k-600k)*1.0%
    ("NT", 900_000, 0.0),         # no land tax
])
def test_land_tax_known_values(state, land, expected):
    assert app.land_tax(land, state)["land_tax"] == pytest.approx(expected, abs=1.0)


def test_land_tax_zero_below_threshold():
    assert app.land_tax(40_000, "VIC")["land_tax"] == 0.0


def test_land_tax_trust_higher_than_individual():
    assert app.land_tax(700_000, "VIC", "trust")["land_tax"] > app.land_tax(700_000, "VIC")["land_tax"]


def test_land_tax_absentee_surcharge():
    base = app.land_tax(700_000, "VIC")["land_tax"]
    ab = app.land_tax(700_000, "VIC", "individual", absentee=True)["land_tax"]
    assert ab == pytest.approx(base + 700_000 * 0.04, abs=1.0)


def test_land_value_zero_falls_back_to_manual_snapshot_safe():
    # land_value=0 must not compute land tax (keeps the golden snapshot inert).
    r = app.PropertyModel({"land_tax": 1234}).run()
    assert r["expenses"][0]["land_tax"] == pytest.approx(1234.0, abs=0.01)


def test_portfolio_land_tax_aggregates_above_isolated():
    # Two same-state properties for one owner: aggregate land tax exceeds 2x isolated.
    props = [{**app.DEFAULTS, "acquisition_year": 2025, "label": "A",
              "land_value": 800_000, "state": "VIC", "inv1_ownership_pct": 0.95},
             {**app.DEFAULTS, "acquisition_year": 2025, "label": "B",
              "land_value": 800_000, "state": "VIC", "inv1_ownership_pct": 0.95}]
    port = app.PortfolioModel({"properties": props, "portfolio": {}}).run()
    isolated_2x = 2 * app.land_tax(800_000, "VIC")["land_tax"]
    assert port["timeline"][0]["land_tax"] > isolated_2x


# Feature 2 — borrowing costs
def test_borrowing_cost_5yr_straight_line():
    bc = app.borrowing_cost_deduction({"lmi": 0, "loan_establishment": 1000}, 30)
    assert bc[0] == pytest.approx(200.0)   # 1000 / 5
    assert bc[4] == pytest.approx(200.0)
    assert bc[5] == 0.0


def test_borrowing_cost_capped_at_loan_term():
    bc = app.borrowing_cost_deduction({"lmi": 0, "loan_establishment": 900}, 3)
    assert bc[0] == pytest.approx(300.0)   # 900 / 3
    assert bc[3] == 0.0


def test_borrowing_cost_off_matches_no_deduction():
    on = app.PropertyModel({}).run()
    off = app.PropertyModel({"deduct_borrowing_costs": False}).run()
    assert off["years"][0]["borrowing_cost"] == 0.0
    assert on["years"][0]["borrowing_cost"] > 0.0


# Feature 3 — ownership structures
def test_structure_individual_matches_legacy():
    # individual must reproduce the default (snapshot) CGT discount & rate.
    r = app.PropertyModel({"ownership_structure": "individual"}).run()
    assert r["tax_detail"]["applied_cgt_discount"] == pytest.approx(0.50)


def test_structure_smsf_discount_and_rate():
    r = app.PropertyModel({"ownership_structure": "smsf"}).run()
    assert r["tax_detail"]["applied_cgt_discount"] == pytest.approx(0.3333, abs=1e-3)
    assert r["tax_detail"]["applied_tax_rate"] == pytest.approx(0.15, abs=1e-6)


def test_structure_company_no_discount_flat_rate():
    r = app.PropertyModel({"ownership_structure": "company"}).run()
    assert r["tax_detail"]["applied_cgt_discount"] == 0.0
    assert r["tax_detail"]["applied_tax_rate"] == pytest.approx(0.30, abs=1e-6)


def test_structure_quarantines_negative_gearing():
    # SMSF gives no personal NG benefit in geared years.
    r = app.PropertyModel({"ownership_structure": "smsf"}).run()
    assert r["years"][0]["ng_saving"] == 0.0


# Feature 4 — repairs vs capital
def test_capital_improvement_adds_to_cost_base_and_depreciates():
    base = app.PropertyModel({}).run()
    cap = app.PropertyModel({"repairs": 1500, "capital_improvements": 40_000}).run()
    assert cap["cgt"]["combined"]["cost_base"] > base["cgt"]["combined"]["cost_base"]
    assert cap["depreciation"][0]["div43"] > base["depreciation"][0]["div43"]


def test_repairs_capital_fallback_snapshot_safe():
    # With neither key set, repairs_maintenance is used unchanged.
    r = app.PropertyModel({}).run()
    assert r["expenses"][0]["repairs_maintenance"] == pytest.approx(2000.0, abs=0.01)


# Feature 7 — interest-rate path
def test_rate_path_fixed_then_revert():
    r = app.PropertyModel({"fixed_rate_years": 3, "fixed_rate": 0.05}).run()
    # Years 1-3 at 5% on 600k = 30000; year 4 reverts to 6.25% = 37500.
    assert r["years"][0]["interest"] == pytest.approx(30_000, abs=50)
    assert r["years"][3]["interest"] == pytest.approx(37_500, abs=50)


def test_rate_path_inert_when_no_fixed_period():
    base = app.PropertyModel({}).run()
    assert base["years"][0]["interest"] == pytest.approx(37_500, abs=1.0)


def test_rate_spike_raises_interest():
    r = app.PropertyModel({"rate_spike_year": 4, "rate_spike_rate": 0.10}).run()
    assert r["years"][3]["interest"] == pytest.approx(60_000, abs=100)


# Feature 5 — stress tests
def test_stress_all_tests_present_with_pass_flag():
    st = app.all_stress_tests({})
    assert set(st) == set(app.STRESS_TESTS)
    assert all("pass" in v and "criteria" in v for v in st.values())


def test_stress_value_crash_fails_high_lvr():
    st = app.all_stress_tests({"deposit_pct": 0.05, "weekly_rent": 450})
    assert st["value_minus_20"]["pass"] is False


def test_stress_healthy_property_survives_rate_rise():
    st = app.all_stress_tests({})
    assert st["rates_plus_3"]["pass"] is True


# Feature 6 — buy vs rent
def test_buy_vs_rent_high_growth_buying_wins():
    b = app.buy_vs_rent({"capital_growth_rate": 0.08})
    assert b["verdict"] == "Buying"
    assert b["crossover_year"] is not None


def test_buy_vs_rent_low_growth_high_benchmark_investing_wins():
    b = app.buy_vs_rent({"capital_growth_rate": 0.02, "benchmark_return": 0.10})
    assert b["rent_terminal"] > b["buy_terminal"]


# Feature 8 — correlated portfolio Monte Carlo
def test_portfolio_mc_deterministic_seeded():
    props = [{**app.DEFAULTS, "acquisition_year": 2025, "label": "A"}]
    a = app.portfolio_monte_carlo({"properties": props, "portfolio": {}}, n=50)
    b = app.portfolio_monte_carlo({"properties": props, "portfolio": {}}, n=50)
    assert a["wealth"]["p50"] == b["wealth"]["p50"]


def test_portfolio_mc_prob_loss_in_range():
    props = [{**app.DEFAULTS, "acquisition_year": 2025, "label": "A"}]
    mc = app.portfolio_monte_carlo({"properties": props, "portfolio": {}}, n=50)
    assert 0.0 <= mc["prob_loss"] <= 1.0


# New endpoints
@pytest.mark.parametrize("path,body", [
    ("/api/stress", {"base_inputs": {}}),
    ("/api/buy_vs_rent", {"base_inputs": {}}),
])
def test_new_api_endpoints_smoke(client, path, body):
    resp = client.post(path, json=body)
    assert resp.status_code == 200
    assert "error" not in resp.get_json()


def test_api_portfolio_montecarlo(client):
    props = [{**app.DEFAULTS, "acquisition_year": 2025, "label": "A"}]
    resp = client.post("/api/portfolio_montecarlo", json={"properties": props, "portfolio": {}, "n": 40})
    assert resp.status_code == 200
    assert "error" not in resp.get_json()


# ─────────────────────────────────────────────────────────────────────────────
#  LATEST TAX RULES (2026-27 Budget) + tax tools
# ─────────────────────────────────────────────────────────────────────────────

# Negative-gearing grandfathering / quarantine
def test_ng_cutoff_helper():
    assert app.ng_acquired_before_cutoff(2025) is True
    assert app.ng_acquired_before_cutoff(2026, 3) is True    # March 2026, before 12 May
    assert app.ng_acquired_before_cutoff(2026, 8) is False   # Aug 2026, after cutoff
    assert app.ng_acquired_before_cutoff(2028) is False


def test_ng_grandfathered_property_flows_losses():
    # 2025 purchase: grandfathered -> NG flows to other income even in FY2027-28.
    r = app.PropertyModel({"year_of_purchase": 2025}).run()
    fy2028 = next(y for y in r["years"] if y["calendar_year"] == 2028)
    assert fy2028["ng_quarantined"] is False
    assert fy2028["ng_saving"] > 0


def test_ng_established_post_cutoff_quarantined_from_fy2028():
    r = app.PropertyModel({"year_of_purchase": 2027, "purchase_month": 7, "new_or_established": "Established"}).run()
    assert r["years"][0]["ng_quarantined"] is True
    assert r["years"][0]["ng_saving"] == 0.0
    assert r["years"][0]["carried_loss"] > 0


def test_ng_new_build_post_cutoff_still_flows():
    r = app.PropertyModel({"year_of_purchase": 2028, "new_or_established": "New"}).run()
    assert all(not y["ng_quarantined"] for y in r["years"][:r["meta"]["sale_year"]])


# CGT apportionment
def test_cgt_sold_before_2027_uses_legacy_discount():
    r = app.PropertyModel({"year_of_purchase": 2024, "target_sale_year": 2,
                           "hold_period_years": 2}).run()
    assert r["cgt"]["combined"]["regime"] == "pre2027"


def test_cgt_apportioned_split_sums():
    c = app.PropertyModel({}).run()["cgt"]["inv1"]
    assert c["regime"] == "indexation_30min"
    assert c["cgt_tax"] == pytest.approx(c["pre_tax"] + c["post_tax"], abs=1.0)


def test_cgt_acquired_after_2027_fully_indexed():
    c = app.PropertyModel({"year_of_purchase": 2028}).run()["cgt"]["combined"]
    assert c["regime"] == "indexation_30min"
    assert c["pre_gain"] == 0.0
    assert c["indexed_cost_base"] > c["adjusted_cost_base"]


def test_cgt_30pct_min_tax_binds_for_low_mtr():
    # Low-income owner (mtr ~16%+2%) -> post-2027 portion floored at 30%.
    c = app.PropertyModel({"inv1_other_income": 30_000, "inv2_other_income": 30_000,
                           "year_of_purchase": 2028}).run()["cgt"]["inv1"]
    assert c["min_tax_applied"] is True


def test_cgt_new_build_elects_better_method():
    c = app.PropertyModel({"new_or_established": "New"}).run()["cgt"]["inv1"]
    assert c["elected"] in ("old", "new")
    assert c["cgt_tax"] == pytest.approx(min(c["old_method_tax"], c["new_method_tax"]), abs=1.0)


# Regime comparison
def test_regime_comparison_costs_established_post_cutoff():
    r = app.PropertyModel({"year_of_purchase": 2027, "new_or_established": "Established"}).run()
    rc = r["regime_comparison"]
    # Undiscounted totals can come out close to even; the annual return shows the cost.
    assert rc["ng_benefit_impact"] < 0
    assert rc["irr_new"] == pytest.approx(r["kpis"]["irr"], abs=1e-4)
    assert rc["irr_new"] < rc["irr_old"]
    assert r["regime_comparison"]["reforms_apply"] is True


# Tax tools
def test_tax_schedule_gearing_benefit_identity():
    r = app.PropertyModel({}).run()
    row = r["tax_schedule"]["inv1"][0]
    assert row["gearing_benefit"] == pytest.approx(row["tax_without"] - row["tax_with"], abs=0.01)
    assert len(r["tax_schedule"]["inv1"]) == r["meta"]["sale_year"]


def test_carried_loss_schedule_reconciles():
    r = app.PropertyModel({"year_of_purchase": 2027, "new_or_established": "Established"}).run()
    sched = r["carried_loss_schedule"]
    total_added = sum(x["loss_added"] for x in sched)
    total_absorbed = sum(x["loss_absorbed"] for x in sched)
    assert total_added - total_absorbed == pytest.approx(sched[-1]["carried_loss_balance"], abs=1.0)
    assert all(x["carried_loss_balance"] >= -0.01 for x in sched)


def test_cgt_worksheet_present():
    w = app.PropertyModel({}).run()["cgt_worksheet"]
    assert "lines" in w and len(w["lines"]) > 5
    assert w["regime"] in ("discount_50", "pre2027", "indexation_30min")


def test_tax_tool_blocks_in_calculate(client):
    data = client.post("/api/calculate", json={}).get_json()
    for key in ("tax_schedule", "cgt_worksheet", "carried_loss_schedule", "regime_comparison"):
        assert key in data


# ─────────────────────────────────────────────────────────────────────────────
#  ROADMAP STEP 1 — carried-loss offset at sale (P0)
# ─────────────────────────────────────────────────────────────────────────────

def test_carried_loss_applied_against_gain_at_sale():
    r = app.PropertyModel({"year_of_purchase": 2027, "new_or_established": "Established"}).run()
    c = r["cgt"]["combined"]
    bal = r["carried_loss_schedule"][-1]["carried_loss_balance"]
    assert bal > 0
    assert c["carried_loss_applied"] + c["carried_loss_expired"] == pytest.approx(bal, abs=1.0)
    assert c["carried_loss_applied"] > 0


def test_stored_losses_come_off_the_discounted_gain_first():
    # s 102-5 steps 3-4: deferred (pre-1 Jul 2027) residential gain, then the later gain,
    # both before the discount.
    k = dict(cost_base=794_650.0, sale_proceeds=1_343_135.77, selling_costs=36_578.39,
             div43_claimed=0, div40_recapture=0, hold_years=10, mtr=0.395, cgt_discount=0.5,
             inflation_rate=0.03, pp_share=750_000, pre_years=2)
    base = app.cgt_calculation_apportioned(**k)
    pre = base["pre_gain"]
    assert 0 < pre < 100_000
    loss = app.cgt_calculation_apportioned(**k, carried_loss=100_000)
    assert base["cgt_tax"] - loss["cgt_tax"] == pytest.approx(
        pre * 0.5 * 0.395 + (100_000 - pre) * 0.395, abs=1.0)
    lo0 = app.cgt_calculation_apportioned(**{**k, "mtr": 0.18, "pre_years": 0})
    lo = app.cgt_calculation_apportioned(**{**k, "mtr": 0.18, "pre_years": 0}, carried_loss=50_000)
    assert lo0["cgt_tax"] - lo["cgt_tax"] == pytest.approx(50_000 * 0.30, abs=1.0)


def test_carried_loss_zero_for_grandfathered_keeps_snapshot():
    c = app.PropertyModel({}).run()["cgt"]["combined"]
    assert c["carried_loss_applied"] == 0.0


def test_legacy_cgt_carried_loss_before_discount():
    # 50%-discount path: loss offsets the gross gain BEFORE discount.
    with_loss = app.cgt_calculation(800_000, 1_200_000, 30_000, 0, 0, 10, 0.40, 0.50,
                                    carried_loss=100_000)
    no_loss = app.cgt_calculation(800_000, 1_200_000, 30_000, 0, 0, 10, 0.40, 0.50)
    assert no_loss["cgt_tax"] - with_loss["cgt_tax"] == pytest.approx(100_000 * 0.5 * 0.40, abs=1.0)
    assert with_loss["carried_loss_applied"] == 100_000


def test_carried_loss_excess_expires():
    # Loss bigger than the gain: applied capped at the gain, remainder expires.
    r = app.cgt_calculation(800_000, 850_000, 30_000, 0, 0, 10, 0.40, 0.50,
                            carried_loss=500_000)
    assert r["carried_loss_applied"] == pytest.approx(max(0, r["gross_cg"]), abs=1.0)
    assert r["carried_loss_expired"] == pytest.approx(500_000 - r["carried_loss_applied"], abs=1.0)
    assert r["cgt_tax"] == 0.0


def test_cgt_worksheet_shows_loss_line():
    r = app.PropertyModel({"year_of_purchase": 2027, "new_or_established": "Established"}).run()
    labels = [l["label"] for l in r["cgt_worksheet"]["lines"]]
    assert any("carried-forward" in l for l in labels)


# ─────────────────────────────────────────────────────────────────────────────
#  ROADMAP STEP 2 — server-side input validation (P0)
# ─────────────────────────────────────────────────────────────────────────────

def test_validate_inputs_catches_bad_values():
    assert app.validate_inputs({"purchase_price": -500_000})
    assert app.validate_inputs({"interest_rate": 0.90})
    assert app.validate_inputs({"weekly_rent": "abc"})
    assert app.validate_inputs({"io_period_years": 20, "loan_term_years": 15})
    assert app.validate_inputs({}) == []
    assert app.validate_inputs(dict(app.DEFAULTS)) == []


def test_api_rejects_negative_price(client):
    d = client.post("/api/calculate", json={"purchase_price": -500_000}).get_json()
    assert "error" in d and "purchase price" in d["error"]
    # structured fields carry the raw key for input highlighting
    assert d["fields"][0]["key"] == "purchase_price"


def test_api_rejects_io_longer_than_term(client):
    d = client.post("/api/calculate", json={"io_period_years": 25, "loan_term_years": 20}).get_json()
    assert "error" in d


def test_api_portfolio_rejects_bad_property(client):
    body = {"properties": [{**app.DEFAULTS, "acquisition_year": 2025},
                           {**app.DEFAULTS, "purchase_price": -1}], "portfolio": {}}
    d = client.post("/api/portfolio", json=body).get_json()
    assert "error" in d and "property 2" in d["error"]


def test_api_valid_inputs_still_pass(client):
    d = client.post("/api/calculate", json=dict(app.DEFAULTS)).get_json()
    assert "error" not in d


# ─────────────────────────────────────────────────────────────────────────────
#  ROADMAP STEP 3 — per-year NOI / cap rate / DSCR / ICR
# ─────────────────────────────────────────────────────────────────────────────

def test_coverage_metric_identities(model_result):
    y1 = model_result["years"][0]
    loan1 = model_result["loan"][0]
    assert y1["noi"] == pytest.approx(y1["effective_rental"] - y1["cash_expenses"], abs=0.01)
    assert y1["cap_rate"] == pytest.approx(y1["noi"] / y1["property_value"], abs=1e-3)
    assert y1["dscr"] == pytest.approx(y1["noi"] / loan1["annual_payment"], abs=0.01)
    assert y1["icr"] == pytest.approx(y1["noi"] / y1["interest"], abs=0.01)
    # IO year: payment == interest, so DSCR == ICR.
    assert y1["dscr"] == pytest.approx(y1["icr"], abs=1e-3)


def test_stressed_dscr_below_actual(model_result):
    y1 = model_result["years"][0]
    assert y1["dscr_stressed"] < y1["dscr"]


def test_dscr_none_when_loan_repaid():
    # Fully paid-off tail years: no debt service -> DSCR/ICR None, no crash.
    r = app.PropertyModel({"loan_term_years": 5, "loan_type": "Principal and Interest",
                           "io_period_years": 0}).run()
    assert r["years"][10]["dscr"] is None
    assert r["years"][10]["icr"] is None


# ─────────────────────────────────────────────────────────────────────────────
#  ROADMAP STEP 4 — after-tax benchmark
# ─────────────────────────────────────────────────────────────────────────────

def test_benchmark_mtr_zero_reproduces_pretax():
    pre = app.benchmark_projection(194_650, [], 0.075, 10)
    assert app.benchmark_projection(194_650, [], 0.075, 10, mtr=0.0) == pre
    assert pre == pytest.approx(194_650 * 1.075 ** 10, abs=1.0)


def test_benchmark_after_tax_lower_than_pretax():
    pre = app.benchmark_projection(194_650, [], 0.075, 10)
    post = app.benchmark_projection(194_650, [], 0.075, 10, mtr=0.32, dist_yield=0.02)
    assert post < pre
    # Sanity: tax can't destroy more than the whole gain.
    assert post > 194_650


def test_benchmark_all_growth_only_exit_cgt():
    # dist_yield=0: only exit CGT applies -> FV - gain*0.5*mtr exactly.
    fv = 100_000 * 1.08 ** 10
    expected = fv - (fv - 100_000) * 0.5 * 0.40
    got = app.benchmark_projection(100_000, [], 0.08, 10, mtr=0.40, dist_yield=0.0)
    assert got == pytest.approx(expected, abs=1.0)


def test_overview_benchmark_is_after_tax(model_result):
    # After-tax benchmark must sit below the pre-tax figure computed the same way
    # (same contributions, mtr=0). The benchmark now also invests holding costs.
    atcf = [y["after_tax_cf"] for y in model_result["years"]]
    pre_tax = app.benchmark_projection(model_result["kpis"]["cash_invested"], atcf, 0.075,
                                       model_result["meta"]["sale_year"],
                                       mode="match_cashflows", mtr=0.0)
    assert model_result["returns"]["benchmark_terminal_wealth"] < pre_tax


def test_buy_vs_rent_verdicts_still_directional():
    assert app.buy_vs_rent({"capital_growth_rate": 0.08})["verdict"] == "Buying"
    b = app.buy_vs_rent({"capital_growth_rate": 0.02, "benchmark_return": 0.10})
    assert b["rent_terminal"] > b["buy_terminal"]


# ─────────────────────────────────────────────────────────────────────────────
#  ROADMAP STEP 5 — income growth + vacancy realism
# ─────────────────────────────────────────────────────────────────────────────

def test_income_grows_in_tax_schedule(model_result):
    ts = model_result["tax_schedule"]["inv1"]
    # 120k at 3% for 9 years ≈ 156.6k of salary in the year-10 row.
    assert ts[9]["taxable_income"] > ts[0]["taxable_income"]
    assert ts[9]["marginal_rate"] > ts[0]["marginal_rate"]   # crossed the 135k bracket


def test_income_growth_zero_restores_flat_wages():
    r = app.PropertyModel({"income_growth_rate": 0}).run()
    ts = r["tax_schedule"]["inv1"]
    # Same salary base every year -> taxable differs only by the rental result.
    sal0 = ts[0]["taxable_income"] - r["years"][0]["net_taxable"] * 0.5
    sal9 = ts[9]["taxable_income"] - r["years"][9]["net_taxable"] * 0.5
    assert sal0 == pytest.approx(sal9, abs=1.0)


def test_reletting_haircut_only_in_turnover_years():
    r = app.PropertyModel({"reletting_weeks": 2}).run()
    y4, y5 = r["rentals"][3], r["rentals"][4]     # avg tenancy 3 -> turnover years 4, 7, 10
    assert y4["gross_annual"] * 0.96 - y4["effective_annual"] == pytest.approx(
        y4["gross_annual"] / 52 * 2, abs=1.0)
    assert y5["effective_annual"] == pytest.approx(y5["gross_annual"] * 0.96, abs=0.5)


def test_letting_fee_expense_in_turnover_years():
    r = app.PropertyModel({"letting_fee_weeks": 2}).run()
    assert r["expenses"][3].get("letting_fee", 0) > 0
    assert "letting_fee" not in r["expenses"][4]


def test_vacancy_features_inert_at_defaults(model_result):
    assert "letting_fee" not in model_result["expenses"][3]
    y4 = model_result["rentals"][3]
    assert y4["effective_annual"] == pytest.approx(y4["gross_annual"] * 0.96, abs=0.5)


# ─────────────────────────────────────────────────────────────────────────────
#  ROADMAP STEP 6 — scenarios + Excel export
# ─────────────────────────────────────────────────────────────────────────────

def test_scenario_save_load_delete_roundtrip(client):
    name = "pytest scenario roundtrip"
    saved = client.post("/api/scenarios", json={"name": name, "inputs": {"purchase_price": 810_000}}).get_json()
    assert saved.get("saved")
    listed = client.get("/api/scenarios").get_json()["scenarios"]
    assert any(s["name"] == saved["saved"] for s in listed)
    loaded = client.get("/api/scenarios/" + saved["saved"]).get_json()
    assert loaded["inputs"]["purchase_price"] == 810_000
    deleted = client.delete("/api/scenarios/" + saved["saved"]).get_json()
    assert deleted.get("deleted")
    assert "error" in client.get("/api/scenarios/" + saved["saved"]).get_json()


def test_scenario_save_validates_inputs(client):
    d = client.post("/api/scenarios", json={"name": "bad", "inputs": {"purchase_price": -1}}).get_json()
    assert "error" in d


def test_scenario_name_sanitised(client):
    d = client.post("/api/scenarios", json={"name": "../../evil", "inputs": {}}).get_json()
    assert d.get("saved") == "evil"
    client.delete("/api/scenarios/evil")


def test_export_xlsx(client):
    resp = client.post("/api/export_xlsx", json={})
    assert resp.status_code == 200
    assert resp.data[:2] == b"PK"   # zip magic = real xlsx
    from io import BytesIO
    from openpyxl import load_workbook
    wb = load_workbook(BytesIO(resp.data))
    assert set(wb.sheetnames) == {"Inputs", "Cashflow", "Tax Schedule", "CGT Worksheet"}
    assert wb["Cashflow"].max_row == 31   # header + 30 years


# ─────────────────────────────────────────────────────────────────────────────
#  ROADMAP STEP 8 — LMI capitalisation + structure-aware portfolio pooling
# ─────────────────────────────────────────────────────────────────────────────

def test_lmi_capitalisation_moves_premium_into_loan():
    cash = app.PropertyModel({"deposit_pct": 0.10}).run()
    cap = app.PropertyModel({"deposit_pct": 0.10, "capitalise_lmi": True}).run()
    lmi = cash["acquisition"]["lmi"]
    assert lmi > 0
    assert cap["kpis"]["loan_amount"] == pytest.approx(cash["kpis"]["loan_amount"] + lmi, abs=1.0)
    assert cap["kpis"]["cash_invested"] == pytest.approx(cash["kpis"]["cash_invested"] - lmi, abs=1.0)
    assert cap["years"][0]["interest"] > cash["years"][0]["interest"]
    assert cap["kpis"]["lvr"] > cash["kpis"]["lvr"]


def test_lmi_capitalisation_inert_at_80_lvr(model_result):
    # No LMI at 80% LVR -> flag would do nothing; defaults unchanged.
    assert model_result["kpis"]["loan_amount"] == 600_000.0


def test_portfolio_entity_structure_quarantines_pooling():
    props = [{**app.DEFAULTS, "acquisition_year": 2025, "label": "A"},
             {**app.DEFAULTS, "acquisition_year": 2025, "label": "B"}]
    smsf = app.PortfolioModel({"properties": props,
                               "portfolio": {"ownership_structure": "smsf",
                                             "recycling_enabled": False}}).run()
    ind = app.PortfolioModel({"properties": props,
                              "portfolio": {"recycling_enabled": False}}).run()
    # Geared year: SMSF gets no NG benefit; individuals pool across brackets.
    assert smsf["timeline"][0]["ng_benefit"] == 0.0
    assert ind["timeline"][0]["ng_benefit"] > 0
    # Entity structure flows down to the per-asset returns too.
    assert smsf["assets"][0]["irr_levered"] != ind["assets"][0]["irr_levered"]


def test_portfolio_explicit_property_structure_wins():
    # A property explicitly set to company keeps it inside an smsf-level portfolio.
    props = [{**app.DEFAULTS, "acquisition_year": 2025, "label": "A",
              "ownership_structure": "company"}]
    port = app.PortfolioModel({"properties": props,
                               "portfolio": {"ownership_structure": "smsf",
                                             "recycling_enabled": False}}).run()
    assert port["timeline"][0]["ng_benefit"] == 0.0   # quarantined either way


# ─────────────────────────────────────────────────────────────────────────────
#  ROADMAP STEP 9 — offline assets
# ─────────────────────────────────────────────────────────────────────────────

def test_vendored_assets_exist_and_served(client):
    import os
    vend = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "vendor")
    for f in ("tailwind.js", "chart.umd.min.js", "chartjs-plugin-datalabels.min.js"):
        assert os.path.getsize(os.path.join(vend, f)) > 10_000 or "datalabels" in f
    page = client.get("/").get_data(as_text=True)
    assert "/static/vendor/tailwind.js" in page
    assert "cdn.tailwindcss.com" not in page
    assert client.get("/static/vendor/chart.umd.min.js").status_code == 200


# ─────────────────────────────────────────────────────────────────────────────
#  STRUCTURE SEMANTICS AUDIT — 30% floor scoped to marginal-rate taxpayers
# ─────────────────────────────────────────────────────────────────────────────

def _post2027(structure, **extra):
    base = {"year_of_purchase": 2028, "new_or_established": "Established",
            "weekly_rent": 1500, "purchase_price": 500_000, "deposit_pct": 0.40,
            "ownership_structure": structure, **extra}
    return app.PropertyModel(base).run()["cgt"]["combined"]


def test_new_cgt_rules_cover_individuals_and_trusts_only():
    # SMSF keeps its one-third discount at 15%; a company has no discount and no indexation.
    for structure, extra, keep, rate in (("smsf", {}, 2 / 3, 0.15), ("company", {}, 1, 0.30),
                                         ("company", {"company_tax_rate": 0.25}, 1, 0.25)):
        c = _post2027(structure, **extra)
        assert c["regime"] == "discount_50"
        assert c["cgt_tax"] == pytest.approx(c["gross_cg"] * keep * rate, rel=1e-3)
    for structure in ("individual", "trust"):
        c = _post2027(structure)
        assert c["regime"] == "indexation_30min"
        assert c["post_tax"] >= 0.30 * c["post_gain"]


def test_entity_cgt_full_formula_with_carried_losses():
    # A fund's stored losses are ordinary tax losses, so they come off after its discount.
    r = app.PropertyModel({"year_of_purchase": 2024, "target_sale_year": 2,
                           "hold_period_years": 2, "ownership_structure": "smsf"}).run()
    c = r["cgt"]["combined"]
    carried = r["carried_loss_schedule"][-1]["carried_loss_balance"]
    expected = max(0, max(0, c["gross_cg"]) * (1 - 0.3333) - carried) * 0.15
    assert c["cgt_tax"] == pytest.approx(expected, abs=2.0)
    assert c["carried_loss_applied"] + c["carried_loss_expired"] == pytest.approx(carried, abs=2.0)


def test_positive_gearing_taxed_at_structure_rate():
    pos = {"weekly_rent": 1500, "purchase_price": 500_000, "deposit_pct": 0.40}
    for s, rate in [("smsf", 0.15), ("company", 0.30)]:
        y1 = app.PropertyModel({**pos, "ownership_structure": s}).run()["years"][0]
        assert -y1["ng_saving"] == pytest.approx(y1["net_taxable"] * rate, abs=2.0)


def test_joint_tenants_forces_even_split():
    r = app.PropertyModel({"ownership_type": "Joint Tenants", "inv1_ownership_pct": 0.8}).run()
    assert r["meta"]["inv1_share"] == 0.5


def test_tic_split_uses_each_investors_marginal():
    r = app.PropertyModel({"inv1_ownership_pct": 0.70}).run()
    y1 = r["years"][0]
    m1 = app.marginal_rate(120_000, 0.02, year=2025)
    assert y1["ng_saving_inv1"] == pytest.approx(abs(y1["net_taxable"]) * 0.7 * m1, abs=1.0)


# ─────────────────────────────────────────────────────────────────────────────
#  STRUCTURE AUDIT ROUND 2 — personal attribution + trust beneficiary CGT
# ─────────────────────────────────────────────────────────────────────────────

def test_entity_property_result_stays_out_of_personal_tax():
    # SMSF/company: quarantined results never reach a personal return — the per-year
    # personal tax table and investor cards must show zero personal gearing benefit.
    for s in ("smsf", "company"):
        r = app.PropertyModel({"ownership_structure": s}).run()
        assert r["tax_schedule"]["inv1"][0]["gearing_benefit"] == 0.0
        assert r["tax_schedule"]["inv1"][0]["taxable_income"] == pytest.approx(120_000, abs=1)
        assert r["investors"][0]["ng_saving_y1"] == 0.0


def test_trust_distributes_only_positive_income_to_personal():
    # Geared trust years: nothing reaches beneficiaries' personal returns.
    r = app.PropertyModel({"ownership_structure": "trust"}).run()
    assert r["tax_schedule"]["inv1"][0]["gearing_benefit"] == 0.0


def test_quarantined_individual_shows_no_personal_benefit():
    r = app.PropertyModel({"year_of_purchase": 2027, "purchase_month": 7, "new_or_established": "Established"}).run()
    assert r["tax_schedule"]["inv1"][0]["gearing_benefit"] == 0.0


def test_trust_cgt_at_each_beneficiarys_marginal_rate():
    # Trust gains distribute per beneficiary — inv1 and inv2 must carry DIFFERENT
    # marginal rates when their incomes differ (was wrongly inv1's rate for both).
    # second_hand False so Div 40 recapture exists to test the rate on.
    r = app.PropertyModel({"ownership_structure": "trust",
                           "second_hand_property": False}).run()
    c1, c2 = r["cgt"]["inv1"], r["cgt"]["inv2"]
    # same gain per 50% share, different tax -> different rates applied
    assert c1["gross_cg"] == pytest.approx(c2["gross_cg"], abs=2)
    assert c1["cgt_tax"] > c2["cgt_tax"]
    # recapture at each beneficiary's marginal: 39% vs 32% at sale-year incomes
    assert c1["recapture_tax"] / 9_000 == pytest.approx(0.39, abs=1e-3)
    assert c2["recapture_tax"] / 9_000 == pytest.approx(0.32, abs=1e-3)


# ─────────────────────────────────────────────────────────────────────────────
#  EXTERNAL AUDIT — rate-table currency (HELP marginal system, MLS 2025-26)
# ─────────────────────────────────────────────────────────────────────────────

def test_help_marginal_system_2025_26():
    # Published worked example: $100k income -> 15% of the $33k over $67k = $4,950.
    assert app.help_repayment(100_000, True) == pytest.approx(4_950.0)
    assert app.help_repayment(67_000, True) == 0.0
    assert app.help_repayment(150_000, True) == pytest.approx(8_700 + 25_000 * 0.17)
    assert app.help_repayment(200_000, True) == pytest.approx(20_000.0)   # 10% flat
    assert app.help_repayment(200_000, False) == 0.0


def test_mls_tiers_2025_26():
    assert app.income_tax(100_000, private_health=False)["surcharge"] == 0.0
    assert app.income_tax(110_000, private_health=False)["surcharge"] == pytest.approx(1_100.0)
    assert app.income_tax(150_000, private_health=False)["surcharge"] == pytest.approx(150_000 * 0.0125)
    assert app.income_tax(200_000, private_health=False)["surcharge"] == pytest.approx(3_000.0)


def test_portfolio_recycling_tranche_arithmetic():
    # Independent recomputation: A's usable equity at B's 2029 acquisition funds
    # B's deposit; A's debt rises by exactly the released amount.
    props = [{**app.DEFAULTS, "acquisition_year": 2025, "label": "A", "deposit_source": "cash"},
             {**app.DEFAULTS, "acquisition_year": 2029, "label": "B",
              "deposit_source": "released_equity"}]
    port = app.PortfolioModel({"properties": props, "portfolio": {"recycling_enabled": True}}).run()
    ue = 750_000 * 1.06 ** 5 * 0.80 - 600_000 - 20_000
    ev = [e for e in port["acquisition_events"] if e["label"] == "B"][0]
    assert ev["released_used"] == pytest.approx(min(ev["deposit_required"], ue), abs=2)
    t2029 = [r for r in port["timeline"] if r["calendar_year"] == 2029][0]
    assert t2029["total_debt"] == pytest.approx(1_200_000 + ev["released_used"], abs=600)


def test_monte_carlo_p50_tracks_deterministic():
    mc = app.monte_carlo({}, n=400)
    det = app.PropertyModel({"_skip_regime_comparison": True}).run()["cgt"]["combined"]["after_tax_cg"]
    assert mc["p10"] < mc["p50"] < mc["p90"]
    assert abs(mc["p50"] - det) / det < 0.15


def test_diminishing_value_uses_200pct_rate():
    dv = app.depreciation_schedule(0, 0.025, 18_000, 8, "Diminishing Value", False, True)
    assert dv[0]["div40"] == pytest.approx(4_500.0)
    assert dv[1]["div40"] == pytest.approx(3_375.0)


# ─────────────────────────────────────────────────────────────────────────────
#  PUBLIC LAUNCH — client PDF, public mode, simulation guardrails
# ─────────────────────────────────────────────────────────────────────────────

def test_client_pdf_report_full_content(client):
    resp = client.post("/api/export_pdf", json={})
    assert resp.status_code == 200 and resp.data[:5] == b"%PDF-"
    from io import BytesIO
    from pypdf import PdfReader
    reader = PdfReader(BytesIO(resp.data))
    assert len(reader.pages) >= 7
    txt = "\n".join(p.extract_text() for p in reader.pages)
    for section in ("Executive Summary", "Your Inputs", "Wealth Build", "30-Year Cashflow",
                    "Tax Analysis", "CGT Worksheet", "Risk Analysis", "Stress Tests",
                    "Monte Carlo", "Disclaimer", "Per-Year Tax Position"):
        assert section in txt, f"PDF missing section: {section}"


def test_public_mode_disables_server_scenarios(client, monkeypatch):
    monkeypatch.setattr(app, "PUBLIC_MODE", True)
    assert client.get("/api/defaults").get_json()["public_mode"] is True
    save = client.post("/api/scenarios", json={"name": "x", "inputs": {}}).get_json()
    assert "error" in save and "browser" in save["error"]
    assert client.get("/api/scenarios").get_json()["scenarios"] == []
    assert "error" in client.get("/api/scenarios/x").get_json()


def test_local_mode_scenarios_still_work(client):
    assert client.get("/api/defaults").get_json()["public_mode"] is False
    saved = client.post("/api/scenarios", json={"name": "local ok", "inputs": {}}).get_json()
    assert saved.get("saved")
    client.delete("/api/scenarios/" + saved["saved"])


def test_montecarlo_n_capped(client):
    d = client.post("/api/montecarlo", json={"base_inputs": {}, "n": 99_999}).get_json()
    assert "error" not in d
    assert len(d["samples"]) <= 1_000


def test_simulation_throttle(client):
    first = client.post("/api/montecarlo", json={"base_inputs": {}, "n": 50}).get_json()
    assert "error" not in first
    second = client.post("/api/montecarlo", json={"base_inputs": {}, "n": 50}).get_json()
    assert "error" in second and "try again" in second["error"]
    app._last_sim.clear()


def test_sim_throttle_is_race_free():
    # Two requests arriving at the same instant: exactly one passes, one throttles.
    import threading
    app._last_sim.clear()
    barrier = threading.Barrier(2)
    results = []
    def hit():
        barrier.wait()
        with app.app.test_request_context(headers={"X-Forwarded-For": "203.0.113.9"}):
            results.append(app._sim_throttled())
    ts = [threading.Thread(target=hit) for _ in range(2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(results) == [False, True]
    app._last_sim.clear()


def test_simulation_global_concurrency_cap():
    # While one simulation holds the slot, a second request is refused regardless of IP.
    app._last_sim.clear()
    assert app._sim_slots.acquire(blocking=False)   # occupy the slot (simulate a running MC)
    try:
        c = app.app.test_client()
        d = c.post("/api/montecarlo",
                   json={"base_inputs": {}, "n": 50},
                   headers={"X-Forwarded-For": "198.51.100.7"}).get_json()
        assert "error" in d and "already running" in d["error"]
    finally:
        app._sim_slots.release()
    # Slot free again -> runs.
    d = app.app.test_client().post("/api/montecarlo", json={"base_inputs": {}, "n": 50}).get_json()
    assert "error" not in d
    app._last_sim.clear()


# ─────────────────────────────────────────────────────────────────────────────
#  NEGATIVE-GEARING LABELLING — the year-1 saving must describe its own regime
# ─────────────────────────────────────────────────────────────────────────────

def _report_text(overrides):
    from io import BytesIO
    from pypdf import PdfReader
    pdf = app.build_pdf(overrides, app.PropertyModel(overrides).run())
    return "\n".join(p.extract_text() for p in PdfReader(BytesIO(pdf)).pages[:2])


@pytest.mark.parametrize("overrides,expected", [
    # grandfathered (pre-12 May 2026): losses flow for the whole hold
    ({"year_of_purchase": 2025}, "year 1, both investors"),
    # established, bought after the cutoff but before 1 Jul 2027 -> yr 1 only
    ({"year_of_purchase": 2026, "purchase_month": 7,
      "new_or_established": "Established"}, "losses to 30 Jun 2027 only, then"),
    # established, bought once the reform is in force -> never offsets salary
    ({"year_of_purchase": 2027, "purchase_month": 7, "state": "NSW"}, "quarantined - none against salary"),
    # new build is exempt from the quarantine
    ({"year_of_purchase": 2028, "state": "QLD",
      "new_or_established": "New"}, "year 1, both investors"),
    # entity structures quarantine regardless of date
    ({"ownership_structure": "smsf"}, "quarantined - none against salary"),
    # positively geared: no loss exists — must NOT be described as quarantined
    ({"weekly_rent": 1600, "purchase_price": 450_000,
      "deposit_pct": 0.40}, "positively geared - no offset"),
])
def test_ng_saving_labelled_by_regime(overrides, expected):
    assert expected in _report_text(overrides)


def test_positively_geared_not_called_quarantined():
    txt = _report_text({"weekly_rent": 1600, "purchase_price": 450_000, "deposit_pct": 0.40})
    assert "quarantined" not in txt.split("Health checks")[0]


# ─────────────────────────────────────────────────────────────────────────────
#  EXTERNAL REVIEW REGRESSIONS (July 2026 review, items 1, 3, 4, 8 + modelling)
# ─────────────────────────────────────────────────────────────────────────────

def test_review1_single_ng_engine(model_result):
    # The cashflow engine and the per-year tax schedule must produce the SAME
    # lifetime benefit per investor (previously flat-marginal vs exact disagreed).
    sale = model_result["meta"]["sale_year"]
    for key in ("inv1", "inv2"):
        eng = sum(y["ng_saving_" + key] for y in model_result["years"][:sale])
        sched = sum(r["gearing_benefit"] for r in model_result["tax_schedule"][key])
        assert eng == pytest.approx(sched, abs=2.0)


def test_review1_exact_beats_flat_across_bracket():
    # Year where the grown salary sits just above a bracket floor: part of the loss
    # is relieved at the lower rate — the exact method must be BELOW salary-mtr x loss.
    r = app.PropertyModel({}).run()
    y5 = r["years"][4]                      # FY2029-30, inv1 salary ~135k
    sal5 = 120_000 * 1.03 ** 4
    flat = abs(y5["net_taxable"]) * 0.5 * app.marginal_rate(sal5, 0.02, year=2029)
    assert y5["ng_saving_inv1"] < flat - 1


def test_review3_portfolio_ties_to_overview(model_result):
    port = app.PortfolioModel({"properties": [{**app.DEFAULTS, "acquisition_year": 2025,
                                               "label": "A"}], "portfolio": {}}).run()
    assert port["kpis"]["final_portfolio_wealth"] == pytest.approx(
        model_result["kpis"]["total_wealth"], abs=500)
    assert port["kpis"]["portfolio_irr_levered"] == pytest.approx(
        model_result["kpis"]["irr"], abs=0.002)


def test_review4_no_phantom_div40_on_defaults(model_result):
    assert all(d["div40"] == 0.0 for d in model_result["depreciation"])
    assert model_result["cgt"]["combined"]["recapture_tax"] == 0.0
    # New builds still claim their (new) plant even if the flag is stale-True.
    nb = app.PropertyModel({"new_or_established": "New", "second_hand_property": True}).run()
    assert nb["depreciation"][0]["div40"] > 0


def test_review8_one_benchmark(model_result):
    # Overview terminal wealth and buy-vs-rent buy-side are the same realized number,
    # and the two index benchmarks are within cosmetic distance of each other.
    b = app.buy_vs_rent({})
    assert b["buy_terminal"] == pytest.approx(
        model_result["returns"]["property_terminal_wealth"], abs=500)
    assert abs(b["rent_terminal"] - model_result["returns"]["benchmark_terminal_wealth"])         < 0.02 * b["rent_terminal"]


def test_review_realized_wealth_not_double_counted(model_result):
    # total wealth == net sale proceeds + banked cashflow (nothing counted twice)
    sy = model_result["years"][model_result["meta"]["sale_year"] - 1]
    expected = model_result["portfolio"]["net_sale_proceeds"] + sy["cum_atcf"]
    assert model_result["kpis"]["total_wealth"] == pytest.approx(expected, abs=2)


def test_review_lmi_market_rates():
    assert app.lmi_estimate(0.95, 712_500) / 712_500 == pytest.approx(0.045, abs=1e-4)
    assert app.lmi_estimate(0.90, 675_000) / 675_000 == pytest.approx(0.022, abs=1e-4)
    assert app.lmi_estimate(0.80, 600_000) == 0.0


def test_review_sensitivity_table1_is_irr():
    d = app.sensitivity_table({}, 1)
    assert "IRR" in d["title"]
    # values vary ACROSS the interest-rate axis now (the old CG grid did not)
    row = d["matrix"][3]
    assert max(row) - min(row) > 0.1


# ─────────────────────────────────────────────────────────────────────────────
#  COMPLEXITY REVIEW ("Is it too complicated?") — specific-problems fixes
# ─────────────────────────────────────────────────────────────────────────────

def test_complexity_capital_only_keeps_repairs_deductible():
    # Entering capital improvements alone must NOT silently zero the standard
    # repairs line (the UI now shows a single Repairs & Maintenance field).
    base = app.PropertyModel({}).run()
    cap = app.PropertyModel({"capital_improvements": 40_000}).run()
    assert (cap["expenses"][0]["repairs_maintenance"]
            == pytest.approx(base["expenses"][0]["repairs_maintenance"], abs=0.01))


def test_complexity_repairs_override_still_wins():
    r = app.PropertyModel({"repairs": 1_500, "capital_improvements": 40_000}).run()
    assert r["expenses"][0]["repairs_maintenance"] == pytest.approx(1_500.0, abs=0.01)


def test_complexity_loan_establishment_is_a_real_input():
    # The $800 default is no longer hidden: it validates and moves the deduction.
    assert "loan_establishment" in app.VALIDATION
    on = app.PropertyModel({}).run()
    off = app.PropertyModel({"loan_establishment": 0}).run()
    diff = on["tax_detail"]["borrowing_cost_y1"] - off["tax_detail"]["borrowing_cost_y1"]
    assert diff == pytest.approx(800 / 5, abs=0.5)


def test_complexity_pdf_has_glossary(client):
    resp = client.post("/api/export_pdf", json={})
    assert resp.status_code == 200
    from io import BytesIO
    from pypdf import PdfReader
    txt = "\n".join(p.extract_text() for p in PdfReader(BytesIO(resp.data)).pages)
    assert "Glossary" in txt
    assert "Internal rate of return" in txt
    assert "Debt service cover ratio" in txt


# ─────────────────────────────────────────────────────────────────────────────
#  PURCHASE-DATE DEFAULT, ONGOING WEEKLY COST, CGT LABELS, LICENCE LINE
# ─────────────────────────────────────────────────────────────────────────────

def _cgt_health(r):
    return next(h["msg"] for h in r["health"] if h["msg"].startswith("Held "))


def test_served_defaults_are_dated_today(client):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone(timedelta(hours=10)))
    d = client.get("/api/defaults").get_json()["defaults"]
    assert (d["year_of_purchase"], d["purchase_month"]) == (now.year, now.month)
    starter = client.get("/api/portfolio_defaults").get_json()["starter_property"]
    assert starter["acquisition_year"] == now.year
    assert app.DEFAULTS["year_of_purchase"] == 2025   # engine baseline stays reproducible


def test_part_typed_year_is_rejected(client):
    err = client.post("/api/calculate", json={"year_of_purchase": 202}).get_json()["error"]
    assert "between 2000 and 2060" in err


def test_ongoing_weekly_cost_reported_when_saving_stops():
    k = app.PropertyModel({"year_of_purchase": 2026, "purchase_month": 12}).run()
    assert k["kpis"]["weekly_holding_ongoing"] == pytest.approx(k["years"][1]["after_tax_cf"] / 52, abs=0.01)
    assert k["kpis"]["weekly_holding_ongoing"] < k["kpis"]["weekly_holding_cost"]
    assert k["kpis"]["weekly_ongoing_year"] == 2


@pytest.mark.parametrize("over", [
    {"year_of_purchase": 2025},                                  # grandfathered
    {"year_of_purchase": 2026, "purchase_month": 12, "new_or_established": "New"},
    {"year_of_purchase": 2027, "purchase_month": 7},             # year 1 already excludes it
])
def test_no_ongoing_cost_when_year_one_is_representative(over):
    assert app.PropertyModel(over).run()["kpis"]["weekly_holding_ongoing"] is None


@pytest.mark.parametrize("over,expected", [
    ({"year_of_purchase": 2024, "target_sale_year": 2}, "eligible for 50% CGT discount"),
    ({"year_of_purchase": 2026, "purchase_month": 12}, "50% CGT discount only on growth to 30 Jun 2027"),
    ({"year_of_purchase": 2028}, "no CGT discount; inflation-indexed cost base and a 30% minimum tax"),
    ({"year_of_purchase": 2028, "ownership_structure": "company"}, "no CGT discount"),
])
def test_cgt_label_matches_rules(over, expected):
    assert expected in _cgt_health(app.PropertyModel(over).run())


def test_new_build_electing_old_method_is_labelled_and_adds_up():
    r = app.PropertyModel({"year_of_purchase": 2026, "purchase_month": 12, "new_or_established": "New"}).run()
    w, c = r["cgt_worksheet"], r["cgt"]["combined"]
    assert w["elected"] == "old"
    assert w["regime_label"] == "50% discount (new-build election)"
    assert c["taxable_capital_gain"] == pytest.approx(c["gross_cg"] / 2, abs=1)
    assert not any("indexed" in li["label"] for li in w["lines"])
    assert r["tax_detail"]["ng_grandfathered"] and r["tax_detail"]["ng_exempt_new_build"]


@pytest.mark.parametrize("path", ["/", "/?calc=repayment-model"])
def test_licence_line(client, path):
    html = client.get(path).get_data(as_text=True)
    assert "Australian Credit Licence 390261" in html
    assert "240557" not in html


# ─────────────────────────────────────────────────────────────────────────────
#  HOLDING YEARS THAT STRADDLE 1 JUL 2027
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("year,month,months_open", [
    (2026, 7, 12), (2026, 12, 7), (2027, 1, 6), (2027, 6, 1), (2027, 7, 0), (2027, 12, 0),
])
def test_year_one_saving_counts_only_months_before_reform(year, month, months_open):
    r = app.PropertyModel({"year_of_purchase": year, "purchase_month": month}).run()
    y1 = r["years"][0]
    loss = -y1["net_taxable"]
    # both default owners sit in the 30% bracket, + 2% Medicare
    assert y1["ng_saving"] == pytest.approx(loss * months_open / 12 * 0.32, abs=1)
    assert y1["carried_loss"] == pytest.approx(loss * (12 - months_open) / 12, abs=1)
    assert sum(i["ng_saving_y1"] for i in r["investors"]) == pytest.approx(y1["ng_saving"], abs=1)
    assert r["carried_loss_schedule"][0]["loss_added"] == pytest.approx(y1["carried_loss"], abs=1)


def test_purchase_just_after_cutoff_straddles_in_year_two():
    ys = app.PropertyModel({"year_of_purchase": 2026, "purchase_month": 5}).run()["years"]
    assert [y["ng_open_share"] for y in ys[:3]] == [1.0, pytest.approx(2 / 12, abs=1e-3), 0.0]


def test_profit_in_straddling_year_is_taxed_in_full():
    o = {"weekly_rent": 1600, "purchase_price": 450_000, "deposit_pct": 0.40}
    a = app.PropertyModel({**o, "year_of_purchase": 2027, "purchase_month": 1}).run()["years"][0]
    b = app.PropertyModel({**o, "year_of_purchase": 2025}).run()["years"][0]
    assert a["net_taxable"] > 0 and a["carried_loss"] == 0
    assert a["ng_saving"] == pytest.approx(b["ng_saving"], abs=5)


def test_cgt_discount_covers_only_months_before_reform():
    pre = [app.PropertyModel({"year_of_purchase": y, "purchase_month": m}).run()["cgt"]["combined"]["pre_gain"]
           for y, m in ((2026, 7), (2026, 12), (2027, 1), (2027, 6), (2027, 7))]
    assert pre == sorted(pre, reverse=True) and pre[-1] == 0
    # Jul 2026: a year's growth on $750k has to beat $43,470 of buying costs first, less the
    # one year of building depreciation claimed by then.
    assert pre[0] == pytest.approx(max(0, 750_000 * 1.06 - (793_470 - 5_000)), abs=1)


def test_buying_costs_not_lost_when_growth_before_reform_is_small():
    o = {"construction_cost": 0, "purchase_month": 6, "year_of_purchase": 2027}
    june = app.PropertyModel(o).run()["cgt"]["combined"]
    assert june["pre_gain"] == 0
    assert june["indexed_cost_base"] >= june["adjusted_cost_base"]


def test_one_year_hold_across_reform_is_not_fully_discounted():
    r = app.PropertyModel({"year_of_purchase": 2026, "purchase_month": 12, "target_sale_year": 1}).run()
    assert r["cgt"]["combined"]["regime"] == "indexation_30min"
    assert "only on growth to 30 Jun 2027" in _cgt_health(r)


# ─────────────────────────────────────────────────────────────────────────────
#  PORTFOLIO: 2026-27 NEGATIVE GEARING RULES
# ─────────────────────────────────────────────────────────────────────────────

def _pf(*props, **cfg):
    return app.PortfolioModel({"properties": [{**app.DEFAULTS, **p} for p in props],
                               "portfolio": {"recycling_enabled": False, **cfg}})


@pytest.mark.parametrize("over", [
    {"acquisition_year": 2025, "purchase_month": 6},
    {"acquisition_year": 2026, "purchase_month": 12},
    {"acquisition_year": 2027, "purchase_month": 1},
    {"acquisition_year": 2027, "purchase_month": 7},
    {"acquisition_year": 2027, "purchase_month": 7, "new_or_established": "New"},
    {"acquisition_year": 2027, "purchase_month": 7, "ownership_structure": "smsf"},
    {"acquisition_year": 2027, "purchase_month": 7, "weekly_rent": 1100},   # loss turns to profit
])
def test_one_property_portfolio_matches_main_calculator(over):
    single = app.PropertyModel({**over, "year_of_purchase": over["acquisition_year"]}).run()
    port = _pf(over).run()
    for y, t in zip(single["years"], port["timeline"]):
        assert t["consolidated_after_tax_cf"] == pytest.approx(y["after_tax_cf"], abs=2)
    assert port["assets"][0]["after_tax_cg"] == pytest.approx(single["kpis"]["after_tax_cg"], abs=5)
    if over.get("ownership_structure") != "smsf":
        peak = max(x["carried_loss_balance"] for x in single["carried_loss_schedule"])
        assert port["kpis"]["peak_stored_losses"] == pytest.approx(peak, abs=5)


def test_each_property_follows_its_own_purchase_date():
    # Second property copies the first one's 2025 inputs but is bought in 2029.
    port = _pf({"acquisition_year": 2025, "year_of_purchase": 2025},
               {"acquisition_year": 2029, "year_of_purchase": 2025}).run()
    t = {r["calendar_year"]: r for r in port["timeline"]}
    assert t[2028]["stored_losses"] == 0
    second = app.PropertyModel({"year_of_purchase": 2029}).run()["years"][0]
    assert t[2029]["stored_losses"] == pytest.approx(-second["net_taxable"], abs=2)


def test_stored_losses_offset_other_rental_profit():
    loss = {"acquisition_year": 2028, "purchase_month": 7}
    profit = {**loss, "weekly_rent": 1100, "deposit_pct": 0.40}
    a = app.PropertyModel({**loss, "year_of_purchase": 2028}).run()["years"][0]["net_taxable"]
    b = app.PropertyModel({**profit, "year_of_purchase": 2028}).run()["years"][0]["net_taxable"]
    assert a < 0 < b < -a   # year 1: the loss is bigger than the other property's profit
    y1 = _pf(loss, profit).run()["timeline"][0]
    assert y1["ng_benefit"] == pytest.approx(0, abs=0.5)   # no tax on the profit, no salary offset
    assert y1["stored_losses"] == pytest.approx(-(a + b), abs=2)


def test_pooled_losses_reduce_first_gain_and_are_used_once():
    early = {"acquisition_year": 2028, "purchase_month": 7, "target_sale_year": 3, "capital_growth_rate": 0.12}
    late = {"acquisition_year": 2028, "purchase_month": 7, "target_sale_year": 10}
    port = _pf(early, late).run()
    alone = [_pf(p).run() for p in (early, late)]
    # selling the first property uses the other one's stored losses too...
    assert port["assets"][0]["after_tax_cg"] > alone[0]["assets"][0]["after_tax_cg"]
    # ...so they are no longer there when the second is sold
    assert port["assets"][1]["after_tax_cg"] < alone[1]["assets"][0]["after_tax_cg"]
    # nothing is used twice: every dollar stored is applied, or left over at the end
    m = _pf(early, late)
    assets = m._build_assets()
    ty = m._tax_by_year(assets, 2028, 2037)
    stored = sum(-y["net_taxable"] for a, n in zip(assets, (3, 10)) for y in a["res"]["years"][:n]
                 if y["net_taxable"] < 0)
    applied = sum(a["res"]["cgt"][o]["carried_loss_applied"] for a in assets for o in ("inv1", "inv2"))
    assert applied + ty[2037]["stored"] == pytest.approx(stored, abs=5)


def test_land_tax_on_stored_loss_property_is_not_a_salary_deduction():
    p = {"acquisition_year": 2028, "purchase_month": 7, "land_value": 900_000}
    y1 = _pf(p).run()["timeline"][0]
    assert y1["land_tax"] > 0
    assert y1["ng_benefit"] == pytest.approx(0, abs=0.5)
    bare = app.PropertyModel({"year_of_purchase": 2028, "purchase_month": 7}).run()["years"][0]["net_taxable"]
    assert y1["stored_losses"] == pytest.approx(-bare + y1["land_tax"], abs=2)


# ─────────────────────────────────────────────────────────────────────────────
#  PRE-LAUNCH AUDIT, DECEMBER 2026
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("state,duties", [   # investor, at $500k / $750k / $1m / $2m / $4m
    ("NSW", (16_687, 27_937, 39_187, 91_287, 203_237)),
    ("VIC", (25_070, 40_070, 55_000, 110_000, 240_000)),
    ("QLD", (15_925, 26_775, 38_025, 95_525, 210_525)),
    ("SA", (21_330, 35_080, 48_830, 103_830, 213_830)),
    ("WA", (17_765, 29_740.5, 42_615.5, 94_115.5, 197_115.5)),
    ("TAS", (18_247.5, 28_935, 40_185, 85_185, 175_185)),
    ("ACT", (11_400, 22_200, 36_950, 90_800, 181_600)),
    ("NT", (23_928.6, 37_125, 49_500, 99_000, 230_000)),
])
def test_stamp_duty_every_state(state, duties):
    for price, duty in zip((5e5, 7.5e5, 1e6, 2e6, 4e6), duties):
        assert app.stamp_duty(price, state)["duty"] == pytest.approx(duty, abs=1)


@pytest.mark.parametrize("state,taxes", [   # individual, land at $300k / $450k / $700k / $1.2m / $2.5m
    ("NSW", (0, 0, 0, 2_100, 22_900)), ("VIC", (1_350, 1_800, 2_850, 6_450, 23_400)),
    ("QLD", (0, 0, 1_500, 7_800, 29_250)), ("SA", (0, 0, 0, 1_320, 15_920)),
    ("WA", (0, 375, 1_000, 3_550, 21_550)), ("TAS", (837.5, 1_512.5, 4_737.5, 12_237.5, 31_737.5)),
    ("ACT", (3_698, 5_558, 8_658, 14_878, 31_178)), ("NT", (0, 0, 0, 0, 0)),
])
def test_land_tax_every_state(state, taxes):
    for value, tax in zip((3e5, 4.5e5, 7e5, 1.2e6, 2.5e6), taxes):
        assert app.land_tax(value, state)["land_tax"] == pytest.approx(tax, abs=1)


@pytest.mark.parametrize("state", list(app.STAMP_DUTY) + ["NT"])
def test_stamp_duty_never_falls_as_price_rises(state):
    duties = [app.stamp_duty(p, state)["duty"] for p in range(50_000, 6_000_000, 25_000)]
    assert duties == sorted(duties)


def test_foreign_surcharges():
    for state, rate in (("NSW", .09), ("VIC", .08), ("QLD", .08), ("SA", .07), ("WA", .07),
                        ("TAS", .08), ("ACT", 0), ("NT", 0)):
        extra = (app.stamp_duty(8e5, state, foreign_purchaser=True)["duty"]
                 - app.stamp_duty(8e5, state)["duty"])
        assert extra == pytest.approx(8e5 * rate, abs=1)


@pytest.mark.parametrize("salary,gain,top_up", [(20_000, 60_000, 4_000), (20_000, 300_000, 0), (100_000, 100_000, 0)])
def test_minimum_tax_is_a_top_up_on_the_whole_gain(salary, gain, top_up):
    assert app.GainTax(income=salary, year=2027).split(0, gain)["top_up"] == pytest.approx(top_up, abs=1)


def test_large_gain_climbs_through_the_brackets():
    # $100k salary plus a $200k taxable gain, 2027-28: 35k at 30%, 55k at 37%, 110k at 45%, + Medicare
    tax = app.GainTax(income=100_000, year=2027).split(200_000)["discounted"]
    assert tax == pytest.approx(35_000 * .30 + 55_000 * .37 + 110_000 * .45 + 4_000, abs=1)


def test_cgt_matches_hand_calculation():
    """Written from the Act and the Apportioning Determination, not from the engine."""
    def basic(x):
        return sum(max(0, min(x, hi) - lo) * r for lo, hi, r in
                   ((18_200, 45_000, .14), (45_000, 135_000, .30), (135_000, 190_000, .37), (190_000, 1e12, .45)))
    m = app.PropertyModel({"year_of_purchase": 2026, "purchase_month": 12}).run()
    before, after = 7 / 12, 10 - 7 / 12
    sale = 750_000 * 1.06 ** 10
    net = sale * .975 - 3_000
    value = 750_000 * 1.06 ** before
    first = value - (793_470 - 5_000 * before)
    later = net - (value - 5_000 * after) * 1.03 ** after
    assert first < 0
    taxable = (later + first - m["years"][9]["carried_loss"]) / 2
    tax = sum(basic(s * 1.03 ** 9 + taxable) - basic(s * 1.03 ** 9) + .02 * taxable for s in (120_000, 85_000))
    assert m["cgt"]["combined"]["cgt_tax"] == pytest.approx(tax, abs=2)


def test_hold_period_and_sale_year_are_one_setting():
    a = app.PropertyModel({"hold_period_years": 20}).run()
    b = app.PropertyModel({"target_sale_year": 20}).run()
    assert a["meta"]["sale_year"] == b["meta"]["sale_year"] == 20
    assert a["kpis"]["irr"] == b["kpis"]["irr"]


def test_property_loan_matches_the_repayment_modeller():
    # $600k, 6.25%, 30 years P&I: $3,694.30 a month
    y1 = app.PropertyModel({"loan_type": "Principal & Interest"}).run()["loan"][0]
    assert y1["annual_payment"] == pytest.approx(12 * 3_694.30, abs=1)


def test_interest_only_for_the_whole_term_is_rejected():
    bad = {"loan_type": "Interest Only", "io_period_years": 15, "loan_term_years": 15}
    assert any(e["key"] == "io_period_years" for e in app.validate_inputs({**app.DEFAULTS, **bad}))


def test_2026_27_help_and_surcharge_thresholds():
    assert app.help_repayment(69_528, True, 2026) == 0
    assert app.help_repayment(100_000, True, 2026) == pytest.approx((100_000 - 69_528) * .15)
    assert app.medicare_levy_surcharge(104_000, False, 2026) == 0
    assert app.medicare_levy_surcharge(104_000, False, 2025) == 0.01


def test_rental_loss_does_not_cut_help_repayments():
    m = app.PropertyModel({"inv1_hecs_debt": True}).run()
    n = app.PropertyModel({}).run()
    assert m["years"][0]["ng_saving"] == pytest.approx(n["years"][0]["ng_saving"], abs=0.05)


def test_index_comparison_uses_the_new_cgt_rules_after_2027():
    k = dict(cash_invested=100_000, annual_out_of_pocket=[], benchmark_return=0.08, sale_year=10, mtr=0.40)
    got = app.benchmark_projection(**k, pre_years=0, inflation=0.03)
    fv = 100_000 * 1.08 ** 10
    assert got == pytest.approx(fv - (fv - 100_000 * 1.03 ** 10) * 0.40, abs=1)


def test_index_figure_is_the_same_everywhere():
    o = {"year_of_purchase": 2026, "purchase_month": 12}
    assert app.buy_vs_rent(o)["rent_terminal"] == pytest.approx(
        app.PropertyModel(o).run()["returns"]["benchmark_terminal_wealth"], abs=1)


def test_portfolio_gains_in_one_year_stack():
    a = _pf({"acquisition_year": 2028}).run()["timeline"][-1]["sale_proceeds"]
    b = _pf({"acquisition_year": 2028}, {"acquisition_year": 2028}).run()["timeline"][-1]["sale_proceeds"]
    assert b < 2 * a   # the second gain sits on top of the first


@pytest.mark.parametrize("name", ["<b>x", "</font> A", "Tom & Jerry", "Zo\u00eb \u2019n co"])
def test_pdf_survives_any_name(client, name):
    r = client.post("/api/export_pdf", json={"inv1_name": name, "property_address": name})
    assert r.data[:5] == b"%PDF-"


def test_page_escapes_shared_link_text(client):
    html = client.get("/").get_data(as_text=True)
    assert 'value="${esc(v)}"' in html and "cleanInputs(unpackInputs(" in html
    assert "${iv.name}" not in html and "${inv[0].name}" not in html


def test_depreciation_above_cost_is_not_indexed_into_a_gain():
    c = app.cgt_calculation_apportioned(100_000, 0, 0, 150_000, 0, 10, 0.4, 0.5, 0.05, 90_000, 2)
    assert c["cgt_tax"] <= max(0, c["gross_cg"]) * 0.4 + 1


def test_split_stays_even_when_nothing_is_saved():
    r = app.optimise_split({"year_of_purchase": 2026, "purchase_month": 12})
    assert r["tax_saving_vs_50_50"] >= 1 or r["optimal_inv1_pct"] == 0.5


def test_smsf_loan_warning():
    o = {"ownership_structure": "smsf", "year_of_purchase": 2026, "purchase_month": 12}
    assert any("SMSFs can no longer" in h["msg"] for h in app.PropertyModel(o).run()["health"])
