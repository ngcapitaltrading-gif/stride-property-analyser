"""
Stride Loans — Property Investment Analyser (Institutional-Grade Model)
==================================================================
Single-file Flask backend + calculation engine.

Run:   python app.py
Open:  http://localhost:5000  (opens automatically)

All financial calculations live here in Python. The frontend only renders.
Calculations mirror standard Australian property investment practice and
ATO rules, year by year from 2024-25.

Legislative references are documented inline and in the dashboard disclaimer.
"""

import base64
import json
import math
import os
import threading
import time
import webbrowser
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import numpy as np
from flask import Flask, jsonify, request, render_template, send_file, redirect, url_for, abort

import repayment_engine as rme
import repayment_pdf as rpdf

# ─────────────────────────────────────────────────────────────────────────────
#  CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

# Resident income tax schedules, keyed by financial-year START calendar year.
# (lower, upper, base_tax_at_lower, marginal_rate). Reflects the revised Stage 3
# cuts (from FY2024-25) and the 2025-26 Budget bottom-bracket reductions:
#   FY2024-25 & FY2025-26: 16%   |   FY2026-27: 15%   |   FY2027-28+: 14%
BRACKET_SETS = {
    2024: [  # FY2024-25 and FY2025-26
        (0,       18_200,        0,       0.000),
        (18_201,  45_000,        0,       0.160),
        (45_001,  135_000,       4_288,   0.300),
        (135_001, 190_000,       31_288,  0.370),
        (190_001, float('inf'),  51_638,  0.450),
    ],
    2026: [  # FY2026-27 (bottom bracket 16% -> 15% from 1 Jul 2026)
        (0,       18_200,        0,       0.000),
        (18_201,  45_000,        0,       0.150),
        (45_001,  135_000,       4_020,   0.300),
        (135_001, 190_000,       31_020,  0.370),
        (190_001, float('inf'),  51_370,  0.450),
    ],
    2027: [  # FY2027-28 onward (bottom bracket -> 14% from 1 Jul 2027)
        (0,       18_200,        0,       0.000),
        (18_201,  45_000,        0,       0.140),
        (45_001,  135_000,       3_752,   0.300),
        (135_001, 190_000,       30_752,  0.370),
        (190_001, float('inf'),  51_102,  0.450),
    ],
}
DEFAULT_BRACKET_YEAR = 2025          # current FY (2025-26) when no year is supplied
ATO_BRACKETS_2024_25 = BRACKET_SETS[2024]   # backward-compatible alias
MEDICARE_LEVY = 0.02

# Division 293 (extra 15% on concessional super contributions above the threshold)
DIV293_THRESHOLD = 250_000
DIV293_RATE = 0.15
# Medicare levy low-income shade-in (singles) by financial year: (nil up to, full levy above).
# 2025-26 figures apply to later years too until Parliament lifts them.
MEDICARE_LOW_INCOME = {2024: (27_222, 34_027), 2025: (28_011, 35_013)}

# 2026-27 Federal Budget property reforms (announced 7:30pm AEST 12 May 2026).
# Negative gearing: established properties acquired AFTER the cutoff have losses
# quarantined to rental income/gains from FY2027-28; pre-cutoff & new builds are exempt.
# CGT: from 1 Jul 2027 the 50% discount is replaced by cost-base indexation + a 30%
# minimum tax on the gain (apportioned across 1 Jul 2027).
NG_CUTOFF_YEAR = 2026
NG_CUTOFF_MONTH = 5            # 12 May 2026
CGT_REGIME_CHANGE_YEAR = 2027  # 1 Jul 2027; the loss quarantine starts the same day
CGT_MIN_TAX_RATE = 0.30

# HELP/HECS compulsory repayments, by financial year: nil up to the first figure, 15c per dollar
# to the second, 17c per dollar above it, never more than 10% of total repayment income.
HELP_THRESHOLDS = {2025: (67_000, 125_000), 2026: (69_528, 129_717)}

# Medicare Levy Surcharge tiers (singles), by financial year — income, rate
MLS_TIERS = {
    2025: [(101_000, 0.0), (118_000, 0.01), (158_000, 0.0125), (float('inf'), 0.015)],
    2026: [(105_000, 0.0), (123_000, 0.01), (164_000, 0.0125), (float('inf'), 0.015)],
}

# Land tax scales, 2026-27 (NSW and VIC: 2026 land tax year), checked December 2026 against the
# revenue offices and the WA Treasury "Overview of State Taxes and Royalties 2026-27".
# Band: (lower, upper, base_at_lower, marginal_rate); tax = base + (value - lower) * rate.
# "general" = individuals; "trust" / "company" = that owner's own scale where the state has one.
# "fixed" is a flat annual charge. "foreign" = (rate, exempt amount) for foreign/absentee owners.
_INF = float('inf')
_QLD_ENTITY = [(0, 350_000, 0, 0), (350_000, 2_250_000, 1_450, 0.017),
               (2_250_000, 5_000_000, 33_750, 0.015), (5_000_000, 10_000_000, 75_000, 0.0225),
               (10_000_000, _INF, 187_500, 0.0275)]
LAND_TAX = {
    "VIC": {"foreign": (0.04, 0), "threshold": 50_000,
            "general": [(0, 50_000, 0, 0), (50_000, 100_000, 500, 0),
                        (100_000, 300_000, 975, 0), (300_000, 600_000, 1_350, 0.003),
                        (600_000, 1_000_000, 2_250, 0.006), (1_000_000, 1_800_000, 4_650, 0.009),
                        (1_800_000, 3_000_000, 11_850, 0.0165), (3_000_000, _INF, 31_650, 0.0265)],
            "trust": [(0, 25_000, 0, 0), (25_000, 50_000, 82, 0.00375),
                      (50_000, 100_000, 676, 0.00375), (100_000, 250_000, 1_338, 0.00375),
                      (250_000, 600_000, 1_901, 0.00675), (600_000, 1_000_000, 4_263, 0.00975),
                      (1_000_000, 1_800_000, 8_163, 0.01275), (1_800_000, 3_000_000, 18_363, 0.011072),
                      (3_000_000, _INF, 31_650, 0.0265)]},
    "NSW": {"foreign": (0.05, 0), "threshold": 1_075_000,
            "general": [(0, 1_075_000, 0, 0), (1_075_000, 6_571_000, 100, 0.016),
                        (6_571_000, _INF, 88_036, 0.02)],
            # special (family/discretionary) trusts get no tax-free threshold
            "trust": [(0, 6_571_000, 0, 0.016), (6_571_000, _INF, 105_136, 0.02)]},
    "QLD": {"foreign": (0.03, 350_000), "threshold": 600_000,
            "general": [(0, 600_000, 0, 0), (600_000, 1_000_000, 500, 0.01),
                        (1_000_000, 3_000_000, 4_500, 0.0165), (3_000_000, 5_000_000, 37_500, 0.0125),
                        (5_000_000, 10_000_000, 62_500, 0.0175), (10_000_000, _INF, 150_000, 0.0225)],
            "trust": _QLD_ENTITY, "company": _QLD_ENTITY,
            # absentee individuals pay their own base scale, then the surcharge on top
            "absentee": [(0, 350_000, 0, 0), (350_000, 2_250_000, 1_450, 0.017),
                         (2_250_000, 5_000_000, 33_750, 0.015), (5_000_000, 10_000_000, 75_000, 0.02),
                         (10_000_000, _INF, 175_000, 0.025)]},
    "SA":  {"foreign": (0.0, 0), "threshold": 936_000,
            "general": [(0, 936_000, 0, 0), (936_000, 1_504_000, 0, 0.005),
                        (1_504_000, 2_188_000, 2_840, 0.01), (2_188_000, 3_504_000, 9_680, 0.02),
                        (3_504_000, _INF, 36_000, 0.024)],
            "trust": [(0, 25_000, 0, 0), (25_000, 936_000, 125, 0.005),
                      (936_000, 1_504_000, 4_680, 0.01), (1_504_000, 2_188_000, 10_360, 0.015),
                      (2_188_000, _INF, 20_620, 0.024)]},
    # WA excludes the Metropolitan Region Improvement Tax (Perth metro only: +0.14% over $300k)
    "WA":  {"foreign": (0.0, 0), "threshold": 300_000,
            "general": [(0, 300_000, 0, 0), (300_000, 420_000, 300, 0),
                        (420_000, 1_000_000, 300, 0.0025), (1_000_000, 1_800_000, 1_750, 0.009),
                        (1_800_000, 5_000_000, 8_950, 0.018), (5_000_000, 11_000_000, 66_550, 0.02),
                        (11_000_000, _INF, 186_550, 0.0267)]},
    "TAS": {"foreign": (0.02, 0), "threshold": 125_000,
            "general": [(0, 125_000, 0, 0), (125_000, 500_000, 50, 0.0045),
                        (500_000, _INF, 1_737.5, 0.015)]},
    "ACT": {"foreign": (0.0075, 0), "threshold": 0, "fixed": 1_778,
            "general": [(0, 150_000, 0, 0.0054), (150_000, 275_000, 810, 0.0064),
                        (275_000, 1_000_000, 1_610, 0.0124), (1_000_000, 2_000_000, 10_600, 0.0125),
                        (2_000_000, _INF, 23_100, 0.0126)]},
    "NT":  {"foreign": (0.0, 0), "threshold": None, "general": [(0, _INF, 0, 0)]},
}

# Transfer (stamp) duty on residential property for an investor, contracts at December 2026.
# Band: (lower, upper, base_at_lower, marginal_rate); a None base means the rate applies to the
# WHOLE price. NT's lowest band is a formula, see stamp_duty().
STAMP_DUTY = {
    "VIC": [(0, 25_000, 0, 0.014), (25_000, 130_000, 350, 0.024), (130_000, 960_000, 2_870, 0.06),
            (960_000, 2_000_000, None, 0.055), (2_000_000, _INF, 110_000, 0.065)],
    "NSW": [(0, 18_000, 0, 0.0125), (18_000, 38_000, 225, 0.015), (38_000, 103_000, 525, 0.0175),
            (103_000, 387_000, 1_662, 0.035), (387_000, 1_290_000, 11_602, 0.045),
            (1_290_000, 3_870_000, 52_237, 0.055), (3_870_000, _INF, 194_137, 0.07)],
    "QLD": [(0, 5_000, 0, 0), (5_000, 75_000, 0, 0.015), (75_000, 540_000, 1_050, 0.035),
            (540_000, 1_000_000, 17_325, 0.045), (1_000_000, _INF, 38_025, 0.0575)],
    "SA":  [(0, 12_000, 0, 0.01), (12_000, 30_000, 120, 0.02), (30_000, 50_000, 480, 0.03),
            (50_000, 100_000, 1_080, 0.035), (100_000, 200_000, 2_830, 0.04),
            (200_000, 250_000, 6_830, 0.0425), (250_000, 300_000, 8_955, 0.0475),
            (300_000, 500_000, 11_330, 0.05), (500_000, _INF, 21_330, 0.055)],
    "WA":  [(0, 120_000, 0, 0.019), (120_000, 150_000, 2_280, 0.0285),
            (150_000, 360_000, 3_135, 0.038), (360_000, 725_000, 11_115, 0.0475),
            (725_000, _INF, 28_453, 0.0515)],
    "TAS": [(0, 3_000, 50, 0), (3_000, 25_000, 50, 0.0175), (25_000, 75_000, 435, 0.0225),
            (75_000, 200_000, 1_560, 0.035), (200_000, 375_000, 5_935, 0.04),
            (375_000, 725_000, 12_935, 0.0425), (725_000, _INF, 27_810, 0.045)],
    # ACT: the non-owner-occupier scale
    "ACT": [(0, 200_000, 0, 0.012), (200_000, 300_000, 2_400, 0.022), (300_000, 500_000, 4_600, 0.034),
            (500_000, 750_000, 11_400, 0.0432), (750_000, 1_000_000, 22_200, 0.059),
            (1_000_000, 1_455_000, 36_950, 0.064), (1_455_000, _INF, None, 0.0454)],
}
# Foreign purchaser surcharge on residential property (ACT and NT have none on duty).
FOREIGN_DUTY = {"VIC": 0.08, "NSW": 0.09, "QLD": 0.08, "SA": 0.07, "WA": 0.07, "TAS": 0.08}

# Scenario assumption presets
SCENARIOS = {
    "bear":  {"cap_growth": 0.03, "rent_growth": 0.02,  "interest_rate": 0.075,
              "vacancy": 0.10, "inflation": 0.035, "repairs_factor": 1.5},
    "base":  {"cap_growth": 0.06, "rent_growth": 0.035, "interest_rate": 0.0625,
              "vacancy": 0.04, "inflation": 0.030, "repairs_factor": 1.0},
    "bull":  {"cap_growth": 0.09, "rent_growth": 0.055, "interest_rate": 0.050,
              "vacancy": 0.02, "inflation": 0.025, "repairs_factor": 0.7},
    "rate_spike": {"cap_growth": 0.04, "rent_growth": 0.04, "interest_rate": 0.10,
                   "vacancy": 0.07, "inflation": 0.04, "repairs_factor": 1.2},
    "custom": {},
}

# Named stress tests — discrete shocks with pass/fail criteria (survival, not expected
# return). Override kinds: ("rel", d) add d; ("mul", f) multiply; ("abs", v) set; the
# special key "value_shock" applies a one-off % haircut to property value.
STRESS_TESTS = {
    "rates_plus_3":   {"label": "Rates +3%",
                       "overrides": {"interest_rate": ("rel", 0.03)}},
    "value_minus_20": {"label": "Property value −20%",
                       "overrides": {"value_shock": ("abs", -0.20)}},
    "vacancy_12wk":   {"label": "12-week vacancy",
                       "overrides": {"occupancy_rate": ("abs", 40 / 52)}},
    "rent_minus_10":  {"label": "Rent −10%",
                       "overrides": {"weekly_rent": ("mul", 0.90)}},
    "gfc_combined":   {"label": "GFC combined shock",
                       "overrides": {"interest_rate": ("rel", 0.03), "weekly_rent": ("mul", 0.90),
                                     "occupancy_rate": ("abs", 0.85), "value_shock": ("abs", -0.20)}},
}

DEFAULTS = {
    # Property
    "property_address": "123 Example St, Melbourne VIC 3000",
    "state": "VIC",
    "property_type": "House",
    "new_or_established": "Established",
    "purchase_price": 750000,
    "year_of_purchase": 2025,
    "purchase_month": 6,           # 1-12; vs 12 May 2026 NG cutoff
    "hold_period_years": 10,
    # Acquisition
    "stamp_duty_override": 0,
    "conveyancing": 1800,
    "building_pest": 600,
    "loan_establishment": 800,
    "other_acquisition": 0,
    "first_home_buyer": False,
    "foreign_purchaser": False,
    # Finance
    "deposit_pct": 0.20,
    "capitalise_lmi": False,     # add LMI to the loan instead of paying it in cash
    "loan_type": "Interest Only",
    "interest_rate": 0.0625,
    "loan_term_years": 30,
    "io_period_years": 5,
    "offset_balance": 0,
    "fixed_rate_years": 0,
    "fixed_rate": 0.065,
    "rate_spike_year": 0,        # 0 = no spike
    "rate_spike_rate": 0,        # annual rate applied from spike year onward
    "interest_override": 0,
    # Rental
    "weekly_rent": 600,
    "occupancy_rate": 0.96,
    "reletting_weeks": 0,        # weeks of lost rent at each tenancy turnover
    "letting_fee_weeks": 0,      # agent letting fee (weeks of rent) at each turnover
    "avg_tenancy_years": 3,      # how often turnover occurs
    "other_annual_income": 0,
    "rent_growth_rate": 0.035,
    # Expenses
    "council_rates": 1800,
    "water_rates": 1000,
    "landlord_insurance": 1600,
    "management_fee_pct": 0.08,
    "repairs_maintenance": 2000,    # legacy single line (used when repairs/capital unset)
    "repairs": 0,                   # immediately deductible repairs (s25-10)
    "capital_improvements": 0,      # depreciated + added to CGT cost base
    "capital_div40_pct": 0.0,       # share of capital improvements treated as Div40 plant
    "body_corporate": 0,
    "land_tax": 0,                  # manual fallback; computed when land_value > 0
    "pest_control": 250,
    "advertising": 350,
    "gardening": 500,
    "stationery_other": 150,
    "other_expenses": 0,
    # Borrowing costs (deductible over 5 years, s25-25)
    "deduct_borrowing_costs": True,
    "other_borrowing_costs": 0,
    # Depreciation
    "construction_cost": 200000,
    "div43_rate": 0.025,
    "plant_equipment_value": 18000,
    "div40_life_years": 8,
    "div40_method": "Prime Cost",
    "qs_report_available": True,
    "second_hand_property": True,   # established purchase: Div 40 restricted (s.40-27)
    # Investor 1
    "inv1_name": "Investor 1",
    "inv1_other_income": 120000,
    "inv1_medicare_rate": 0.02,
    "inv1_hecs_debt": False,
    "inv1_private_health": True,
    "inv1_cgt_discount": 0.50,
    "inv1_super_contribution": 0,   # concessional super (Division 293)
    # Investor 2
    "inv2_name": "Investor 2",
    "inv2_other_income": 85000,
    "inv2_medicare_rate": 0.02,
    "inv2_hecs_debt": False,
    "inv2_private_health": True,
    "inv2_cgt_discount": 0.50,
    "inv2_super_contribution": 0,
    # Co-ownership
    "ownership_type": "Tenants in Common",
    "inv1_ownership_pct": 0.50,
    # Ownership structure & land tax
    "ownership_structure": "individual",   # individual | smsf | trust | company
    "company_tax_rate": 0.30,              # 0.30 full / 0.25 base-rate entity
    "absentee_owner": False,               # foreign/absentee land-tax surcharge
    # Rentvesting comparison
    "weekly_rent_if_renting": 0,           # 0 = use a proxy of this property's rent
    # Growth & sale
    "capital_growth_rate": 0.06,
    "inflation_rate": 0.03,
    "income_growth_rate": 0.03,   # investor salary/wage growth (drives bracket drift)
    "selling_agent_fee_pct": 0.025,
    "other_selling_costs": 3000,
    "target_sale_year": 10,
    # Valuation & returns rigour
    "terminal_valuation_method": "growth",   # growth | exit_yield | blend
    "exit_yield": 0.045,                       # cap rate on terminal NOI
    "exit_yield_premium": 0.0,                 # +/- vs assumed cap rate (compression/expansion)
    "benchmark_return": 0.075,                 # liquid alternative (ETF/super)
    "benchmark_dist_yield": 0.02,              # distribution part of the return, taxed annually
    "benchmark_contrib_mode": "match_cashflows",  # index investor also funds the holding costs
    "market_value_at_purchase": 0,             # 0 = use purchase price (no instant equity)
    "land_value": 0,                           # 0 = unknown; drives land-to-asset ratio
    # Portfolio
    "discount_rate_npv": 0.07,
    "marginal_rate_override": 0,
}


def current_defaults():
    """
    DEFAULTS as served to the browser, with the purchase dated today (AEST). DEFAULTS
    itself stays fixed as the engine's reproducible baseline; a new visitor is modelling
    a purchase they would make now, so must land on the tax rules that apply now.
    """
    today = datetime.now(timezone(timedelta(hours=10)))
    return {**DEFAULTS, "year_of_purchase": today.year, "purchase_month": today.month}


# Validation rules for the frontend
VALIDATION = {
    "purchase_price":    {"min": 50000, "max": 20000000, "step": 1000, "type": "currency"},
    "hold_period_years": {"min": 1, "max": 30, "step": 1, "type": "int"},
    "deposit_pct":       {"min": 0.05, "max": 0.40, "step": 0.01, "type": "pct"},
    "interest_rate":     {"min": 0.01, "max": 0.15, "step": 0.0005, "type": "pct"},
    "loan_term_years":   {"min": 5, "max": 30, "step": 1, "type": "int"},
    "io_period_years":   {"min": 0, "max": 15, "step": 1, "type": "int"},
    "weekly_rent":       {"min": 100, "max": 5000, "step": 5, "type": "currency"},
    "occupancy_rate":    {"min": 0.50, "max": 1.0, "step": 0.01, "type": "pct"},
    "reletting_weeks":   {"min": 0, "max": 26, "step": 1, "type": "int"},
    "letting_fee_weeks": {"min": 0, "max": 4, "step": 1, "type": "int"},
    "avg_tenancy_years": {"min": 1, "max": 10, "step": 1, "type": "int"},
    "rent_growth_rate":  {"min": 0.0, "max": 0.10, "step": 0.005, "type": "pct"},
    "capital_growth_rate": {"min": 0.0, "max": 0.15, "step": 0.005, "type": "pct"},
    "inflation_rate":    {"min": 0.0, "max": 0.10, "step": 0.005, "type": "pct"},
    "income_growth_rate": {"min": 0.0, "max": 0.08, "step": 0.005, "type": "pct"},
    "inv1_ownership_pct": {"min": 0.05, "max": 0.95, "step": 0.05, "type": "pct"},
    "target_sale_year":  {"min": 1, "max": 30, "step": 1, "type": "int"},
    "exit_yield":        {"min": 0.02, "max": 0.10, "step": 0.0025, "type": "pct"},
    "exit_yield_premium": {"min": -0.03, "max": 0.03, "step": 0.0025, "type": "pct"},
    "benchmark_return":  {"min": 0.03, "max": 0.15, "step": 0.005, "type": "pct"},
    "benchmark_dist_yield": {"min": 0.0, "max": 0.08, "step": 0.005, "type": "pct"},
    "market_value_at_purchase": {"min": 0, "max": 20000000, "step": 1000, "type": "currency"},
    "land_value":        {"min": 0, "max": 20000000, "step": 1000, "type": "currency"},
    "repairs":           {"min": 0, "max": 100000, "step": 100, "type": "currency"},
    "capital_improvements": {"min": 0, "max": 2000000, "step": 1000, "type": "currency"},
    "capital_div40_pct": {"min": 0.0, "max": 1.0, "step": 0.05, "type": "pct"},
    "other_borrowing_costs": {"min": 0, "max": 50000, "step": 100, "type": "currency"},
    "loan_establishment": {"min": 0, "max": 20000, "step": 50, "type": "currency"},
    "fixed_rate_years":  {"min": 0, "max": 10, "step": 1, "type": "int"},
    "fixed_rate":        {"min": 0.01, "max": 0.15, "step": 0.0005, "type": "pct"},
    "rate_spike_year":   {"min": 0, "max": 30, "step": 1, "type": "int"},
    "rate_spike_rate":   {"min": 0.0, "max": 0.20, "step": 0.0025, "type": "pct"},
    "company_tax_rate":  {"min": 0.25, "max": 0.30, "step": 0.05, "type": "pct"},
    "weekly_rent_if_renting": {"min": 0, "max": 5000, "step": 5, "type": "currency"},
    "year_of_purchase":  {"min": 2000, "max": 2060, "step": 1, "type": "year"},
    "purchase_month":    {"min": 1, "max": 12, "step": 1, "type": "int"},
    "inv1_super_contribution": {"min": 0, "max": 100000, "step": 1000, "type": "currency"},
    "inv2_super_contribution": {"min": 0, "max": 100000, "step": 1000, "type": "currency"},
}

# Portfolio-level shared settings (one investor / couple building several properties).
PORTFOLIO_DEFAULTS = {
    "benchmark_return": 0.075,
    "benchmark_dist_yield": 0.02,
    "benchmark_contrib_mode": "lump_deposit",
    "discount_rate_npv": 0.07,
    "horizon_years": 30,
    # Equity recycling
    "recycling_enabled": True,
    "equity_release_lvr": 0.80,
    "min_release_buffer": 20000,
    # Serviceability / DSCR gating (APRA-style)
    "min_dscr": 1.0,
    "assessment_rate_buffer": 0.03,
    "rental_shading": 0.80,
    "living_expenses": 30000,
    "enforce_serviceability": False,
    # Shared investor profile used for POOLED portfolio tax
    "ownership_structure": "individual",   # individual pools across brackets; entities sum per-asset
    "income_growth_rate": 0.03,
    "inv1_other_income": 120000,
    "inv2_other_income": 85000,
    "inv1_medicare_rate": 0.02,
    "inv2_medicare_rate": 0.02,
    "inv1_private_health": True,
    "inv2_private_health": True,
    "inv1_hecs_debt": False,
    "inv2_hecs_debt": False,
    # Velocity simulation template ("next standard property")
    "velocity_template_price": 750000,
    "velocity_template_rent": 600,
    "velocity_template_deposit_pct": 0.20,
    "velocity_template_growth": 0.06,
    "velocity_starting_cash": 200000,
}


# ─────────────────────────────────────────────────────────────────────────────
#  TAX ENGINE
# ─────────────────────────────────────────────────────────────────────────────

def _for_year(table, cal_year):
    """Newest entry in a {financial-year start: setting} table that applies to `cal_year`."""
    yr = int(cal_year) if cal_year else DEFAULT_BRACKET_YEAR
    keys = [k for k in table if k <= yr]
    return table[max(keys) if keys else min(table)]


def brackets_for_year(cal_year):
    """
    Return the resident bracket set for a financial year, identified by its START
    calendar year (FY2026-27 -> 2026). Years beyond the last legislated change keep
    the latest rates.
    """
    return _for_year(BRACKET_SETS, cal_year)


def _gross_income_tax(taxable_income, brackets=None):
    """Base income tax from the ATO bracket schedule (no offsets/levies)."""
    brackets = brackets or BRACKET_SETS[DEFAULT_BRACKET_YEAR]
    ti = max(0.0, taxable_income)
    for lower, upper, base, rate in brackets:
        if ti <= upper:
            return base + (ti - (lower - 1 if lower > 0 else 0)) * rate
    return 0.0


def _medicare_levy(taxable_income, rate=MEDICARE_LEVY, year=None):
    """Medicare levy with the low-income shade-in (nil below floor, 10% in the band)."""
    ti = max(0.0, taxable_income)
    floor, upper = _for_year(MEDICARE_LOW_INCOME, year)
    if ti <= floor:
        return 0.0
    if ti <= upper:
        return min(ti * rate, (ti - floor) * 0.10)
    return ti * rate


def lito(taxable_income):
    """Low Income Tax Offset (unchanged from 2024-25 to 2027-28)."""
    ti = taxable_income
    if ti <= 37_500:
        return 700.0
    if ti <= 45_000:
        return max(0.0, 700 - (ti - 37_500) * 0.05)
    if ti <= 66_667:
        return max(0.0, 325 - (ti - 45_000) * 0.015)
    return 0.0


def medicare_levy_surcharge(income, private_health, year=None):
    if private_health:
        return 0.0
    for threshold, rate in _for_year(MLS_TIERS, year):
        if income <= threshold:
            return rate
    return 0.015


def help_repayment(income, has_hecs, year=None):
    """Compulsory HELP repayment under the marginal system (returns dollars)."""
    start, tier2 = _for_year(HELP_THRESHOLDS, year)
    if not has_hecs or income <= start:
        return 0.0
    marginal = (min(income, tier2) - start) * 0.15 + max(0.0, income - tier2) * 0.17
    return min(marginal, income * 0.10)


def income_tax(taxable_income, private_health=True, has_hecs=False, medicare=MEDICARE_LEVY,
               year=None, super_contribution=0, investment_loss=0.0):
    """
    Full resident tax position for a given financial year (year = FY start calendar
    year; defaults to the current FY). Returns tax, medicare, surcharge, help, div293,
    total, effective_rate, marginal_rate.
    `investment_loss`: a rental loss already deducted from taxable_income. The HELP and
    surcharge income tests add it back, so negative gearing does not reduce either.
    """
    ti = max(0.0, taxable_income)
    test_income = ti + max(0.0, investment_loss)
    brackets = brackets_for_year(year)
    gross = _gross_income_tax(ti, brackets)
    offset = lito(ti)
    net_income_tax = max(0.0, gross - offset)

    med = _medicare_levy(ti, medicare, year)
    mls = ti * medicare_levy_surcharge(test_income, private_health, year)
    help_amt = help_repayment(test_income, has_hecs, year)
    # Division 293: extra 15% on concessional super contributions above $250k income.
    sc = max(0.0, float(super_contribution or 0))
    div293 = DIV293_RATE * max(0.0, min(sc, (ti + sc) - DIV293_THRESHOLD)) if sc else 0.0

    total = net_income_tax + med + mls + help_amt + div293
    eff = total / ti if ti > 0 else 0.0
    return {
        "tax": round(net_income_tax, 2),
        "medicare": round(med, 2),
        "surcharge": round(mls, 2),
        "help": round(help_amt, 2),
        "div293": round(div293, 2),
        "total": round(total, 2),
        "effective_rate": round(eff, 4),
        "marginal_rate": round(marginal_rate(ti, medicare, year=year), 4),
    }


def marginal_rate(income, medicare_rate=MEDICARE_LEVY, year=None, brackets=None):
    """Marginal rate (bracket + medicare) at a given income level for a financial year."""
    brackets = brackets or brackets_for_year(year)
    ti = max(0.0, income)
    rate = 0.0
    for lower, upper, base, r in brackets:
        if ti >= lower:
            rate = r
    med = medicare_rate if ti > _for_year(MEDICARE_LOW_INCOME, year)[1] else 0.0
    return rate + med


def negative_gearing_saving(rental_taxable_net, mtr):
    """Tax saved (or payable) on the rental result at the marginal rate."""
    if rental_taxable_net < 0:
        return {"saving": round(abs(rental_taxable_net) * mtr, 2), "status": "Negatively Geared"}
    return {"saving": round(-rental_taxable_net * mtr, 2), "status": "Positively Geared"}


def structure_params(structure, company_tax_rate=0.30):
    """
    Tax characteristics by ownership structure:
      - cgt_discount: 50% individual/trust, 33.3% SMSF, 0% company.
      - flat_tax_rate: None = beneficiary/owner marginal; SMSF 15%; company 30%/25%.
      - ng_flows: whether rental losses offset the owner's OTHER income now
        (True only for individuals; trusts/SMSF/companies quarantine & carry forward).
    """
    table = {
        "individual": {"cgt_discount": 0.50, "flat_tax_rate": None, "ng_flows": True},
        "smsf":       {"cgt_discount": 0.3333, "flat_tax_rate": 0.15, "ng_flows": False},
        "trust":      {"cgt_discount": 0.50, "flat_tax_rate": None, "ng_flows": False},
        "company":    {"cgt_discount": 0.0, "flat_tax_rate": float(company_tax_rate),
                       "ng_flows": False},
    }
    return table.get(structure, table["individual"])


def effective_tax_rate(income, medicare_rate, structure, company_tax_rate=0.30, year=None):
    """Applicable tax rate on property income/gains for the structure (individual/trust = marginal)."""
    sp = structure_params(structure, company_tax_rate)
    return sp["flat_tax_rate"] if sp["flat_tax_rate"] is not None \
        else marginal_rate(income, medicare_rate, year=year)


def cgt_treatment(pre_years, hold_years, is_new_build=False, discount=0.50,
                  min_tax_applies=True, elected=None, force_old=False):
    """
    Plain-English CGT treatment for a sale after `hold_years`: the single source for every
    label on screen and in the exports. Mirrors cgt_calculation_apportioned's branches.
    `pre_years` = years owned before 1 Jul 2027 (see years_before_reform).
    `elected` is the new-build election ("old"/"new") when known; None = not yet worked out.
    """
    pct = f"{discount * 100:.3g}%"
    min_tax = " + 30% min tax" if min_tax_applies else ""
    min_tax_long = " and a 30% minimum tax" if min_tax_applies else ""

    if force_old or hold_years <= pre_years:
        if discount <= 0:
            return {"short": "None", "label": "No CGT discount", "long": "no CGT discount"}
        return {"short": f"✓ {pct}", "label": f"{pct} discount",
                "long": f"eligible for {pct} CGT discount"}
    if is_new_build and discount > 0 and elected != "new":
        if elected == "old":
            return {"short": f"✓ {pct} (new build)", "label": f"{pct} discount (new-build election)",
                    "long": f"new build, so the {pct} CGT discount still applies"}
        return {"short": f"{pct} or indexed (new build)",
                "label": f"New build: better of {pct} discount or indexation",
                "long": f"new build: the better of the {pct} CGT discount or indexation"}
    if pre_years > 0 and discount > 0:
        return {"short": f"{pct} to Jun 2027, then indexed",
                "label": f"{pct} discount to 30 Jun 2027, then indexation{min_tax}",
                "long": f"{pct} CGT discount only on growth to 30 Jun 2027, then an "
                        f"inflation-indexed cost base{min_tax_long}"}
    return {"short": "Indexed, no discount", "label": f"Indexation{min_tax}",
            "long": f"no CGT discount; inflation-indexed cost base{min_tax_long} instead"}


def ng_acquired_before_cutoff(year_of_purchase, purchase_month=6):
    """
    True if the property was acquired before the 12 May 2026 7:30pm negative-gearing
    cutoff (i.e. grandfathered under the old full-deductibility rules).
    """
    yop = int(year_of_purchase)
    if yop < NG_CUTOFF_YEAR:
        return True
    if yop > NG_CUTOFF_YEAR:
        return False
    return int(purchase_month) < NG_CUTOFF_MONTH


def years_before_reform(year_of_purchase, purchase_month=6):
    """
    Years owned before the rules change on 1 Jul 2027. Holding years run from the purchase
    month, so a post-cutoff purchase is counted to the month (Dec 2026 = 7/12, Jan 2027 =
    6/12): that first year straddles the change and a whole-year count misprices it.
    Pre-cutoff purchases keep the original whole-year count.
    """
    yop = int(year_of_purchase)
    if ng_acquired_before_cutoff(yop, purchase_month):
        return CGT_REGIME_CHANGE_YEAR - yop
    return max(0, 12 * (CGT_REGIME_CHANGE_YEAR - yop) + 7 - int(purchase_month)) / 12


# ─────────────────────────────────────────────────────────────────────────────
#  STAMP DUTY
# ─────────────────────────────────────────────────────────────────────────────

def _ladder(value, bands):
    """Tax on `value` from (lower, upper, base, rate) bands; base None = rate on the whole value."""
    for lower, upper, base, rate in bands:
        if value <= upper:
            return value * rate if base is None else base + (value - lower) * rate
    return 0.0


def _first_home_duty(p, state, duty, new_build):
    """
    Duty after the state's first-home concession, December 2026. Every state that has one
    requires the buyer to live in the home first (6-12 months), so it is not available on a
    property rented out from settlement. TAS (from 1 Jul 2026) and NT have none.
    """
    if state == "VIC":
        return 0.0 if p <= 600_000 else duty * (p - 600_000) / 150_000 if p < 750_000 else duty
    if state == "NSW":
        full = _ladder(1_000_000, STAMP_DUTY["NSW"])
        return 0.0 if p <= 800_000 else full * (p - 800_000) / 200_000 if p < 1_000_000 else duty
    if state == "QLD":
        if new_build:
            return 0.0
        if p <= 700_000:
            return 0.0
        if p < 800_000:   # home-concession scale less an amount that steps down every $10,000
            home = _ladder(p, [(0, 350_000, 0, 0.01), (350_000, 540_000, 3_500, 0.035),
                               (540_000, 1_000_000, 10_150, 0.045)])
            return max(0.0, home - (17_350 - 1_735 * int((p - 700_000) // 10_000)))
        return duty
    if state == "SA":
        return 0.0 if new_build else duty
    if state == "WA":
        return 0.0 if p <= 600_000 else min(duty, (p - 600_000) * 0.1615) if p < 800_000 else duty
    if state == "ACT":
        return 0.0
    return duty


def stamp_duty(purchase_price, state, first_home_buyer=False, foreign_purchaser=False,
               new_build=False):
    """State transfer duty on a residential investment purchase (scales: STAMP_DUTY)."""
    p = float(purchase_price)
    state = (state or "").upper()
    if state == "NT":
        v = p / 1000
        duty = (0.06571441 * v ** 2 + 15 * v if p <= 525_000 else
                p * (0.0495 if p < 3_000_000 else 0.0575 if p < 5_000_000 else 0.0595))
    elif state in STAMP_DUTY:
        # these offices charge per $100 "or part of $100"
        dutiable = math.ceil(p / 100) * 100 if state in ("QLD", "SA", "WA", "TAS", "ACT") else p
        duty = _ladder(dutiable, STAMP_DUTY[state])
    else:
        duty = p * 0.05
    if first_home_buyer:
        duty = _first_home_duty(p, state, duty, new_build)
    if foreign_purchaser:
        duty += p * FOREIGN_DUTY.get(state, 0.0)
    return {"duty": round(duty, 2), "effective_rate": round(duty / p, 4) if p else 0.0}


def land_tax(land_value, state, structure="individual", absentee=False):
    """
    Annual state land tax on the unimproved land value (scales: LAND_TAX). Trusts and
    companies use their own scale where the state has one; foreign/absentee owners add a
    surcharge. Land tax is assessed on an owner's TOTAL landholdings in a state: the
    portfolio engine aggregates before calling this; a single property stands alone.
    """
    cfg = LAND_TAX.get((state or "").upper())
    if not cfg or land_value <= 0:
        return {"land_tax": 0.0, "effective_rate": 0.0, "threshold": None,
                "taxable_value": round(max(0.0, land_value), 2)}
    scale = cfg.get(structure) or (cfg.get("absentee") if absentee else None) or cfg["general"]
    # VIC and QLD bands start AT the threshold (exactly $300,000 is in the band above)
    at = land_value + 0.001 if state.upper() in ("VIC", "QLD") else land_value
    tax = _ladder(at, scale) + cfg.get("fixed", 0)
    if absentee:
        rate, exempt = cfg["foreign"]
        tax += max(0.0, land_value - exempt) * rate
    return {"land_tax": round(tax, 2),
            "effective_rate": round(tax / land_value, 4),
            "threshold": cfg.get("threshold"), "taxable_value": round(land_value, 2)}


def lmi_estimate(lvr, loan_amount):
    """Approximate Genworth/QBE LMI premium schedule."""
    if lvr <= 0.80:
        return 0.0
    if lvr <= 0.85:
        rate = 0.012
    elif lvr <= 0.90:
        rate = 0.022
    elif lvr <= 0.95:
        rate = 0.045
    else:
        rate = 0.055
    return round(loan_amount * rate, 2)


def acquisition_costs(purchase_price, state, loan_amount, lvr, inp):
    sd_override = inp.get("stamp_duty_override", 0)
    if sd_override and sd_override > 0:
        sd = float(sd_override)
        sd_rate = sd / purchase_price if purchase_price else 0
    else:
        sd_res = stamp_duty(purchase_price, state,
                            inp.get("first_home_buyer", False),
                            inp.get("foreign_purchaser", False),
                            inp.get("new_or_established") == "New")
        sd = sd_res["duty"]
        sd_rate = sd_res["effective_rate"]

    lmi = lmi_estimate(lvr, loan_amount)
    costs = {
        "stamp_duty": round(sd, 2),
        "stamp_duty_rate": sd_rate,
        "conveyancing": float(inp.get("conveyancing", 1800)),
        "building_pest": float(inp.get("building_pest", 600)),
        "lmi": lmi,
        "loan_establishment": float(inp.get("loan_establishment", 800)),
        "title_registration": 200.0,
        "other": float(inp.get("other_acquisition", 0)),
    }
    costs["total"] = round(sum(v for k, v in costs.items()
                               if k not in ("stamp_duty_rate",)), 2)
    return costs


def borrowing_cost_deduction(acq, loan_term_years, other_borrowing_costs=0, years=30):
    """
    Borrowing costs (LMI + loan establishment + other loan-setup costs) are deductible
    over the LESSER of 5 years or the loan term, straight-line (s25-25). This is a TAX
    deduction only — the cash was already spent at settlement (in cash_invested). Returns
    a per-year deduction list.
    """
    total = float(acq.get("lmi", 0)) + float(acq.get("loan_establishment", 0)) \
        + float(other_borrowing_costs or 0)
    period = max(1, min(5, int(loan_term_years)))
    annual = total / period
    return [round(annual, 2) if y < period else 0.0 for y in range(years)]


# ─────────────────────────────────────────────────────────────────────────────
#  LOAN
# ─────────────────────────────────────────────────────────────────────────────

def loan_schedule(principal, annual_rate, term_years, io_years, loan_type, offset_balance=0):
    """30-year loan amortisation schedule (year granularity)."""
    schedule = []
    balance = principal
    io = io_years if loan_type == "Interest Only" else 0

    for year in range(1, 31):
        opening = balance
        effective_balance = max(0.0, opening - offset_balance)

        if year <= term_years:
            if year <= io:
                interest = effective_balance * annual_rate
                principal_paid = 0.0
                payment = interest
                closing = opening  # IO: balance flat
            else:
                r = annual_rate
                # Standard amortisation: payment based on remaining balance & remaining years
                rem_n = term_years - (year - 1)
                if r > 0:
                    payment = opening * r / (1 - (1 + r) ** -rem_n)
                else:
                    payment = opening / rem_n
                interest = effective_balance * annual_rate
                principal_paid = max(0.0, payment - interest)
                closing = max(0.0, opening - principal_paid)
        else:
            interest = 0.0
            principal_paid = 0.0
            payment = 0.0
            closing = 0.0

        schedule.append({
            "year": year,
            "opening_balance": round(opening, 2),
            "annual_payment": round(payment, 2),
            "interest": round(interest, 2),
            "principal_paid": round(principal_paid, 2),
            "closing_balance": round(closing, 2),
        })
        balance = closing

    return schedule


def loan_schedule_monthly(principal, annual_rate, term_years, io_years, loan_type,
                          offset_balance=0, offset_schedule=None, extra_principal=0,
                          rate_schedule=None, balance_injections=None, years=30):
    """
    Monthly-compounding amortisation aggregated to the SAME annual row shape as
    loan_schedule (opening_balance, annual_payment, interest, principal_paid,
    closing_balance) plus offset_benefit and extra_principal. Monthly compounding
    avoids the annual model's slight overstatement of interest, especially across
    the IO -> P&I transition.

    Optional smart-money / portfolio extensions:
      offset_schedule    {year: offset_balance}  dynamic offset (else offset_balance)
      extra_principal     $/month additional principal
      rate_schedule      {year: annual_rate}     fixed->variable revert, rate spikes
      balance_injections {year: amount}          equity-release tranches / reno draws,
                                                  added to balance at the START of year
    """
    offset_schedule = offset_schedule or {}
    rate_schedule = rate_schedule or {}
    balance_injections = balance_injections or {}
    io_months = (io_years if loan_type == "Interest Only" else 0) * 12
    total_months = term_years * 12

    schedule = []
    balance = float(principal)
    m = 0
    for year in range(1, years + 1):
        balance += float(balance_injections.get(year, 0.0))  # tranche/draw at year start
        opening = balance
        yr_interest = yr_principal = yr_payment = yr_offset_benefit = 0.0
        ar = float(rate_schedule.get(year, annual_rate))
        mr = ar / 12.0
        offset = float(offset_schedule.get(year, offset_balance))

        for _ in range(12):
            m += 1
            if m > total_months or balance <= 0:
                break
            eff = max(0.0, balance - offset)
            if m <= io_months:
                interest = eff * mr
                principal_paid = min(balance, extra_principal)
                payment = interest + principal_paid
            else:
                rem = total_months - (m - 1)
                if mr > 0 and rem > 0:
                    sched_pmt = balance * mr / (1 - (1 + mr) ** -rem)
                else:
                    sched_pmt = balance / max(1, rem)
                interest = eff * mr
                principal_paid = min(balance, sched_pmt - interest + extra_principal)
                payment = interest + principal_paid
            balance = max(0.0, balance - principal_paid)
            yr_interest += interest
            yr_principal += principal_paid
            yr_payment += payment
            yr_offset_benefit += (offset * mr) if offset else 0.0

        schedule.append({
            "year": year,
            "opening_balance": round(opening, 2),
            "annual_payment": round(yr_payment, 2),
            "interest": round(yr_interest, 2),
            "principal_paid": round(yr_principal, 2),
            "closing_balance": round(balance, 2),
            "offset_benefit": round(yr_offset_benefit, 2),
            "extra_principal": round(extra_principal * 12, 2),
        })

    return schedule


# ─────────────────────────────────────────────────────────────────────────────
#  RENTAL & EXPENSES
# ─────────────────────────────────────────────────────────────────────────────

def _is_turnover_year(year, avg_tenancy_years):
    """Tenancy turnover falls at the end of each average tenancy (years 4, 7, 10 … for avg 3)."""
    return avg_tenancy_years > 0 and year > 1 and (year - 1) % int(avg_tenancy_years) == 0


def rental_income_schedule(weekly_rent, occupancy_rate, other_income, rent_growth, inflation,
                           years=30, reletting_weeks=0, avg_tenancy_years=3):
    """
    Effective rent = gross × occupancy, less re-letting downtime in tenancy-turnover
    years (reletting_weeks of lost rent every avg_tenancy_years). Defaults are inert —
    the flat occupancy haircut alone reproduces legacy behaviour.
    """
    sched = []
    for year in range(1, years + 1):
        g = weekly_rent * 52 * (1 + rent_growth) ** (year - 1)
        eff = g * occupancy_rate
        if reletting_weeks > 0 and _is_turnover_year(year, avg_tenancy_years):
            eff -= (g / 52) * reletting_weeks
        other = other_income * (1 + inflation) ** (year - 1)
        sched.append({
            "year": year,
            "gross_annual": round(g, 2),
            "effective_annual": round(max(0.0, eff), 2),
            "other": round(other, 2),
            "total": round(max(0.0, eff) + other, 2),
        })
    return sched


def expense_schedule(inp, rental_sched, inflation, years=30):
    sched = []
    # "repairs" (when set) overrides the standard repairs_maintenance line;
    # capital_improvements are independent — routed to depreciation/cost base in
    # AssetProjection and never suppress the deductible repairs line.
    repairs_line = (float(inp.get("repairs", 0)) if float(inp.get("repairs", 0)) > 0
                    else float(inp.get("repairs_maintenance", 0)))
    base_lines = ["council_rates", "water_rates", "landlord_insurance",
                  "body_corporate", "land_tax",
                  "pest_control", "advertising", "gardening",
                  "stationery_other", "other_expenses"]
    mgmt_pct = inp.get("management_fee_pct", 0.08)

    # Land tax: when a land value is supplied, compute the per-state progressive
    # figure on the (growing) land value each year; else use the manual input line.
    land_value = float(inp.get("land_value", 0))
    suppress_land = bool(inp.get("_suppress_land_tax", False))
    cap_growth = float(inp.get("capital_growth_rate", 0))
    structure = inp.get("ownership_structure", "individual")
    absentee = bool(inp.get("absentee_owner", False))
    compute_land = land_value > 0 and not suppress_land

    for year in range(1, years + 1):
        infl = (1 + inflation) ** (year - 1)
        lines = {}
        for k in base_lines:
            lines[k] = round(float(inp.get(k, 0)) * infl, 2)
        lines["repairs_maintenance"] = round(repairs_line * infl, 2)
        if compute_land:
            lv = land_value * (1 + cap_growth) ** (year - 1)
            lines["land_tax"] = land_tax(lv, inp["state"], structure, absentee)["land_tax"]
        elif suppress_land:
            lines["land_tax"] = 0.0
        # management fee grows with rent (applied to effective rental)
        mgmt = rental_sched[year - 1]["effective_annual"] * mgmt_pct
        lines["management_fee"] = round(mgmt, 2)
        # letting fee in tenancy-turnover years (deductible; weeks of that year's rent)
        lf_weeks = float(inp.get("letting_fee_weeks", 0))
        if lf_weeks > 0 and _is_turnover_year(year, int(inp.get("avg_tenancy_years", 3))):
            lines["letting_fee"] = round(rental_sched[year - 1]["gross_annual"] / 52 * lf_weeks, 2)
        total = round(sum(lines.values()), 2)
        lines["year"] = year
        lines["total_cash_expenses"] = total
        sched.append(lines)
    return sched


# ─────────────────────────────────────────────────────────────────────────────
#  DEPRECIATION
# ─────────────────────────────────────────────────────────────────────────────

def depreciation_schedule(construction_cost, div43_rate, plant_value, div40_life,
                          div40_method, second_hand, qs_report, years=30,
                          reno_events=None):
    """
    Div 43 capital works (40-yr) + Div 40 plant. Optional reno_events add new
    depreciable tranches from the renovation year (manufactured-equity capex):
    each event = {year, div43_capex, div40_capex}. Renovation plant is always
    'new' so Div 40 is claimable even on an established/second-hand property.
    """
    reno_events = reno_events or []
    sched = []
    wdv = plant_value if not second_hand else 0.0
    div43_annual = construction_cost * div43_rate
    plant_for_div40 = plant_value if not second_hand else 0.0

    # Reno tranches: each carries its own Div43 stream and Div40 prime-cost plant.
    reno = []
    for ev in reno_events:
        reno.append({
            "year": int(ev.get("year", 1)),
            "div43_annual": float(ev.get("div43_capex", 0.0)) * div43_rate,
            "div40_capex": float(ev.get("div40_capex", 0.0)),
            "div40_life": int(ev.get("div40_life", div40_life)),
        })

    for year in range(1, years + 1):
        # Division 43 — capital works, 40-year life
        div43 = div43_annual if (year <= 40 and qs_report) else 0.0

        # Division 40 — plant & equipment
        if second_hand:
            div40 = 0.0
            wdv = 0.0
        elif div40_method == "Diminishing Value":
            if wdv > 1 and year <= 40:
                div40 = wdv * (2 / div40_life)
                wdv = max(0.0, wdv - div40)
            else:
                div40 = 0.0
        else:  # Prime Cost
            if year <= div40_life:
                div40 = plant_for_div40 / div40_life
                wdv = max(0.0, wdv - div40)
            else:
                div40 = 0.0

        # Renovation tranches (additive; claimable from the reno year)
        for t in reno:
            elapsed = year - t["year"]
            if elapsed >= 0:
                if elapsed < 40:
                    div43 += t["div43_annual"]
                if 0 <= elapsed < t["div40_life"] and t["div40_life"] > 0:
                    div40 += t["div40_capex"] / t["div40_life"]

        sched.append({
            "year": year,
            "div43": round(div43, 2),
            "div40": round(div40, 2),
            "total": round(div43 + div40, 2),
            "div40_wdv": round(wdv, 2),
        })
    return sched


# ─────────────────────────────────────────────────────────────────────────────
#  CGT
# ─────────────────────────────────────────────────────────────────────────────

class GainTax:
    """
    Tax on a sale-year capital gain for one owner.

    With `income` (the owner's other taxable income that year) the gain is stacked on top of
    it at that year's real brackets, so a large gain climbs through them. With `flat` it is
    taxed at one rate (SMSF, company, or a rate the user has fixed).

    The 30% minimum tax (ITAA 1997 Div 119) is a top-up measured across the whole
    post-1 July 2027 gain as the top slice of income, before offsets and Medicare.
    """

    def __init__(self, flat=None, income=0.0, year=None, medicare=MEDICARE_LEVY,
                 private_health=True):
        self.flat, self.income, self.year = flat, max(0.0, income), year
        self.medicare, self.private_health = medicare, private_health

    def _total(self, taxable):
        return income_tax(taxable, self.private_health, False, self.medicare,
                          year=self.year)["total"]

    def split(self, discounted, indexed=0.0, recapture=0.0, min_tax=True):
        """Tax on each layer: plant recapture first, then the discounted gain, then the indexed."""
        if self.flat is not None:
            top_up = indexed * max(0.0, CGT_MIN_TAX_RATE - self.flat) if min_tax else 0.0
            return {"recapture": recapture * self.flat, "discounted": discounted * self.flat,
                    "indexed": indexed * self.flat + top_up, "top_up": top_up}
        a = self.income + recapture
        b = a + discounted
        c = b + indexed
        t0, ta, tb, tc = (self._total(x) for x in (self.income, a, b, c))
        top_up = 0.0
        if min_tax and indexed > 0:
            brackets = brackets_for_year(self.year)
            basic = _gross_income_tax(c, brackets) - _gross_income_tax(b, brackets)
            top_up = max(0.0, indexed * CGT_MIN_TAX_RATE - basic)
        return {"recapture": ta - t0, "discounted": tb - ta, "indexed": tc - tb + top_up,
                "top_up": top_up}


def cgt_calculation(cost_base, sale_proceeds, selling_costs, div43_claimed,
                    div40_recapture, hold_years, mtr, cgt_discount, carried_loss=0.0,
                    loss_after_discount=False):
    """
    CGT with the ordinary discount and no indexation. Div 43 reduces cost base (s.110-45).
    Div 40 balancing charge is ordinary income. The discount needs a 12-month hold.
    `mtr` is a GainTax, or a plain number for one flat rate.
    `carried_loss` = quarantined rental losses, which reduce the gain BEFORE the discount.
    An SMSF's stored losses are ordinary tax losses instead (`loss_after_discount`).
    """
    taxer = mtr if isinstance(mtr, GainTax) else GainTax(flat=mtr)
    net_proceeds = sale_proceeds - selling_costs
    adjusted_cost_base = cost_base - div43_claimed  # s.110-45
    gross_cg = net_proceeds - adjusted_cost_base

    eligible_discount = cgt_discount if hold_years >= 1 else 0.0
    gain, carried_loss = max(0.0, gross_cg), max(0.0, carried_loss)
    if loss_after_discount:
        losses_applied = min(gain * (1 - eligible_discount), carried_loss)
        taxable_capital_gain = gain * (1 - eligible_discount) - losses_applied
    else:
        losses_applied = min(gain, carried_loss)
        taxable_capital_gain = (gain - losses_applied) * (1 - eligible_discount)
    tax = taxer.split(taxable_capital_gain, recapture=max(0.0, div40_recapture))
    cgt_tax, recapture_tax = tax["discounted"], tax["recapture"]

    return {
        "sale_price": round(sale_proceeds, 2),
        "selling_costs": round(selling_costs, 2),
        "net_proceeds": round(net_proceeds, 2),
        "cost_base": round(cost_base, 2),
        "div43_claimed": round(div43_claimed, 2),
        "adjusted_cost_base": round(adjusted_cost_base, 2),
        "gross_cg": round(gross_cg, 2),
        "div40_recapture": round(div40_recapture, 2),
        "recapture_tax": round(recapture_tax, 2),
        "cgt_discount_applied": eligible_discount,
        "discount_eligible": hold_years >= 1,
        "taxable_capital_gain": round(taxable_capital_gain, 2),
        "cgt_tax": round(cgt_tax, 2),
        "after_tax_cg": round(gross_cg - cgt_tax - recapture_tax, 2),
        "regime": "discount_50",
        "carried_loss_applied": round(losses_applied, 2),
        "carried_loss_expired": round(carried_loss - losses_applied, 2),
    }


def cgt_calculation_apportioned(cost_base, sale_proceeds, selling_costs, div43_claimed,
                                div40_recapture, hold_years, mtr, cgt_discount,
                                inflation_rate, pp_share, pre_years, is_new_build=False,
                                carried_loss=0.0, capex_by_year=None):
    """
    CGT for an individual or trust under the 2026 reforms (Act 49 of 2026, as amended).

    From 1 Jul 2027 the 50% discount is replaced by cost-base INDEXATION plus a 30%
    MINIMUM TAX. A property held across that date is treated as sold and rebought then
    (ss 112-155 to 112-185): the first part keeps the discount, the second is indexed.
    The 1 July 2027 value follows the Apportioning Determination 2026: the price grown at
    the compound rate the whole hold achieved, leaving out money spent on improvements.
    New builds keep the 50% discount on the whole gain, or may CHOOSE the new method.

    `mtr` is a GainTax, or a plain number for one flat rate.
    `pp_share`: this owner's share of the purchase price. `pre_years`: years owned before
    1 Jul 2027, may be fractional (years_before_reform).
    `carried_loss`: quarantined rental losses. s 102-5 applies them to the pre-2027
    (discounted) gain first, then to the later gain, before any discount.
    `capex_by_year` {holding year: amount}: improvements already included in cost_base.
    """
    taxer = mtr if isinstance(mtr, GainTax) else GainTax(flat=mtr)
    if hold_years <= pre_years:   # sold before the change
        res = cgt_calculation(cost_base, sale_proceeds, selling_costs, div43_claimed,
                              div40_recapture, hold_years, taxer, cgt_discount,
                              carried_loss=carried_loss)
        res["regime"] = "pre2027"
        res["min_tax_applied"] = False
        return res

    # Whole gain at the 50% discount: the new-build default, and the comparison for one.
    old = cgt_calculation(cost_base, sale_proceeds, selling_costs, div43_claimed,
                          div40_recapture, hold_years, taxer, cgt_discount,
                          carried_loss=carried_loss)
    net_proceeds = sale_proceeds - selling_costs
    discount = cgt_discount if hold_years >= 1 else 0.0
    carried_loss = max(0.0, carried_loss)
    capex = capex_by_year or {}
    pre_years = max(0.0, pre_years)
    post_years = hold_years - pre_years

    capex_pre = sum(v for y, v in capex.items() if y - 1 < pre_years)
    capex_post = sum(v for y, v in capex.items() if y - 1 >= pre_years)
    capex_post_indexed = sum(v * (1 + inflation_rate) ** max(0, hold_years - (y - 1))
                             for y, v in capex.items() if y - 1 >= pre_years)
    # Building depreciation comes off the cost base of the part it was claimed in.
    div43_pre = div43_claimed * pre_years / hold_years
    div43_post = div43_claimed - div43_pre

    if pre_years > 0:
        base = max(1.0, pp_share)
        growth = max(0.0, sale_proceeds - capex_pre - capex_post) / base
        value_2027 = base * growth ** (pre_years / hold_years) + capex_pre
        pre_result = value_2027 - (cost_base - capex_post - div43_pre)
    else:
        value_2027 = cost_base - capex_post
        pre_result = 0.0
    reduced_base = value_2027 + capex_post - div43_post
    kept = value_2027 - div43_post   # below zero only if depreciation exceeds the cost: never index that
    indexed_cb = (max(0.0, kept) * (1 + inflation_rate) ** post_years + min(0.0, kept)
                  + capex_post_indexed)
    # Indexation can shrink a gain to nil but cannot create or increase a loss.
    post_result = max(0.0, net_proceeds - indexed_cb) or min(0.0, net_proceeds - reduced_base)

    # A capital loss on one part comes off the gain on the other; then the stored rental losses.
    pre_gain = max(0.0, max(0.0, pre_result) + min(0.0, post_result))
    post_gain = max(0.0, max(0.0, post_result) + min(0.0, pre_result))
    loss_vs_pre = min(pre_gain, carried_loss)
    loss_vs_post = min(post_gain, carried_loss - loss_vs_pre)
    losses_applied = loss_vs_pre + loss_vs_post

    pre_taxable = (pre_gain - loss_vs_pre) * (1 - discount)
    post_taxable = post_gain - loss_vs_post
    tax = taxer.split(pre_taxable, post_taxable, max(0.0, div40_recapture))
    new_method_tax = tax["discounted"] + tax["indexed"]

    elected = None
    if is_new_build:
        elected = "old" if old["cgt_tax"] <= new_method_tax else "new"
    if elected == "old":
        cgt_tax, taxable = old["cgt_tax"], old["taxable_capital_gain"]
        losses_applied = old["carried_loss_applied"]
    else:
        cgt_tax, taxable = new_method_tax, pre_taxable + post_taxable

    return {
        **old,
        "taxable_capital_gain": round(taxable, 2),
        "cgt_tax": round(cgt_tax, 2),
        "after_tax_cg": round(old["gross_cg"] - cgt_tax - old["recapture_tax"], 2),
        "carried_loss_applied": round(losses_applied, 2),
        "carried_loss_expired": round(carried_loss - losses_applied, 2),
        "regime": "indexation_30min",
        "pre_gain": round(pre_gain, 2),
        "post_gain": round(post_gain, 2),
        "pre_tax": round(tax["discounted"], 2),
        "post_tax": round(tax["indexed"], 2),
        "value_at_2027": round(value_2027, 2),
        "indexed_cost_base": round(indexed_cb, 2),
        "min_tax_applied": tax["top_up"] >= 1 and elected != "old",
        "elected": elected,
        "old_method_tax": old["cgt_tax"],
        "new_method_tax": round(new_method_tax, 2),
    }


# ─────────────────────────────────────────────────────────────────────────────
#  PORTFOLIO METRICS
# ─────────────────────────────────────────────────────────────────────────────

def irr(cashflows, lo=-0.99, hi=1.0, tol=1e-7):
    """Bisection IRR solver."""
    def npv(rate):
        return sum(cf / (1 + rate) ** i for i, cf in enumerate(cashflows))
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        # expand
        for h in (2.0, 5.0, 10.0):
            f_hi = npv(h)
            if f_lo * f_hi <= 0:
                hi = h
                break
        else:
            return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < tol:
            return mid
        if f_lo * f_mid < 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


def _round4(rate):
    return round(rate, 4) if rate is not None else None


def npv(cashflows, rate):
    return sum(cf / (1 + rate) ** i for i, cf in enumerate(cashflows))


# ─────────────────────────────────────────────────────────────────────────────
#  RETURNS & VALUATION  (institutional / smart-money rigour)
# ─────────────────────────────────────────────────────────────────────────────

def xirr(dated_flows, lo=-0.99, hi=1.0, tol=1e-7):
    """
    Date-aware IRR. dated_flows = [(t_years_float, amount), ...].
    Backbone for aggregating assets acquired in different calendar years onto a
    single portfolio timeline (do NOT average per-asset IRRs). Reduces exactly
    to irr() when t = 0,1,2,... Uses the same bracket/bisection approach as irr().
    """
    flows = sorted(dated_flows, key=lambda x: x[0])

    def _npv(rate):
        return sum(amt / (1 + rate) ** t for t, amt in flows)

    f_lo, f_hi = _npv(lo), _npv(hi)
    if f_lo * f_hi > 0:
        for h in (2.0, 5.0, 10.0):
            f_hi = _npv(h)
            if f_lo * f_hi <= 0:
                hi = h
                break
        else:
            return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = _npv(mid)
        if abs(f_mid) < tol:
            return mid
        if f_lo * f_mid < 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


def equity_multiple(cashflows):
    """MOIC = total inflows / absolute total outflows."""
    inflows = sum(cf for cf in cashflows if cf > 0)
    outflows = sum(-cf for cf in cashflows if cf < 0)
    return round(inflows / outflows, 4) if outflows else None


def cash_on_cash(year_atcf, cash_invested):
    """Annual yield on deployed equity."""
    return round(year_atcf / cash_invested, 4) if cash_invested else 0.0


def real_return(nominal, inflation):
    """Fisher real return: (1+nom)/(1+infl) - 1."""
    if nominal is None:
        return None
    return round((1 + nominal) / (1 + inflation) - 1, 4)


def return_attribution(income_total, capital_total):
    """Split total profit into income (cum after-tax cashflow) vs capital (after-tax CG)."""
    total = income_total + capital_total
    if total == 0:
        return {"income_pct": 0.0, "capital_pct": 0.0, "income": round(income_total, 2),
                "capital": round(capital_total, 2), "total": 0.0}
    return {
        "income": round(income_total, 2),
        "capital": round(capital_total, 2),
        "total": round(total, 2),
        "income_pct": round(income_total / total, 4),
        "capital_pct": round(capital_total / total, 4),
    }


def terminal_value(growth_price, terminal_noi, method="growth", exit_yield=0.045,
                   exit_yield_premium=0.0):
    """
    Value the exit. 'growth' = naive price*(1+g)^n (legacy). 'exit_yield' values on a
    cap rate applied to terminal property NOI (rent less cash expenses, excl. interest
    & depreciation). 'blend' = average. Always reports implied_exit_cap_rate so a run
    flags when the assumed growth price implies an unrealistic yield.
    """
    eff_yield = max(1e-6, exit_yield + exit_yield_premium)
    value_yield = terminal_noi / eff_yield if terminal_noi > 0 else 0.0
    value_blended = (growth_price + value_yield) / 2
    used = {"growth": growth_price, "exit_yield": value_yield,
            "blend": value_blended}.get(method, growth_price)
    return {
        "method": method,
        "value_growth": round(growth_price, 2),
        "value_exit_yield": round(value_yield, 2),
        "value_blended": round(value_blended, 2),
        "value_used": round(used, 2),
        "terminal_noi": round(terminal_noi, 2),
        "exit_yield_used": round(eff_yield, 4),
        "implied_exit_cap_rate": round(terminal_noi / growth_price, 4) if growth_price else 0.0,
    }


def yield_on_cost(stabilised_net_rent, total_cash_in):
    """Net rent over all-in cost (purchase + acquisition + reno). Smart-money 'true' yield."""
    return round(stabilised_net_rent / total_cash_in, 4) if total_cash_in else 0.0


def invest_in_index(cash_invested, contributions, annual_return, years, mtr=0.0,
                    dist_yield=0.0, pre_years=None, inflation=0.0):
    """
    Put `cash_invested` plus each year's contribution (paid in at year end) into an index
    fund. Distributions are taxed every year at `mtr` and the net reinvested; growth is only
    taxed on sale. Returns the yearly balances and the gain on sale: (discounted part before
    the discount, part indexed from 1 July 2027). `pre_years` = years before that date;
    None keeps the whole gain under the ordinary discount.
    """
    growth = annual_return - dist_yield
    balance = cost = cash_invested
    pre_gain, indexed = 0.0, None
    if pre_years is not None and pre_years <= 0:
        indexed = cash_invested
    curve = []
    for y in range(years):
        added = balance * dist_yield * (1 - mtr)
        if y < len(contributions):
            added += contributions[y]
        if indexed is not None:
            indexed = indexed * (1 + inflation) + added
        elif pre_years is not None and pre_years < y + 1:   # 1 July 2027 falls in this year
            part = pre_years - y
            value = balance * (1 + growth) ** part
            pre_gain = value - cost
            indexed = value * (1 + inflation) ** (1 - part) + added
        balance = balance * (1 + growth) + added
        cost += added
        curve.append(balance)
    if indexed is None:
        return curve, (max(0.0, balance - cost), 0.0)
    return curve, (max(0.0, pre_gain), max(0.0, balance - indexed + min(0.0, pre_gain)))


def benchmark_projection(cash_invested, annual_out_of_pocket, benchmark_return,
                         sale_year, mode="lump_deposit", mtr=0.0, dist_yield=0.0,
                         cgt_discount=0.50, pre_years=None, inflation=0.0, exit_tax=None):
    """
    Opportunity cost: what if the same money went into a liquid alternative (ETF/super)
    compounding at benchmark_return? lump_deposit invests only the initial equity;
    match_cashflows additionally invests each year's net out-of-pocket holding cost.
    With mtr > 0 it is AFTER TAX, on the same CGT rules as the property.
    `exit_tax(pre_gain, indexed_gain)` prices the sale; default is the discount at `mtr`.
    """
    contributions = ([max(0.0, -c) for c in annual_out_of_pocket[:sale_year]]
                     if mode == "match_cashflows" else [])
    curve, (pre, post) = invest_in_index(
        cash_invested, contributions, benchmark_return, sale_year, mtr,
        dist_yield if mtr > 0 else 0.0, pre_years, inflation)
    if mtr <= 0:
        return round(curve[-1], 2)
    tax = exit_tax(pre, post) if exit_tax else pre * (1 - cgt_discount) * mtr + post * mtr
    return round(curve[-1] - tax, 2)


# ─────────────────────────────────────────────────────────────────────────────
#  ASSET PROJECTION  (one property on its own local clock; shared by
#  PropertyModel single-asset API and PortfolioModel consolidation)
# ─────────────────────────────────────────────────────────────────────────────

class AssetProjection:
    """
    Projects ONE property over 30 local years from acquisition. Builds the
    schedules and the per-year rows (each carrying calendar_year for portfolio
    alignment). Pure per-asset arithmetic — portfolio-level IRR/tax pooling is
    handled by the caller. Default settings reproduce the legacy PropertyModel
    numbers exactly; optional reno_events / monthly amortisation are opt-in.
    """

    def __init__(self, inp, acquisition_year=None):
        self.inp = inp if "__merged__" in inp else {**DEFAULTS, **inp}
        self.inp["__merged__"] = True
        self.acquisition_year = int(acquisition_year if acquisition_year is not None
                                    else self.inp["year_of_purchase"])
        self._build()

    def _build(self):
        inp = self.inp
        self.pp = pp = float(inp["purchase_price"])
        self.deposit = deposit = pp * float(inp["deposit_pct"])
        self.loan_amount = loan_amount = pp - deposit
        self.lvr = loan_amount / pp if pp else 0
        self.rate = rate = (float(inp["interest_override"]) if inp.get("interest_override", 0)
                            else float(inp["interest_rate"]))

        self.acq = acq = acquisition_costs(pp, inp["state"], loan_amount, self.lvr, inp)
        self.total_acq_cost = pp + acq["total"]
        self.cash_invested = deposit + acq["total"]

        # LMI capitalisation: the premium is added to the loan instead of paid in cash
        # (the usual arrangement). Premium is still priced on the pre-capitalisation LVR;
        # the grossed-up loan then carries interest and pushes the true LVR above 80%.
        self.lmi_capitalised = bool(inp.get("capitalise_lmi", False)) and acq["lmi"] > 0
        if self.lmi_capitalised:
            loan_amount += acq["lmi"]
            self.loan_amount = loan_amount
            self.lvr = loan_amount / pp if pp else 0
            self.cash_invested -= acq["lmi"]

        # Interest-rate path: fixed period then revert to variable, plus optional spike.
        rate_schedule = self._build_rate_schedule(rate)
        use_monthly = inp.get("amortisation") != "annual" or rate_schedule is not None
        if use_monthly:
            self.loan = loan_schedule_monthly(loan_amount, rate, int(inp["loan_term_years"]),
                                              int(inp["io_period_years"]), inp["loan_type"],
                                              float(inp.get("offset_balance", 0)),
                                              rate_schedule=rate_schedule,
                                              balance_injections=inp.get("_balance_injections") or None)
        else:
            self.loan = loan_schedule(loan_amount, rate, int(inp["loan_term_years"]),
                                      int(inp["io_period_years"]), inp["loan_type"],
                                      float(inp.get("offset_balance", 0)))
        self.rentals = rental_income_schedule(float(inp["weekly_rent"]),
                                              float(inp["occupancy_rate"]),
                                              float(inp.get("other_annual_income", 0)),
                                              float(inp["rent_growth_rate"]),
                                              float(inp["inflation_rate"]),
                                              reletting_weeks=float(inp.get("reletting_weeks", 0)),
                                              avg_tenancy_years=int(inp.get("avg_tenancy_years", 3)))
        self.expenses = expense_schedule(inp, self.rentals, float(inp["inflation_rate"]))

        # Capital improvements (Feature 4): route as a synthetic year-1 reno event so the
        # capex flows to depreciation + CGT cost base (repairs stay deductible in expenses).
        reno_events_all = list(inp.get("reno_events") or [])
        cap_imp = float(inp.get("capital_improvements", 0))
        if cap_imp > 0:
            d40_pct = float(inp.get("capital_div40_pct", 0))
            reno_events_all.append({"year": 1, "capex": cap_imp, "value_uplift": 0,
                                    "weekly_rent_uplift": 0,
                                    "div43_capex": cap_imp * (1 - d40_pct),
                                    "div40_capex": cap_imp * d40_pct})
        # A brand-new build always gets its (new) plant regardless of the flag —
        # the s.40-27 second-hand restriction only exists for previously-used assets.
        second_hand_eff = (bool(inp.get("second_hand_property", True))
                           and inp.get("new_or_established") != "New")
        self.depr = depreciation_schedule(float(inp["construction_cost"]),
                                          float(inp["div43_rate"]),
                                          float(inp["plant_equipment_value"]),
                                          int(inp["div40_life_years"]),
                                          inp["div40_method"],
                                          second_hand_eff,
                                          bool(inp.get("qs_report_available", True)),
                                          reno_events=reno_events_all or None)

        # Borrowing-cost deduction (Feature 2): deductible over 5 years, tax-only.
        if inp.get("deduct_borrowing_costs", True):
            self.borrowing_costs = borrowing_cost_deduction(
                acq, int(inp["loan_term_years"]), float(inp.get("other_borrowing_costs", 0)))
        else:
            self.borrowing_costs = [0.0] * 30

        self.inv1_income = inv1_income = float(inp["inv1_other_income"])
        self.inv2_income = inv2_income = float(inp["inv2_other_income"])
        self.inv1_share = inv1_share = (float(inp["inv1_ownership_pct"])
                                        if inp["ownership_type"] == "Tenants in Common" else 0.5)
        self.inv2_share = inv2_share = 1 - inv1_share
        mtr_override = float(inp.get("marginal_rate_override", 0))
        self.cap_growth = cap_growth = float(inp["capital_growth_rate"])

        # Ownership structure (Feature 3): individual flows losses to personal income now;
        # SMSF/trust/company quarantine losses (carried forward) and tax positive income at
        # the structure rate. carried_loss accumulates while geared.
        self.structure = structure = inp.get("ownership_structure", "individual")
        sp = structure_params(structure, float(inp.get("company_tax_rate", 0.30)))
        struct_quarantines = not sp["ng_flows"]
        struct_rate = sp["flat_tax_rate"]
        carried_loss = 0.0

        # 2026-27 Budget negative-gearing reform: established properties acquired after
        # 12 May 2026 have losses quarantined from FY2027-28; pre-cutoff & new builds exempt.
        # _force_old_regime (regime comparison) reinstates full deductibility throughout.
        self.grandfathered = grandfathered = ng_acquired_before_cutoff(
            inp["year_of_purchase"], int(inp.get("purchase_month", 6)))
        self.pre_reform_years = years_before_reform(self.acquisition_year,
                                                    int(inp.get("purchase_month", 6)))
        is_new_build = inp.get("new_or_established") == "New"
        force_old = bool(inp.get("_force_old_regime", False))
        med1 = float(inp["inv1_medicare_rate"])
        med2 = float(inp["inv2_medicare_rate"])
        ph1, ph2 = bool(inp["inv1_private_health"]), bool(inp["inv2_private_health"])
        hecs1, hecs2 = bool(inp["inv1_hecs_debt"]), bool(inp["inv2_hecs_debt"])
        income_growth = float(inp.get("income_growth_rate", 0))

        # Reno levers: value/rent uplift and capex outflow from the reno year.
        reno_events = reno_events_all
        reno_value_uplift = {}   # year -> cumulative value uplift applied from that year
        reno_capex = {}          # year -> capex cash outflow
        reno_rent_uplift = {}    # year -> extra annual rent from that year
        for ev in reno_events:
            yr = int(ev.get("year", 1))
            reno_capex[yr] = reno_capex.get(yr, 0.0) + float(ev.get("capex", 0.0))
            reno_value_uplift[yr] = reno_value_uplift.get(yr, 0.0) + float(ev.get("value_uplift", 0.0))
            reno_rent_uplift[yr] = reno_rent_uplift.get(yr, 0.0) + \
                float(ev.get("weekly_rent_uplift", 0.0)) * 52 * float(inp["occupancy_rate"])
        self.reno_capex = reno_capex
        self.reno_capex_total = sum(reno_capex.values())

        years_out = []
        cum_atcf = cum_depr = cum_interest = cum_ng_saving = 0.0
        cum_value_uplift = cum_rent_uplift = 0.0

        for y in range(1, 31):
            r = self.rentals[y - 1]
            e = self.expenses[y - 1]
            d = self.depr[y - 1]
            l = self.loan[y - 1]

            # Manufactured-equity levers carry forward from the reno year.
            cum_value_uplift += reno_value_uplift.get(y, 0.0)
            cum_rent_uplift += reno_rent_uplift.get(y, 0.0)
            capex_y = reno_capex.get(y, 0.0)

            effective_rental = r["total"] + cum_rent_uplift
            cash_expenses = e["total_cash_expenses"]
            interest = l["interest"]
            depreciation = d["total"]
            borrowing_cost = self.borrowing_costs[y - 1]

            row_cal_year = self.acquisition_year + y - 1
            net_taxable = effective_rental - cash_expenses - interest - depreciation - borrowing_cost
            inv1_net = net_taxable * inv1_share
            inv2_net = net_taxable * inv2_share
            # Wages grow, so marginal rates drift up through the (year-aware) brackets.
            ig = (1 + income_growth) ** (y - 1)
            mtr1 = mtr_override if mtr_override else marginal_rate(inv1_income * ig, med1, year=row_cal_year)
            mtr2 = mtr_override if mtr_override else marginal_rate(inv2_income * ig, med2, year=row_cal_year)

            # Share of this year's loss that can offset salary: none for entity structures;
            # for established property acquired after the cutoff, only the months of this
            # holding year that fall before 1 Jul 2027.
            if force_old:
                open_share = 1.0
            elif struct_quarantines:
                open_share = 0.0
            elif grandfathered or is_new_build:
                open_share = 1.0
            else:
                open_share = min(1.0, max(0.0, self.pre_reform_years - (y - 1)))
                if open_share and net_taxable >= 0:
                    open_share = 1.0   # no loss to split; the profit is taxed as usual
            quarantined = open_share == 0

            loss_absorbed = 0.0
            def _exact_saving(salary, share_amt, ph, hecs, med):
                # tax(salary) - tax(salary + property result): the true benefit/cost,
                # correct even when the amount straddles a bracket boundary (a flat
                # marginal rate misprices those years — external review finding #1).
                without = income_tax(salary, ph, hecs, med, year=row_cal_year)["total"]
                with_ = income_tax(salary + share_amt, ph, hecs, med, year=row_cal_year,
                                   investment_loss=-share_amt)["total"]
                return round(without - with_, 2)

            sal1, sal2 = inv1_income * ig, inv2_income * ig
            if not quarantined:
                if mtr_override:
                    ng1 = negative_gearing_saving(inv1_net * open_share, mtr1)["saving"]
                    ng2 = negative_gearing_saving(inv2_net * open_share, mtr2)["saving"]
                else:
                    ng1 = _exact_saving(sal1, inv1_net * open_share, ph1, hecs1, med1)
                    ng2 = _exact_saving(sal2, inv2_net * open_share, ph2, hecs2, med2)
                ng_total = ng1 + ng2
                carried_loss += max(0.0, -net_taxable) * (1 - open_share)
            else:
                # Quarantine losses (carry forward); tax any positive income at the
                # structure's flat rate, or exactly at beneficiary brackets for trusts.
                if net_taxable < 0:
                    carried_loss += -net_taxable
                    ng_total = 0.0
                else:
                    loss_absorbed = min(carried_loss, net_taxable)
                    carried_loss -= loss_absorbed
                    dist = net_taxable - loss_absorbed
                    if struct_rate is not None:
                        ng_total = -(dist * struct_rate)
                    elif mtr_override:
                        ng_total = -(dist * (mtr1 * inv1_share + mtr2 * inv2_share))
                    else:
                        ng_total = (_exact_saving(sal1, dist * inv1_share, ph1, hecs1, med1)
                                    + _exact_saving(sal2, dist * inv2_share, ph2, hecs2, med2))
                ng1 = ng_total * inv1_share
                ng2 = ng_total * inv2_share

            loan_outflow = l["annual_payment"]
            pre_tax_cf = effective_rental - cash_expenses - loan_outflow - capex_y
            after_tax_cf = pre_tax_cf + ng_total

            cum_atcf += after_tax_cf
            cum_depr += depreciation
            cum_interest += interest
            cum_ng_saving += ng_total

            prop_value = pp * (1 + cap_growth) ** y + cum_value_uplift
            loan_balance = l["closing_balance"]
            equity = prop_value - loan_balance
            cur_lvr = loan_balance / prop_value if prop_value else 0
            usable_equity = max(0.0, prop_value * 0.80 - loan_balance)

            gross_yield = (float(inp["weekly_rent"]) * 52 * (1 + float(inp["rent_growth_rate"])) ** (y - 1)) / pp
            net_rental = effective_rental - cash_expenses - interest
            net_yield = net_rental / pp

            # Coverage metrics: NOI (true property operating income, excl. debt &
            # depreciation), running cap rate, and debt coverage — actual and at an
            # APRA-style stressed rate (+3% on the opening balance, IO basis).
            noi = effective_rental - cash_expenses
            cap_rate_y = noi / prop_value if prop_value else 0.0
            dscr = noi / loan_outflow if loan_outflow > 0 else None
            icr = noi / interest if interest > 0 else None
            stressed_service = l["opening_balance"] * (rate + 0.03)
            dscr_stressed = noi / stressed_service if stressed_service > 0 else None

            years_out.append({
                "year": y,
                "calendar_year": self.acquisition_year + y - 1,
                "effective_rental": round(effective_rental, 2),
                "cash_expenses": round(cash_expenses, 2),
                "interest": round(interest, 2),
                "depreciation": round(depreciation, 2),
                "borrowing_cost": round(borrowing_cost, 2),
                "net_taxable": round(net_taxable, 2),
                "ng_saving": round(ng_total, 2),
                "ng_saving_inv1": round(ng1, 2),
                "ng_saving_inv2": round(ng2, 2),
                "ng_quarantined": quarantined,       # True only when the whole year is
                "ng_open_share": round(open_share, 4),
                "carried_loss": round(carried_loss, 2),
                "loss_absorbed": round(loss_absorbed, 2),
                "marginal_rate": round(mtr1 * inv1_share + mtr2 * inv2_share, 4),
                "pre_tax_cf": round(pre_tax_cf, 2),
                "after_tax_cf": round(after_tax_cf, 2),
                "after_tax_cf_weekly": round(after_tax_cf / 52, 2),
                "cum_atcf": round(cum_atcf, 2),
                "property_value": round(prop_value, 2),
                "loan_balance": round(loan_balance, 2),
                "equity": round(equity, 2),
                "lvr": round(cur_lvr, 4),
                "usable_equity": round(usable_equity, 2),
                "gross_yield": round(gross_yield, 4),
                "net_yield": round(net_yield, 4),
                "noi": round(noi, 2),
                "cap_rate": round(cap_rate_y, 4),
                "dscr": round(dscr, 3) if dscr is not None else None,
                "icr": round(icr, 3) if icr is not None else None,
                "dscr_stressed": round(dscr_stressed, 3) if dscr_stressed is not None else None,
                "cum_depreciation": round(cum_depr, 2),
                "cum_interest": round(cum_interest, 2),
                "cum_ng_saving": round(cum_ng_saving, 2),
            })
        self.years = years_out

    def _build_rate_schedule(self, base_rate):
        """
        Build a {year: annual_rate} map for the loan when a fixed period or a rate
        spike is configured. Returns None (legacy path) when neither is set.
          - fixed_rate for years 1..fixed_rate_years, then interest_rate (variable)
          - rate_spike_rate applied from rate_spike_year onward (overrides the above)
        """
        inp = self.inp
        fixed_years = int(inp.get("fixed_rate_years", 0) or 0)
        spike_year = int(inp.get("rate_spike_year", 0) or 0)
        spike_rate = float(inp.get("rate_spike_rate", 0) or 0)
        if fixed_years <= 0 and spike_year <= 0:
            return None
        variable = base_rate
        fixed = float(inp.get("fixed_rate", variable)) if fixed_years > 0 else variable
        sched = {}
        for y in range(1, 31):
            r = fixed if (fixed_years > 0 and y <= fixed_years) else variable
            if spike_year > 0 and spike_rate > 0 and y >= spike_year:
                r = spike_rate
            sched[y] = r
        return sched


# ─────────────────────────────────────────────────────────────────────────────
#  MAIN MODEL
# ─────────────────────────────────────────────────────────────────────────────

def _personal_rental(row, share, structure):
    """The part of a year's rental result that reaches an owner's personal tax return."""
    if structure not in ("individual", "trust"):
        return 0.0   # stays inside the SMSF / company
    if structure == "individual" and not row["ng_quarantined"]:
        return row["net_taxable"] * share * row["ng_open_share"]
    return max(0.0, row["net_taxable"] - row["loss_absorbed"]) * share   # profit after stored losses


class PropertyModel:
    def __init__(self, inp):
        self.inp = {**DEFAULTS, **inp}
        if "hold_period_years" in inp and "target_sale_year" not in inp:
            self.inp["target_sale_year"] = inp["hold_period_years"]   # one setting, two names

    def run(self):
        inp = self.inp
        proj = AssetProjection(inp)
        pp = proj.pp
        deposit = proj.deposit
        loan_amount = proj.loan_amount
        lvr = proj.lvr
        rate = proj.rate
        acq = proj.acq
        total_acq_cost = proj.total_acq_cost
        cash_invested = proj.cash_invested
        loan = proj.loan
        rentals = proj.rentals
        expenses = proj.expenses
        depr = proj.depr
        inv1_income = proj.inv1_income
        inv2_income = proj.inv2_income
        inv1_share = proj.inv1_share
        inv2_share = proj.inv2_share
        cap_growth = proj.cap_growth
        years_out = proj.years

        # ── Sale & CGT at target sale year ──
        sale_year = int(inp.get("target_sale_year", inp["hold_period_years"]))
        sale_year = max(1, min(30, sale_year))
        sy = years_out[sale_year - 1]

        # Terminal value: naive growth (legacy) vs exit-yield/cap-rate vs blend.
        terminal_noi = sy["effective_rental"] - sy["cash_expenses"]
        tv = terminal_value(sy["property_value"], terminal_noi,
                            inp.get("terminal_valuation_method", "growth"),
                            float(inp.get("exit_yield", 0.045)),
                            float(inp.get("exit_yield_premium", 0.0)))
        sale_price = tv["value_used"]
        selling_costs = sale_price * float(inp["selling_agent_fee_pct"]) + float(inp["other_selling_costs"])
        div43_claimed = sum(depr[i]["div43"] for i in range(sale_year))
        div40_recapture = sum(depr[i]["div40"] for i in range(sale_year))

        # Reno capex (manufactured equity) adds to the CGT cost base; 0 if no reno.
        cost_base = total_acq_cost + proj.reno_capex_total

        # Ownership structure drives the CGT discount and applicable tax rate;
        # the marginal rate is taken at the sale-year financial year (year-aware).
        structure = inp.get("ownership_structure", "individual")
        company_rate = float(inp.get("company_tax_rate", 0.30))
        sale_year_cal = proj.acquisition_year + sale_year - 1
        # Marginal rate at sale reflects wages grown to the sale year.
        ig_sale = (1 + float(inp.get("income_growth_rate", 0))) ** (sale_year - 1)
        sp = structure_params(structure, company_rate)
        flat_rate = sp["flat_tax_rate"]   # SMSF / company: entity-level rate
        fixed_rate = flat_rate if flat_rate is not None \
            else float(inp.get("marginal_rate_override", 0)) or None
        salary_sale = (inv1_income * ig_sale, inv2_income * ig_sale)
        shares = (inv1_share, inv2_share)
        # Taxable income the gain sits on top of. The portfolio passes each owner's figure
        # with their other rentals and any gains already made that year.
        base_income = inp.get("_income_at_sale") or [
            sal + _personal_rental(sy, sh, structure) for sal, sh in zip(salary_sale, shares)]

        def _taxers(incomes):
            return [GainTax(fixed_rate, incomes[i], sale_year_cal, float(inp[f"inv{i+1}_medicare_rate"]),
                            bool(inp[f"inv{i+1}_private_health"])) for i in (0, 1)]

        taxer1, taxer2 = _taxers(base_income)
        if structure == "individual":
            disc1 = float(inp["inv1_cgt_discount"])
            disc2 = float(inp["inv2_cgt_discount"])
        else:
            disc1 = disc2 = sp["cgt_discount"]
        mtr1_cgt, mtr2_cgt = (fixed_rate if fixed_rate is not None else
                              marginal_rate(salary_sale[i], float(inp[f"inv{i+1}_medicare_rate"]),
                                            year=sale_year_cal) for i in (0, 1))

        # CGT under the 2026-27 reform (apportioned across 1 Jul 2027). Per investor,
        # then summed into the combined position. Quarantined rental losses still
        # carried at the sale year are deductible against the capital gain.
        # The new rules cover individuals and trusts only: a complying SMSF keeps its
        # one-third discount, and a company has neither discount nor indexation.
        inflation = float(inp["inflation_rate"])
        is_new_build = inp.get("new_or_established") == "New"
        force_old_cgt = bool(inp.get("_force_old_regime", False)) or flat_rate is not None
        # The portfolio passes each owner's POOLED balance: stored losses from any of their
        # properties count against the gain on whichever one is sold.
        carried_inv1, carried_inv2 = inp.get("_carried_at_sale") or (
            sy.get("carried_loss", 0.0) * inv1_share, sy.get("carried_loss", 0.0) * inv2_share)

        def _cgt(share, taxer, disc, closs):
            args = [x * share for x in (cost_base, sale_price, selling_costs, div43_claimed,
                                        div40_recapture)] + [sale_year, taxer, disc]
            if force_old_cgt:
                return cgt_calculation(*args, carried_loss=closs,
                                       loss_after_discount=structure == "smsf")
            return cgt_calculation_apportioned(
                *args, inflation, pp * share, proj.pre_reform_years, is_new_build,
                carried_loss=closs,
                capex_by_year={y: v * share for y, v in proj.reno_capex.items() if y <= sale_year})

        cgt_inv1 = _cgt(inv1_share, taxer1, disc1, carried_inv1)
        cgt_inv2 = _cgt(inv2_share, taxer2, disc2, carried_inv2)
        # Combined position = the two owners' positions added together.
        cgt_combined = {k: round(v + cgt_inv2[k], 2)
                        if isinstance(v, (int, float)) and not isinstance(v, bool) else v
                        for k, v in cgt_inv1.items()}
        cgt_combined["cgt_discount_applied"] = (cgt_inv1["cgt_discount_applied"] * inv1_share
                                                + cgt_inv2["cgt_discount_applied"] * inv2_share)
        if "min_tax_applied" in cgt_inv1:
            cgt_combined["min_tax_applied"] = cgt_inv1["min_tax_applied"] or cgt_inv2["min_tax_applied"]

        # One set of words for the CGT rules, used by every label. A new-build election is
        # only named when both owners elect the same way.
        applied_discount = disc1 * inv1_share + disc2 * inv2_share
        elections = {cgt_inv1.get("elected"), cgt_inv2.get("elected")}
        election = elections.pop() if len(elections) == 1 else None

        def _treatment(hold, elected=None):
            return cgt_treatment(proj.pre_reform_years, hold, is_new_build, applied_discount,
                                 structure in ("individual", "trust"), elected, force_old_cgt)

        treatment = _treatment(sale_year, election)

        # ── Old-vs-new regime comparison (2026-27 Budget reforms vs pre-budget) ──
        ng_benefit_new = sum(years_out[i]["ng_saving"] for i in range(sale_year))
        after_tax_cg_new = cgt_combined["after_tax_cg"]
        regime_comparison = None
        if not inp.get("_force_old_regime") and not inp.get("_skip_regime_comparison"):
            old = PropertyModel({**inp, "_force_old_regime": True,
                                 "_skip_regime_comparison": True}).run()
            ng_benefit_old = sum(old["years"][i]["ng_saving"] for i in range(sale_year))
            after_tax_cg_old = old["cgt"]["combined"]["after_tax_cg"]
            regime_comparison = {
                "ng_benefit_old": round(ng_benefit_old, 2),
                "ng_benefit_new": round(ng_benefit_new, 2),
                "ng_benefit_impact": round(ng_benefit_new - ng_benefit_old, 2),
                "after_tax_cg_old": round(after_tax_cg_old, 2),
                "after_tax_cg_new": round(after_tax_cg_new, 2),
                "irr_old": old["kpis"]["irr"], "irr_new": _round4(irr(
                    [-cash_invested] + [years_out[i]["after_tax_cf"] for i in range(sale_year - 1)]
                    + [sy["after_tax_cf"] + cgt_combined["net_proceeds"] - sy["loan_balance"]
                       - cgt_combined["cgt_tax"] - cgt_combined["recapture_tax"]])),
                "cg_impact": round(after_tax_cg_new - after_tax_cg_old, 2),
                "total_impact": round((ng_benefit_new - ng_benefit_old)
                                      + (after_tax_cg_new - after_tax_cg_old), 2),
                "reforms_apply": not (proj.grandfathered or is_new_build or structure == "smsf"),
            }

        # ── Portfolio metrics ──
        net_sale_proceeds = cgt_combined["net_proceeds"] - sy["loan_balance"] \
            - cgt_combined["cgt_tax"] - cgt_combined["recapture_tax"]
        cashflows = [-cash_invested] + [years_out[i]["after_tax_cf"] for i in range(sale_year)]
        cashflows[-1] += net_sale_proceeds
        irr_val = irr(cashflows)

        npv5 = npv(cashflows, 0.05)
        npv7 = npv(cashflows, 0.07)
        npv10 = npv(cashflows, 0.10)
        discount_npv = npv(cashflows, float(inp.get("discount_rate_npv", 0.07)))

        # break-even year (cum atcf positive)
        breakeven = next((yo["year"] for yo in years_out if yo["cum_atcf"] > 0), None)

        # Realized wealth if sold in the target year: what actually lands in the bank
        # (net sale proceeds after loan/taxes) plus cashflow banked along the way.
        # The previous equity + cumCF + gain sum double-counted the gross gain.
        total_wealth_sale = net_sale_proceeds + sy["cum_atcf"]
        total_return = cgt_combined["after_tax_cg"] + sy["cum_atcf"]
        roi = total_return / cash_invested if cash_invested else 0
        annualised = ((1 + roi) ** (1 / sale_year) - 1) if roi > -1 else 0

        initial_equity = cash_invested   # the honest base: all cash in, not just deposit
        final_equity = sy["equity"]
        equity_cagr = (final_equity / initial_equity) ** (1 / sale_year) - 1 if initial_equity > 0 else 0

        # ── Returns & valuation rigour ──
        inflation = float(inp["inflation_rate"])
        mtr1 = marginal_rate(inv1_income, float(inp["inv1_medicare_rate"]))
        mtr2 = marginal_rate(inv2_income, float(inp["inv2_medicare_rate"]))
        mtr_blended = flat_rate if flat_rate is not None else mtr1 * inv1_share + mtr2 * inv2_share

        # Unlevered (all-cash) cashflow vector: no loan, so no interest, principal,
        # LMI or loan-establishment cost. Property income is taxed at the blended MTR.
        unlev_t0 = total_acq_cost - acq["lmi"] - acq["loan_establishment"]
        unlev_cf = [-unlev_t0]
        for i in range(sale_year):
            yo = years_out[i]
            net_operating = yo["effective_rental"] - yo["cash_expenses"]
            taxable_unlev = net_operating - yo["depreciation"]
            unlev_cf.append(round(net_operating - taxable_unlev * mtr_blended, 2))
        unlev_terminal = cgt_combined["net_proceeds"] - cgt_combined["cgt_tax"] \
            - cgt_combined["recapture_tax"]
        unlev_cf[-1] += unlev_terminal

        irr_levered = irr_val
        irr_unlevered = irr(unlev_cf)
        eq_multiple = equity_multiple(cashflows)
        atcf_series = [years_out[i]["after_tax_cf"] for i in range(sale_year)]
        coc_year1 = cash_on_cash(atcf_series[0], cash_invested)
        coc_avg = cash_on_cash(sum(atcf_series) / sale_year, cash_invested)
        attribution = return_attribution(sy["cum_atcf"], cgt_combined["after_tax_cg"])

        # Yield on cost vs market yield (manufactured-value premium)
        mkt_value_purchase = float(inp.get("market_value_at_purchase", 0)) or pp
        stabilised_net_rent = y1_net = years_out[0]["effective_rental"] - years_out[0]["cash_expenses"]
        yoc = yield_on_cost(stabilised_net_rent, total_acq_cost)
        market_yield = round(stabilised_net_rent / mkt_value_purchase, 4) if mkt_value_purchase else 0.0
        instant_equity = round(mkt_value_purchase - pp, 2)
        land_value = float(inp.get("land_value", 0))
        land_to_asset = round(land_value / pp, 4) if land_value else None

        # Opportunity-cost benchmark — AFTER TAX, on the same terms as the property:
        # distributions taxed each year, and the sale taxed at the same brackets under the
        # same rules (the 2027 CGT changes cover shares and funds as well as property).
        benchmark_ret = float(inp.get("benchmark_return", 0.075))
        bench_mode = inp.get("benchmark_contrib_mode", "lump_deposit")
        index_taxers = _taxers(salary_sale)

        def _index_exit_tax(pre, post):
            total = 0.0
            for t, sh, d in zip(index_taxers, shares, (disc1, disc2)):
                part = t.split(pre * sh * (1 - (d if sale_year >= 1 else 0)), post * sh)
                total += part["discounted"] + part["indexed"]
            return total

        index_args = dict(mtr=mtr1_cgt * inv1_share + mtr2_cgt * inv2_share,
                          dist_yield=float(inp.get("benchmark_dist_yield", 0.02)),
                          pre_years=None if force_old_cgt else proj.pre_reform_years,
                          inflation=inflation)
        benchmark_wealth = benchmark_projection(cash_invested, atcf_series, benchmark_ret, sale_year,
                                                bench_mode, exit_tax=_index_exit_tax, **index_args)
        # Year-by-year version for buy-vs-rentvest: always adds the holding costs.
        invest_curve, _gains = invest_in_index(
            cash_invested, [max(0.0, -c) for c in atcf_series], benchmark_ret, sale_year, **index_args)
        invest_curve[-1] -= _index_exit_tax(*_gains)
        excess_vs_benchmark = round((irr_levered or 0) - benchmark_ret, 4)

        returns = {
            "irr_levered": round(irr_levered, 4) if irr_levered is not None else None,
            "irr_unlevered": round(irr_unlevered, 4) if irr_unlevered is not None else None,
            "leverage_contribution": round((irr_levered or 0) - (irr_unlevered or 0), 4),
            "irr_real_levered": real_return(irr_levered, inflation),
            "equity_cagr_real": real_return(equity_cagr, inflation),
            "equity_multiple": eq_multiple,
            "moic": eq_multiple,
            "coc_year1": coc_year1,
            "coc_avg": coc_avg,
            "attribution": attribution,
            "income_return_pct": attribution["income_pct"],
            "capital_return_pct": attribution["capital_pct"],
            "yield_on_cost": yoc,
            "market_yield": market_yield,
            "manufactured_yield_premium": round(yoc - market_yield, 4),
            "instant_equity": instant_equity,
            "land_to_asset": land_to_asset,
            "terminal_value": tv,
            "benchmark_return": benchmark_ret,
            "benchmark_terminal_wealth": benchmark_wealth,
            "invest_curve": [round(v, 2) for v in invest_curve],
            "property_terminal_wealth": round(total_wealth_sale, 2),
            "excess_vs_benchmark": excess_vs_benchmark,
            "beats_benchmark": total_wealth_sale > benchmark_wealth,
            "unlevered_cashflows": [round(c, 2) for c in unlev_cf],
        }

        # KPI summary
        y1 = years_out[0]
        # When the salary offset stops part-way through the hold, year 1 flatters the weekly
        # cost, so also report the first year without it.
        first_q = next((yo for yo in years_out[:sale_year] if yo["ng_quarantined"]), None)
        ongoing = (first_q if first_q and y1["ng_saving"] > 0 and not y1["ng_quarantined"]
                   and first_q["after_tax_cf"] < y1["after_tax_cf"] else None)
        kpis = {
            "purchase_price": pp,
            "loan_amount": loan_amount,
            "lvr": round(lvr, 4),
            "deposit": deposit,
            "cash_invested": round(cash_invested, 2),
            "total_acquisition_cost": round(total_acq_cost, 2),
            "gross_yield": round(y1["gross_yield"], 4),
            "net_yield": round(y1["net_yield"], 4),
            "combined_ng_saving": y1["ng_saving"],
            "weekly_holding_cost": round(y1["after_tax_cf"] / 52, 2),
            "weekly_holding_ongoing": round(ongoing["after_tax_cf"] / 52, 2) if ongoing else None,
            "weekly_ongoing_year": ongoing["year"] if ongoing else None,
            "sale_price": sale_price,
            "after_tax_cg": cgt_combined["after_tax_cg"],
            "irr": round(irr_val, 4) if irr_val is not None else None,
            "total_wealth": round(total_wealth_sale, 2),
            "total_return": round(total_return, 2),
            "roi": round(roi, 4),
            "annualised_return": round(annualised, 4),
            "npv7": round(npv7, 2),
            "breakeven_year": breakeven,
            "equity_cagr": round(equity_cagr, 4),
            "annual_interest_y1": y1["interest"],
            "net_taxable_y1": y1["net_taxable"],
            # Returns rigour (additive)
            "irr_levered": returns["irr_levered"],
            "irr_unlevered": returns["irr_unlevered"],
            "irr_real_levered": returns["irr_real_levered"],
            "leverage_contribution": returns["leverage_contribution"],
            "equity_multiple": returns["equity_multiple"],
            "coc_year1": returns["coc_year1"],
            "yield_on_cost": returns["yield_on_cost"],
            "income_return_pct": returns["income_return_pct"],
            "capital_return_pct": returns["capital_return_pct"],
            "implied_exit_cap_rate": tv["implied_exit_cap_rate"],
            "benchmark_terminal_wealth": returns["benchmark_terminal_wealth"],
            "excess_vs_benchmark": returns["excess_vs_benchmark"],
            "beats_benchmark": returns["beats_benchmark"],
        }

        # ── Per-investor positions (year 1 + lifetime) ──
        investors = self._investor_positions(inp, years_out, sale_year, cgt_inv1, cgt_inv2,
                                              inv1_share, inv2_share, cash_invested)

        # ── Tax analysis tools ──
        tax_schedule = self._tax_position_schedule(inp, years_out, sale_year)
        cgt_worksheet = self._cgt_worksheet(cgt_combined, sale_year_cal, proj.pre_reform_years, treatment, election,
                                            applied_discount, structure in ("individual", "trust"))
        carried_loss_schedule = self._carried_loss_schedule(years_out, sale_year)

        # health checks
        health = self._health_checks(inp, lvr, kpis, acq, y1, sale_year, treatment)

        purchase_fy = proj.acquisition_year - (int(inp.get("purchase_month", 6)) < 7)
        fy_label = f"FY{sale_year_cal}-{(sale_year_cal + 1) % 100:02d}"
        return {
            "kpis": kpis,
            "acquisition": acq,
            "years": years_out,
            "loan": loan,
            "rentals": rentals,
            "expenses": expenses,
            "depreciation": depr,
            "cgt": {"inv1": cgt_inv1, "inv2": cgt_inv2, "combined": cgt_combined,
                    "sale_year": sale_year, "selling_costs": round(selling_costs, 2),
                    "div43_claimed": round(div43_claimed, 2),
                    "div40_recapture": round(div40_recapture, 2)},
            "investors": investors,
            "returns": returns,
            "tax_schedule": tax_schedule,
            "cgt_worksheet": cgt_worksheet,
            "carried_loss_schedule": carried_loss_schedule,
            "regime_comparison": regime_comparison,
            "tax_detail": {
                "land_tax_y1": expenses[0].get("land_tax", 0),
                "structure": structure,
                "applied_cgt_discount": round(applied_discount, 4),
                "cgt_treatment": treatment,
                "cgt_treatment_by_year": [_treatment(h)["short"] for h in range(1, 31)],
                "applied_tax_rate": round(cgt_combined["cgt_tax"] / cgt_combined["taxable_capital_gain"], 4)
                if cgt_combined["taxable_capital_gain"] > 0 else 0.0,
                "borrowing_cost_y1": years_out[0].get("borrowing_cost", 0),
                "bracket_year": int(proj.acquisition_year),
                "fy_label_purchase": f"FY{purchase_fy}-{(purchase_fy + 1) % 100:02d}",
                "fy_label_sale": fy_label,
                "ng_grandfathered": proj.grandfathered or is_new_build,   # keeps the old NG rules
                "ng_open_months": round(12 * max(0, proj.pre_reform_years)),   # to 30 Jun 2027
                "ng_exempt_new_build": is_new_build and not proj.grandfathered,
                "cgt_regime": cgt_combined.get("regime"),
            },
            "portfolio": {
                "irr": round(irr_val, 4) if irr_val is not None else None,
                "npv5": round(npv5, 2), "npv7": round(npv7, 2), "npv10": round(npv10, 2),
                "npv_discount": round(discount_npv, 2),
                "breakeven_year": breakeven,
                "equity_cagr": round(equity_cagr, 4),
                "net_sale_proceeds": round(net_sale_proceeds, 2),
                "cashflows": [round(c, 2) for c in cashflows],
            },
            "health": health,
            "meta": {"sale_year": sale_year, "inv1_share": inv1_share, "inv2_share": inv2_share,
                     "loan_type": inp["loan_type"], "rate": rate},
        }

    def _investor_positions(self, inp, years, sale_year, cgt1, cgt2, s1, s2, cash_invested):
        out = []
        sy = years[sale_year - 1]
        configs = [
            ("inv1", inp["inv1_name"], float(inp["inv1_other_income"]), s1,
             float(inp["inv1_medicare_rate"]), bool(inp["inv1_hecs_debt"]),
             bool(inp["inv1_private_health"]), float(inp["inv1_cgt_discount"]), cgt1),
            ("inv2", inp["inv2_name"], float(inp["inv2_other_income"]), s2,
             float(inp["inv2_medicare_rate"]), bool(inp["inv2_hecs_debt"]),
             bool(inp["inv2_private_health"]), float(inp["inv2_cgt_discount"]), cgt2),
        ]
        py = int(inp["year_of_purchase"])
        structure = inp.get("ownership_structure", "individual")
        for key, name, income, share, med, hecs, phealth, cgtd, cgt in configs:
            mtr = marginal_rate(income, med, year=py)
            tax_salary = income_tax(income, phealth, hecs, med, year=py)
            y1 = years[0]
            rental_share = _personal_rental(y1, share, structure)
            combined_income = income + rental_share
            tax_combined = income_tax(combined_income, phealth, hecs, med, year=py,
                                      investment_loss=-rental_share)
            ng_saving_y1 = tax_salary["total"] - tax_combined["total"]
            cum_ng = sum(y["ng_saving_inv1" if key == "inv1" else "ng_saving_inv2"]
                         for y in years[:sale_year])
            total_return = cgt["after_tax_cg"] + sum(y["after_tax_cf"] for y in years[:sale_year]) * share
            cash_inv_share = cash_invested * share
            roi = total_return / cash_inv_share if cash_inv_share else 0
            payg_fortnight = ng_saving_y1 / 26
            out.append({
                "key": key, "name": name, "income": income, "share": round(share, 4),
                "marginal_rate": round(mtr, 4),
                "rental_share_y1": round(rental_share, 2),
                "combined_income": round(combined_income, 2),
                "tax_on_salary": tax_salary["total"],
                "tax_on_combined": tax_combined["total"],
                "ng_saving_y1": round(ng_saving_y1, 2),
                "ng_saving_weekly": round(ng_saving_y1 / 52, 2),
                "payg_fortnight": round(payg_fortnight, 2),
                "cum_ng_saving": round(cum_ng, 2),
                "cgt": cgt,
                "cgt_payable": cgt["cgt_tax"] + cgt["recapture_tax"],
                "after_tax_cg": cgt["after_tax_cg"],
                "after_tax_weekly_cost": round(y1["after_tax_cf"] * share / 52, 2),
                "total_return": round(total_return, 2),
                "cash_invested": round(cash_inv_share, 2),
                "roi": round(roi, 4),
                "annualised": round(((1 + roi) ** (1 / sale_year) - 1) if roi > -1 else 0, 4),
                "cgt_discount": cgtd,
                "div293_y1": income_tax(combined_income, phealth, hecs, med,
                                        year=int(inp["year_of_purchase"]),
                                        super_contribution=float(inp.get(key + "_super_contribution", 0)))["div293"],
            })
        return out

    def _tax_position_schedule(self, inp, years, sale_year):
        """
        Tool 1 — per-investor, per-year tax position: tax computed WITH vs WITHOUT the
        property's rental result at the actual (year-aware) brackets, so the true
        gearing benefit is shown rather than a flat marginal approximation.
        Structure-aware: only amounts that actually reach a personal return are
        included — individuals take the full share; trusts distribute positive income
        (net of absorbed losses); SMSF/company results stay inside the entity.
        """
        structure = inp.get("ownership_structure", "individual")
        out = {"inv1": [], "inv2": []}
        for key in ("inv1", "inv2"):
            income = float(inp[key + "_other_income"])
            share = (float(inp["inv1_ownership_pct"]) if inp["ownership_type"] == "Tenants in Common"
                     else 0.5)
            share = share if key == "inv1" else 1 - share
            ph = bool(inp[key + "_private_health"])
            hecs = bool(inp[key + "_hecs_debt"])
            med = float(inp[key + "_medicare_rate"])
            sc = float(inp.get(key + "_super_contribution", 0))
            income_growth = float(inp.get("income_growth_rate", 0))
            for i in range(sale_year):
                yo = years[i]
                cal = yo["calendar_year"]
                income_y = income * (1 + income_growth) ** i
                rental_share = _personal_rental(yo, share, structure)
                without = income_tax(income_y, ph, hecs, med, year=cal, super_contribution=sc)
                with_ = income_tax(income_y + rental_share, ph, hecs, med, year=cal, super_contribution=sc,
                                   investment_loss=-rental_share)
                brk = brackets_for_year(cal)
                rate = next((r for lo, hi, b, r in brk if income_y + rental_share <= hi), brk[-1][3])
                out[key].append({
                    "year": yo["year"], "calendar_year": cal,
                    "fy_label": f"FY{cal}-{(cal + 1) % 100:02d}",
                    "taxable_income": round(income_y + rental_share, 2),
                    "tax": with_["tax"], "medicare": with_["medicare"], "surcharge": with_["surcharge"],
                    "help": with_["help"], "div293": with_["div293"], "total_tax": with_["total"],
                    "effective_rate": with_["effective_rate"], "marginal_rate": with_["marginal_rate"],
                    "bracket_rate": round(rate, 3),
                    "tax_with": with_["total"], "tax_without": without["total"],
                    "gearing_benefit": round(without["total"] - with_["total"], 2),
                    "quarantined": yo.get("ng_quarantined", False),
                })
        return out

    def _cgt_worksheet(self, combined, sale_year_cal, pre_years, treatment, election, discount,
                       min_tax):
        """Tool 2 — ordered CGT worksheet incl. the pre/post-1Jul2027 apportionment."""
        c = combined
        disc = f"{discount * 100:.3g}% discount" if discount > 0 else "no discount"
        lines = [
            ("Sale price", c["sale_price"]),
            ("Less selling costs", -c["selling_costs"]),
            ("Net proceeds", c["net_proceeds"]),
            ("Cost base", c["cost_base"]),
            ("Less Div43 capital works claimed (s.110-45)", -c["div43_claimed"]),
            ("Adjusted cost base", c["adjusted_cost_base"]),
            ("Gross capital gain", c["gross_cg"]),
        ]
        if c.get("carried_loss_applied", 0) > 0:
            lines.append(("Less carried-forward rental losses applied", -c["carried_loss_applied"]))
        if c.get("regime") == "indexation_30min" and election != "old":
            if pre_years > 0:
                lines += [
                    (f"Gain to 30 Jun 2027 ({disc})", c.get("pre_gain", 0)),
                    ("  tax on that portion", c.get("pre_tax", 0)),
                ]
            lines += [
                (f"Gain from 1 Jul 2027 (indexed{', 30% min' if min_tax else ''})", c.get("post_gain", 0)),
                ("  tax on that portion", c.get("post_tax", 0)),
            ]
        else:
            lines.append((f"Taxable capital gain ({'after ' if discount > 0 else ''}{disc})",
                          c["taxable_capital_gain"]))
        if c.get("carried_loss_expired", 0) > 0.5:
            lines.append(("Stored losses still unused (carry forward)", -c["carried_loss_expired"]))
        lines += [
            ("Div40 plant recapture (ordinary income)", c["div40_recapture"]),
            ("Recapture tax", c["recapture_tax"]),
            ("CGT payable", c["cgt_tax"]),
            ("After-tax capital gain", c["after_tax_cg"]),
        ]
        return {
            "regime": c.get("regime"),
            "regime_label": treatment["label"],
            "sale_fy": f"FY{sale_year_cal}-{(sale_year_cal + 1) % 100:02d}",
            "min_tax_applied": c.get("min_tax_applied", False) and election != "old",
            "value_at_2027": c.get("value_at_2027"),
            "indexed_cost_base": c.get("indexed_cost_base"),
            "elected": election,
            "lines": [{"label": l, "amount": round(v, 2)} for l, v in lines],
        }

    def _carried_loss_schedule(self, years, sale_year):
        """Tool 3 — year-by-year quarantined-loss balance (carry-forward) and absorption."""
        out = []
        prev = 0.0
        for i in range(sale_year):
            yo = years[i]
            bal = yo.get("carried_loss", 0.0)
            absorbed = yo.get("loss_absorbed", 0.0)
            added = round(max(0.0, bal - prev + absorbed), 2)
            out.append({
                "year": yo["year"], "calendar_year": yo["calendar_year"],
                "quarantined": yo.get("ng_quarantined", False),
                "open_share": yo.get("ng_open_share", 1.0),
                "loss_added": added, "loss_absorbed": round(absorbed, 2),
                "carried_loss_balance": round(bal, 2),
            })
            prev = bal
        return out

    def _health_checks(self, inp, lvr, kpis, acq, y1, sale_year, treatment):
        checks = []

        def add(level, msg):
            checks.append({"level": level, "msg": msg})

        if lvr > 0.95:
            add("error", f"LVR {lvr*100:.1f}% — typically unacceptable to lenders")
        elif lvr > 0.90:
            add("warn", f"LVR {lvr*100:.1f}% — very high risk, large LMI premium")
        elif lvr > 0.80:
            add("warn", f"LVR {lvr*100:.1f}% — LMI applies (est. ${acq['lmi']:,.0f})")
        else:
            add("ok", f"LVR {lvr*100:.1f}% — no LMI required")

        io = int(inp["io_period_years"])
        if inp["loan_type"] == "Interest Only":
            if io > int(inp["loan_term_years"]):
                add("error", "IO period exceeds loan term")
            elif io > 5:
                add("warn", f"IO period {io}yr — beyond typical 5yr, APRA scrutiny")
            else:
                add("info", f"Interest Only for {io} years")

        gy = kpis["gross_yield"]
        if gy < 0.02:
            add("error", f"Gross yield {gy*100:.1f}% — very low")
        elif gy < 0.03:
            add("warn", f"Gross yield {gy*100:.1f}% — low yield risk")
        else:
            add("ok", f"Gross yield {gy*100:.1f}%")

        if y1["net_taxable"] < 0:
            gf_badge = (ng_acquired_before_cutoff(int(inp["year_of_purchase"]),
                                                  int(inp.get("purchase_month", 6)))
                        or inp.get("new_or_established") == "New")
            if gf_badge:
                add("info", f"Negatively geared — combined NG saving ${y1['ng_saving']:,.0f}/yr")
            elif y1["ng_quarantined"]:
                add("info", "Negatively geared — no salary tax saving; losses store up for sale")
            else:
                add("info", f"Negatively geared — ${y1['ng_saving']:,.0f} saved in yr 1 (losses to "
                            "30 Jun 2027), then losses store up for sale (2026-27 rules)")
        else:
            add("warn", f"Positively geared — ${y1['net_taxable']:,.0f} taxable, tax payable")

        if inp.get("stamp_duty_override", 0):
            add("warn", "Stamp duty manually overridden")

        if inp["new_or_established"] == "Established" and not inp.get("qs_report_available", True):
            add("warn", "Established property — Div 40 plant restricted (s.40-27, post May 2017)")

        if inp.get("first_home_buyer", False) and not inp.get("stamp_duty_override", 0):
            add("warn", "First home duty concession assumed — it requires living in the home first, "
                        "so it is not available if the property is rented out from settlement"
                if inp["state"] not in ("TAS", "NT")
                else f"No first home duty concession applies in {inp['state']}")

        if not float(inp.get("land_value", 0)) and not float(inp.get("land_tax", 0)) \
                and inp["state"] != "NT":
            add("info", "Land tax not included — enter the land value (Advanced) to estimate it")

        structure = inp.get("ownership_structure", "individual")
        bought = (int(inp["year_of_purchase"]), int(inp.get("purchase_month", 6)))
        if structure == "smsf" and kpis["loan_amount"] > 0 and bought >= (2026, 8):
            add("error", "SMSFs can no longer take out a new loan to buy residential property "
                         "(from 10 August 2026) — only a cash purchase is possible")
        if structure == "trust" and bought[0] + sale_year - 1 >= 2028:
            add("info", "The 30% minimum tax on discretionary trusts from 1 July 2028 is not modelled")

        if inp.get("foreign_purchaser", False):
            add("warn", "Foreign purchaser additional duty applies")

        add("ok" if treatment["short"].startswith("✓") else "info",
            f"Held {sale_year}yr — {treatment['long']}")

        if abs(float(inp["inv1_other_income"]) - float(inp["inv2_other_income"])) > 40000:
            add("info", "Income disparity >$40k — consider split optimisation")

        if inp.get("inv1_hecs_debt") or inp.get("inv2_hecs_debt"):
            add("info", "HECS/HELP: rental losses are added back, so they do not cut your repayments")

        rental_y1 = y1["effective_rental"]
        if rental_y1 > 0 and y1["interest"] / rental_y1 > 0.35:
            add("warn", "Interest > 35% of rental income — serviceability pressure")

        dscr1 = y1.get("dscr")
        if dscr1 is not None:
            if dscr1 >= 1.0:
                add("ok", f"Self-funding — NOI covers debt service (DSCR {dscr1:.2f})")
            else:
                add("info", f"DSCR {dscr1:.2f} — rent covers {dscr1*100:.0f}% of debt service, "
                            "shortfall funded from salary (typical for geared residential)")

        if y1["after_tax_cf"] / 52 < -1000:
            add("error", "Weekly holding cost worse than -$1,000 — serviceability risk")

        return checks


# ─────────────────────────────────────────────────────────────────────────────
#  PORTFOLIO ENGINE  (multi-property consolidation, pooled tax, recycling,
#  serviceability, velocity)
# ─────────────────────────────────────────────────────────────────────────────

def _portfolio_tax_benefit(pooled_income_by_inv, pcfg, year=None, years_elapsed=0):
    """
    Pooled negative-gearing benefit across ALL properties for each investor.
    Summing per-asset NG benefits is wrong because of bracket effects — the
    correct figure applies income_tax() ONCE to (other income + total property
    result) per investor, at the given financial year with wages grown to that
    year. pooled_income_by_inv values are net taxable property results (negative
    when geared); benefit = tax(other) - tax(other + pooled).
    """
    benefit = 0.0
    detail = {}
    ig = (1 + float(pcfg.get("income_growth_rate", 0))) ** max(0, years_elapsed)
    for key in ("inv1", "inv2"):
        other = float(pcfg[f"{key}_other_income"]) * ig
        pooled = pooled_income_by_inv[key]
        ph = bool(pcfg[f"{key}_private_health"])
        hecs = bool(pcfg[f"{key}_hecs_debt"])
        med = float(pcfg[f"{key}_medicare_rate"])
        t0 = income_tax(other, ph, hecs, med, year=year)["total"]
        t1 = income_tax(other + pooled, ph, hecs, med, year=year,
                        investment_loss=-pooled)["total"]
        detail[key] = round(t0 - t1, 2)
        benefit += t0 - t1
    return benefit, detail


def _portfolio_land_tax(land_by_state_by_owner, structure="individual", absentee=False):
    """
    Land tax is assessed on an owner's TOTAL landholdings in a state — assessing
    each property in isolation understates it (progressive scale). Aggregate land
    per (state, owner), assess once, and return totals + per-owner detail.
    land_by_state_by_owner = {state: {"inv1": land, "inv2": land}}.
    """
    total = 0.0
    by_owner = {"inv1": 0.0, "inv2": 0.0}
    by_state = {}
    by_owner_state = {}
    for state, owners in land_by_state_by_owner.items():
        state_total = 0.0
        for owner, land in owners.items():
            lt = land_tax(land, state, structure, absentee)["land_tax"]
            by_owner[owner] += lt
            by_owner_state[(owner, state)] = lt
            state_total += lt
        if state_total:
            by_state[state] = round(state_total, 2)
        total += state_total
    return {"total": round(total, 2), "by_owner": by_owner, "by_state": by_state,
            "by_owner_state": by_owner_state}


def serviceability_check(total_debt, avg_rate, gross_rent, pcfg, years_elapsed=0):
    """
    APRA-style stressed serviceability. Assesses the loan book at the actual
    rate plus an assessment buffer, shades rental income, and nets off living
    expenses + investor incomes (wages and living costs grown to the year).
    Returns the stressed DSCR, cash surplus, and an ok flag (surplus >= 0 AND
    DSCR >= min_dscr).
    """
    buffer = float(pcfg["assessment_rate_buffer"])
    shading = float(pcfg["rental_shading"])
    ig = (1 + float(pcfg.get("income_growth_rate", 0))) ** max(0, years_elapsed)
    living = float(pcfg["living_expenses"]) * ig
    income = (float(pcfg["inv1_other_income"]) + float(pcfg["inv2_other_income"])) * ig
    stressed_service = total_debt * (avg_rate + buffer)
    assessable = income + shading * gross_rent
    surplus = assessable - stressed_service - living
    # Residential serviceability is income-coverage based (lenders assess total
    # assessable income against the stressed loan book), not rent-only NOI DSCR.
    dscr = assessable / stressed_service if stressed_service > 0 else 99.0
    dscr_noi = (shading * gross_rent) / stressed_service if stressed_service > 0 else 99.0
    return {
        "stressed_service": round(stressed_service, 2),
        "assessable_income": round(assessable, 2),
        "surplus": round(surplus, 2),
        "dscr": round(dscr, 3),
        "dscr_noi": round(dscr_noi, 3),
        "ok": surplus >= 0 and dscr >= float(pcfg["min_dscr"]),
    }


class PortfolioModel:
    """
    Consolidates N AssetProjection-backed properties acquired across a calendar
    timeline into a single position: portfolio cashflow, equity, blended LVR,
    debt, pooled tax, dated (xirr) portfolio IRR, equity recycling and
    serviceability. Each property is a full PropertyModel input dict plus
    acquisition_year/label/deposit_source.
    """

    def __init__(self, body):
        self.props_in = body.get("properties", []) or []
        self.pcfg = {**PORTFOLIO_DEFAULTS, **(body.get("portfolio", {}) or {})}

    def run(self):
        pcfg = self.pcfg
        if not self.props_in:
            return {"error": "No properties supplied"}

        # 1. Build each asset, applying equity recycling to fund later deposits.
        assets = self._build_assets()

        start = min(a["acq_year"] for a in assets)
        end = max(a["acq_year"] + a["sale_year"] - 1 for a in assets)

        timeline = []
        dated_cf = []
        cum_operating = 0.0
        cum_sales = 0.0
        peak_lvr = peak_debt = 0.0
        income_total = 0.0
        acquisition_events = []
        health = []

        structure = pcfg.get("ownership_structure", "individual")
        land_tax_by_state_peak = {}

        struct_pools = structure == "individual"
        tax_years = self._tax_by_year(assets, start, end)

        for c in range(start, end + 1):
            t = c - start
            pv = debt = gross_rent = noi = interest = principal = usable = pre_tax = 0.0
            asset_ng_sum = 0.0   # structure-correct per-asset NG (entity-held assets)
            n_active = 0
            acq_cash = 0.0
            sale_proceeds = 0.0

            for a in assets:
                li = c - a["acq_year"]
                if 0 <= li < a["sale_year"]:
                    row = a["res"]["years"][li]
                    lrow = a["res"]["loan"][li]
                    selling_now = li == a["sale_year"] - 1
                    if not selling_now:
                        # a sold asset settles at year end: its value/debt leave the
                        # balance sheet — its terminal worth arrives as sale proceeds
                        # (previously BOTH were counted: review finding #3, ~$202k high)
                        pv += row["property_value"]
                        debt += row["loan_balance"]
                    gross_rent += row["effective_rental"]
                    noi += row["effective_rental"] - row["cash_expenses"]
                    interest += row["interest"]
                    principal += lrow["principal_paid"]
                    if not selling_now:
                        usable += row["usable_equity"]
                    pre_tax += row["pre_tax_cf"]
                    if not a["personal"]:
                        asset_ng_sum += row["ng_saving"]
                    n_active += 1
                if li == 0:  # acquisition year
                    acq_cash += a["cash_used"]
                    acquisition_events.append({
                        "year": c, "label": a["label"], "cash_used": round(a["cash_used"], 2),
                        "released_used": round(a["released_used"], 2),
                        "deposit_required": round(a["deposit_required"], 2),
                    })
                if li == a["sale_year"] - 1:  # final held year -> sale
                    sale_proceeds += a["net_sale_proceeds"]

            # Portfolio land tax (aggregated per owner per state): a deductible cash cost.
            ty = tax_years[c]
            land_tax_total = ty["land_tax"]
            for st, amt in ty["land_tax_by_state"].items():
                land_tax_by_state_peak[st] = max(land_tax_by_state_peak.get(st, 0), amt)

            if struct_pools:
                # Individuals: pool all properties into one return per investor (bracket
                # effects make summing per-asset NG wrong).
                # Any entity-held property stays off that return and brings its own figure.
                ng_benefit, _ = _portfolio_tax_benefit(ty["personal"], pcfg, year=c, years_elapsed=t)
                ng_benefit += asset_ng_sum
            else:
                # Entities (SMSF/company/trust): flat rates mean no bracket pooling, and
                # quarantine already applied per asset — the structure-correct figure IS
                # the sum of each asset's NG value.
                ng_benefit = asset_ng_sum
            operating_atcf = pre_tax - land_tax_total + ng_benefit
            net_cf = operating_atcf + sale_proceeds - acq_cash
            cum_operating += operating_atcf
            cum_sales += sale_proceeds
            equity = pv - debt
            lvr = debt / pv if pv else 0.0
            avg_rate = interest / debt if debt else 0.0
            serv = serviceability_check(debt, avg_rate, gross_rent, pcfg, years_elapsed=t)
            wealth = equity + cum_operating + cum_sales

            # acquisition cash goes out at the START of the year (t); the year's
            # operating result and any sale proceeds land at its END (t+1) — matching
            # the single-property convention (outlay at 0, first cashflow at 1).
            if acq_cash:
                dated_cf.append((float(t), -acq_cash))
            if operating_atcf or sale_proceeds:
                dated_cf.append((float(t) + 1.0, operating_atcf + sale_proceeds))
            income_total += operating_atcf
            peak_lvr = max(peak_lvr, lvr)
            peak_debt = max(peak_debt, debt)

            timeline.append({
                "calendar_year": c, "year_index": t, "n_active_properties": n_active,
                "portfolio_value": round(pv, 2), "total_debt": round(debt, 2),
                "portfolio_equity": round(equity, 2), "portfolio_lvr": round(lvr, 4),
                "usable_equity": round(usable, 2), "gross_rent": round(gross_rent, 2),
                "net_operating_income": round(noi, 2), "total_interest": round(interest, 2),
                "total_principal": round(principal, 2),
                "consolidated_pre_tax_cf": round(pre_tax, 2),
                "ng_benefit": round(ng_benefit, 2),
                "stored_losses": round(ty["stored"], 2),
                "consolidated_after_tax_cf": round(operating_atcf, 2),
                "cum_after_tax_cf": round(cum_operating, 2),
                "sale_proceeds": round(sale_proceeds, 2),
                "net_portfolio_cf": round(net_cf, 2),
                "portfolio_wealth": round(wealth, 2),
                "land_tax": round(land_tax_total, 2),
                "dscr": serv["dscr"], "serviceability_ok": serv["ok"],
            })

        # 2. Portfolio-level returns
        capital_total = sum(a["res"]["cgt"]["combined"]["after_tax_cg"] for a in assets)
        total_cash_invested = sum(a["cash_used"] for a in assets)
        port_cf_vector = [cf for _, cf in dated_cf]
        portfolio_irr = xirr(dated_cf)
        eq_multiple = equity_multiple(port_cf_vector)
        attribution = return_attribution(income_total, capital_total)
        inflation = float(self.props_in[0].get("inflation_rate", DEFAULTS["inflation_rate"]))

        # Benchmark: each tranche of out-of-pocket cash invested from its acquisition
        # year to the horizon end — AFTER TAX, same basis as the single-property view
        # (distributions taxed annually at the blended marginal rate, discounted CGT at exit).
        bench_ret = float(pcfg["benchmark_return"])
        bench_dy = float(pcfg.get("benchmark_dist_yield", 0.02))
        # Everything is sold at the horizon, so the tranches' gains are taxed together, split
        # equally between the owners and stacked on that year's salaries.
        incomes = [float(pcfg[o + "_other_income"]) * (1 + float(pcfg.get("income_growth_rate", 0)))
                   ** (end - start) for o in ("inv1", "inv2")]
        medicare = [float(pcfg[o + "_medicare_rate"]) for o in ("inv1", "inv2")]
        flat = structure_params(structure, float(pcfg.get("company_tax_rate", 0.30)))
        rate, disc = flat["flat_tax_rate"], flat["cgt_discount"]
        mtr_b = rate if rate is not None else sum(
            marginal_rate(i, m, year=end) for i, m in zip(incomes, medicare)) / 2
        benchmark_wealth = pre_gains = post_gains = 0.0
        for a in assets:
            if a["cash_used"] <= 0:
                continue
            curve, (pre, post) = invest_in_index(
                a["cash_used"], [], bench_ret, end - a["acq_year"] + 1, mtr_b, bench_dy,
                None if rate is not None
                else years_before_reform(a["acq_year"], int(a["run_pin"].get("purchase_month", 6))),
                inflation)
            benchmark_wealth += curve[-1]
            pre_gains, post_gains = pre_gains + pre, post_gains + post
        for i, m in zip(incomes, medicare):
            tax = GainTax(rate, i, end, m).split(pre_gains / 2 * (1 - disc), post_gains / 2)
            benchmark_wealth -= tax["discounted"] + tax["indexed"]
        final_wealth = timeline[-1]["portfolio_wealth"]

        # Health
        if peak_lvr > 0.80:
            health.append({"level": "warn",
                           "msg": f"Peak portfolio LVR {peak_lvr*100:.0f}% — recycling/leverage risk"})
        if any(not r["serviceability_ok"] for r in timeline):
            health.append({"level": "warn",
                           "msg": "Serviceability constraint breached in at least one year (stressed DSCR)"})
        else:
            health.append({"level": "ok", "msg": "Serviceability holds across the horizon (stressed)"})
        if portfolio_irr is not None:
            health.append({"level": "info",
                           "msg": f"Portfolio IRR {portfolio_irr*100:.1f}% vs benchmark {bench_ret*100:.1f}%"})

        stored_peak = max(ty["stored_before_sales"] for ty in tax_years.values())
        if stored_peak > 0.5:
            left = timeline[-1]["stored_losses"]
            health.append({"level": "info",
                           "msg": f"2026-27 rules: up to ${stored_peak:,.0f} of losses stored instead of "
                                  "offsetting salary, then used against rental profits and capital gains"
                                  + (f" (${left:,.0f} still unused at the end)" if left > 0.5 else "")})

        kpis = {
            "n_properties": len(assets),
            "total_cash_invested": round(total_cash_invested, 2),
            "portfolio_irr_levered": round(portfolio_irr, 4) if portfolio_irr is not None else None,
            "portfolio_real_irr": real_return(portfolio_irr, inflation),
            "portfolio_equity_multiple": eq_multiple,
            "peak_lvr": round(peak_lvr, 4),
            "peak_debt": round(peak_debt, 2),
            "final_portfolio_wealth": round(final_wealth, 2),
            "final_equity": timeline[-1]["portfolio_equity"],
            "income_return_pct": attribution["income_pct"],
            "capital_return_pct": attribution["capital_pct"],
            "benchmark_return": bench_ret,
            "benchmark_terminal_wealth": round(benchmark_wealth, 2),
            "excess_vs_benchmark": round(final_wealth - benchmark_wealth, 2),
            "beats_benchmark": final_wealth > benchmark_wealth,
            "portfolio_land_tax": round(sum(r["land_tax"] for r in timeline), 2),
            "peak_stored_losses": round(stored_peak, 2),
            "peak_annual_land_tax": round(max((r["land_tax"] for r in timeline), default=0), 2),
        }

        assets_out = [{
            "label": a["label"], "acquisition_year": a["acq_year"], "sale_year": a["sale_year"],
            "cash_used": round(a["cash_used"], 2), "released_used": round(a["released_used"], 2),
            "purchase_price": a["res"]["kpis"]["purchase_price"],
            "irr_levered": a["res"]["kpis"].get("irr_levered"),
            "equity_multiple": a["res"]["kpis"].get("equity_multiple"),
            "after_tax_cg": a["res"]["cgt"]["combined"]["after_tax_cg"],
            "yield_on_cost": a["res"]["kpis"].get("yield_on_cost"),
        } for a in assets]

        return {
            "kpis": kpis,
            "assets": assets_out,
            "timeline": timeline,
            "wealth_curve": [r["portfolio_wealth"] for r in timeline],
            "lvr_curve": [r["portfolio_lvr"] for r in timeline],
            "debt_curve": [r["total_debt"] for r in timeline],
            "equity_curve": [r["portfolio_equity"] for r in timeline],
            "acquisition_events": acquisition_events,
            "attribution": attribution,
            "land_tax_by_state": land_tax_by_state_peak,
            "health": health,
            "meta": {"start_year": start, "end_year": end,
                     "recycling_enabled": bool(pcfg["recycling_enabled"])},
        }

    def _tax_by_year(self, assets, start, end):
        """
        What reaches each owner's personal return every year under the 2026-27 rules, plus
        land tax. Losses that can't offset salary go into one pool per owner, which is used
        against profits from any of their rentals, then against the gain on each sale; what
        is left carries forward (ITAA 1997 s 26-155 and s 102-5). Properties sold with a
        pooled balance are re-run so their sale proceeds reflect it.
        """
        structure = self.pcfg.get("ownership_structure", "individual")
        absentee = bool(self.pcfg.get("absentee_owner", False))
        owners = ("inv1", "inv2")
        pool = dict.fromkeys(owners, 0.0)
        out = {}
        for c in range(start, end + 1):
            held = [(a, c - a["acq_year"]) for a in assets if 0 <= c - a["acq_year"] < a["sale_year"]]

            land = {}   # state -> {inv1, inv2} aggregate land value this year
            values = {}   # asset idx -> its land value this year
            if self._aggregate_land:
                for a, li in held:
                    if a["land_value"] > 0:
                        values[a["idx"]] = lv = a["land_value"] * (1 + a["cap_growth"]) ** li
                        st = land.setdefault(a["state"], dict.fromkeys(owners, 0.0))
                        for o in owners:
                            st[o] += lv * a[o + "_share"]
            plt = (_portfolio_land_tax(land, structure, absentee) if land
                   else {"total": 0.0, "by_state": {}, "by_owner_state": {}})

            personal = dict.fromkeys(owners, 0.0)
            for o in owners:
                profit = 0.0
                for a, li in held:
                    if not a["personal"]:
                        continue
                    row, share = a["res"]["years"][li], a[o + "_share"]
                    net = row["net_taxable"] * share
                    owned = values.get(a["idx"], 0.0) * share
                    if owned:   # this property's slice of the owner's land tax in that state
                        net -= plt["by_owner_state"][(o, a["state"])] * owned / land[a["state"]][o]
                    if net >= 0:
                        profit += net
                    else:
                        personal[o] += net * row["ng_open_share"]
                        pool[o] -= net * (1 - row["ng_open_share"])
                used = min(profit, pool[o])
                pool[o] -= used
                personal[o] += profit - used

            before_sales = sum(pool.values())
            gains = dict.fromkeys(owners, 0.0)   # taxable gains already made this year
            ig = (1 + float(self.pcfg.get("income_growth_rate", 0))) ** (c - start)
            for a, li in held:
                if not a["personal"] or li != a["sale_year"] - 1:
                    continue
                a["res"] = PropertyModel({
                    **a["run_pin"], "_carried_at_sale": [pool[o] for o in owners],
                    "_income_at_sale": [float(self.pcfg[o + "_other_income"]) * ig + personal[o]
                                        + gains[o] for o in owners]}).run()
                a["net_sale_proceeds"] = a["res"]["portfolio"]["net_sale_proceeds"]
                for o in owners:
                    pool[o] = a["res"]["cgt"][o].get("carried_loss_expired", 0.0)
                    gains[o] += (a["res"]["cgt"][o]["taxable_capital_gain"]
                                 + max(0.0, a["res"]["cgt"][o]["div40_recapture"]))
            out[c] = {"personal": personal, "stored_before_sales": before_sales,
                      "stored": sum(pool.values()), "land_tax": plt["total"],
                      "land_tax_by_state": plt["by_state"]}
        return out

    def _build_assets(self):
        """
        Build assets in acquisition order. With recycling enabled, a later
        property's deposit is funded from earlier assets' usable equity (an
        equity-release loan tranche raising their debt from that year) instead of
        fresh cash, so portfolio cash_invested reflects genuine out-of-pocket.
        """
        pcfg = self.pcfg
        recycling = bool(pcfg["recycling_enabled"])
        release_lvr = float(pcfg["equity_release_lvr"])
        buffer = float(pcfg["min_release_buffer"])

        # Land tax is assessed on each owner's TOTAL holdings per state. When any
        # property carries a land value, suppress per-asset land tax and aggregate
        # it at the portfolio level instead.
        self._aggregate_land = any(float(p.get("land_value", 0)) > 0 for p in self.props_in)

        ordered = sorted(
            enumerate(self.props_in),
            key=lambda kv: int(kv[1].get("acquisition_year", DEFAULTS["year_of_purchase"])))

        assets = []
        injections_by_asset = {}  # asset index in `assets` -> {year: amount}

        port_structure = pcfg.get("ownership_structure", "individual")
        for idx, p in ordered:
            pin = {**DEFAULTS, **p}
            # Portfolio-level entity structure flows to every property still at the
            # default; a property explicitly set to its own entity keeps it.
            if port_structure != "individual" \
                    and p.get("ownership_structure", "individual") == "individual":
                pin["ownership_structure"] = port_structure
            if self._aggregate_land:
                pin["_suppress_land_tax"] = True
            acq_year = int(p.get("acquisition_year", pin["year_of_purchase"]))
            pin["year_of_purchase"] = acq_year   # the tax rules follow this property's own date
            label = p.get("label") or f"Property {len(assets) + 1}"
            deposit_source = p.get("deposit_source", "cash")

            # First build a provisional run to learn deposit + acquisition cost.
            # (skip the old-vs-new comparison: it doubles runtime and portfolio
            # outputs never read it)
            pin["_skip_regime_comparison"] = True
            res0 = PropertyModel(pin).run()
            deposit_required = res0["kpis"]["cash_invested"]

            released_used = 0.0
            cash_used = deposit_required
            if recycling and deposit_source != "cash" and assets:
                # Usable equity available from earlier assets at this acq_year.
                avail = 0.0
                contributors = []
                for j, a in enumerate(assets):
                    li = acq_year - a["acq_year"]
                    if 0 <= li < a["sale_year"]:
                        row = a["res"]["years"][li]
                        ue = max(0.0, row["property_value"] * release_lvr - row["loan_balance"] - buffer)
                        if ue > 0:
                            avail += ue
                            contributors.append((j, ue))
                released_used = min(deposit_required, avail)
                cash_used = deposit_required - released_used
                # Raise earlier assets' debt pro-rata via equity-release tranches.
                if released_used > 0 and avail > 0:
                    for j, ue in contributors:
                        share = ue / avail
                        amt = released_used * share
                        injections_by_asset.setdefault(j, {})
                        injections_by_asset[j][acq_year] = \
                            injections_by_asset[j].get(acq_year, 0.0) + amt

            assets.append({
                "idx": idx, "label": label, "acq_year": acq_year,
                "pin": pin, "run_pin": pin, "res": res0,
                "personal": pin["ownership_structure"] == "individual",
                "sale_year": res0["meta"]["sale_year"],
                "inv1_share": res0["meta"]["inv1_share"],
                "inv2_share": res0["meta"]["inv2_share"],
                "net_sale_proceeds": res0["portfolio"]["net_sale_proceeds"],
                "deposit_required": deposit_required,
                "released_used": released_used, "cash_used": cash_used,
                "land_value": float(pin.get("land_value", 0)),
                "cap_growth": float(pin.get("capital_growth_rate", 0)),
                "state": pin.get("state", "VIC"),
            })

        # 3. Re-run any asset that received equity-release tranches, so its debt,
        #    interest and net sale proceeds reflect the higher balance. The tranche
        #    is keyed by the asset's LOCAL year (calendar release year - acq + 1).
        for j, inj in injections_by_asset.items():
            a = assets[j]
            local_inj = {int(k - a["acq_year"] + 1): v for k, v in inj.items()}
            pin = {**a["pin"], "amortisation": "monthly", "_balance_injections": local_inj}
            res = PropertyModel(pin).run()
            a["run_pin"] = pin
            a["res"] = res
            a["net_sale_proceeds"] = res["portfolio"]["net_sale_proceeds"]
        return assets


def portfolio_velocity(portfolio_inp):
    """
    The headline smart-money number: how many properties can this investor acquire
    over the horizon, funded by starting cash + growth-driven usable equity
    (recycling), and gated by stressed serviceability. Forward-simulates buying one
    "next standard property" template whenever BOTH equity and serviceability allow.
    Reports the binding constraint each year so the investor sees what stops them.
    """
    pcfg = {**PORTFOLIO_DEFAULTS, **(portfolio_inp.get("portfolio", portfolio_inp) or {})}
    horizon = int(pcfg["horizon_years"])
    growth = float(pcfg["velocity_template_growth"])
    release_lvr = float(pcfg["equity_release_lvr"])
    buffer = float(pcfg["min_release_buffer"])
    rent_growth = float(DEFAULTS["rent_growth_rate"])
    state = pcfg.get("velocity_template_state", DEFAULTS["state"])
    base_price = float(pcfg["velocity_template_price"])
    dep_pct = float(pcfg["velocity_template_deposit_pct"])

    recycling = bool(pcfg["recycling_enabled"])
    cash = float(pcfg["velocity_starting_cash"])
    owned = []          # {buy_year, price, loan, weekly_rent}
    acquisition_years = []
    binding = []
    equity_path = []
    debt_path = []

    for c in range(horizon):
        # Mark-to-market existing holdings.
        total_value = sum(o["price"] * (1 + growth) ** (c - o["buy_year"]) for o in owned)
        total_debt = sum(o["loan"] for o in owned)
        # Usable equity only fundable when recycling is enabled.
        usable = sum(max(0.0, o["price"] * (1 + growth) ** (c - o["buy_year"]) * release_lvr
                         - o["loan"] - buffer) for o in owned) if recycling else 0.0

        # Next property at today's (grown) price.
        price = base_price * (1 + growth) ** c
        deposit_needed = price * dep_pct
        acq_costs = acquisition_costs(price, state, price * (1 - dep_pct),
                                      1 - dep_pct, {"first_home_buyer": False})
        all_in_deposit = deposit_needed + acq_costs["total"]
        new_loan = price * (1 - dep_pct)
        new_rent = float(pcfg["velocity_template_rent"]) * (1 + rent_growth) ** c

        gross_rent = new_rent * 52 + sum(
            o["weekly_rent"] * 52 * (1 + rent_growth) ** (c - o["buy_year"]) for o in owned)
        avg_rate = float(pcfg.get("velocity_template_rate", DEFAULTS["interest_rate"]))
        serv = serviceability_check(total_debt + new_loan, avg_rate, gross_rent, pcfg,
                                    years_elapsed=c)

        liquidity = cash + usable
        can_fund = liquidity >= all_in_deposit
        if can_fund and serv["ok"]:
            # Acquire: spend cash first, then released equity (raises existing debt).
            from_cash = min(cash, all_in_deposit)
            from_equity = all_in_deposit - from_cash
            cash -= from_cash
            # Distribute the released draw across existing loans.
            if from_equity > 0 and usable > 0:
                for o in owned:
                    ue = max(0.0, o["price"] * (1 + growth) ** (c - o["buy_year"]) * release_lvr
                             - o["loan"] - buffer)
                    o["loan"] += from_equity * (ue / usable)
            owned.append({"buy_year": c, "price": price, "loan": new_loan,
                          "weekly_rent": float(pcfg["velocity_template_rent"])})
            acquisition_years.append(c)
            binding.append({"year": c, "action": "acquired", "n": len(owned)})
        else:
            reason = "equity" if not can_fund else "serviceability"
            binding.append({"year": c, "action": "blocked", "constraint": reason})

        equity_path.append(round(total_value - total_debt, 2))
        debt_path.append(round(total_debt, 2))

    return {
        "max_properties": len(owned),
        "acquisition_years": acquisition_years,
        "binding_constraints": binding,
        "equity_path": equity_path,
        "debt_path": debt_path,
        "horizon_years": horizon,
        "template_price": base_price,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  CO-OWNERSHIP / SPLIT OPTIMISER
# ─────────────────────────────────────────────────────────────────────────────

def optimise_split(inp):
    base = {**DEFAULTS, **inp}
    inv1_income = float(base["inv1_other_income"])
    inv2_income = float(base["inv2_other_income"])
    med1, med2 = float(base["inv1_medicare_rate"]), float(base["inv2_medicare_rate"])
    cgtd1, cgtd2 = float(base["inv1_cgt_discount"]), float(base["inv2_cgt_discount"])

    results = []
    best = None
    fifty_tax = None
    for pct in range(5, 100, 5):
        s1 = pct / 100
        s2 = 1 - s1
        test = {**base, "inv1_ownership_pct": s1, "ownership_type": "Tenants in Common",
                "_skip_regime_comparison": True}
        model = PropertyModel(test).run()
        y1 = model["years"][0]
        # ongoing tax: negative of NG saving (cost) summed to sale year
        sale_year = model["meta"]["sale_year"]
        ongoing = -model["investors"][0]["cum_ng_saving"] - model["investors"][1]["cum_ng_saving"]
        cgt = model["cgt"]["inv1"]["cgt_tax"] + model["cgt"]["inv1"]["recapture_tax"] \
            + model["cgt"]["inv2"]["cgt_tax"] + model["cgt"]["inv2"]["recapture_tax"]
        combined_tax = ongoing + cgt
        results.append({"inv1_pct": s1, "combined_cgt": round(cgt, 2),
                        "ongoing_tax": round(ongoing, 2), "combined_tax": round(combined_tax, 2),
                        "after_tax_cg": model["cgt"]["combined"]["after_tax_cg"]})
        if pct == 50:
            fifty_tax = combined_tax
        if best is None or combined_tax < best["combined_tax"]:
            best = {"inv1_pct": s1, "combined_tax": combined_tax, "combined_cgt": cgt}

    if fifty_tax is None:
        # interpolate 50/50
        m = PropertyModel({**base, "inv1_ownership_pct": 0.5,
                           "_skip_regime_comparison": True}).run()
        fifty_tax = -m["investors"][0]["cum_ng_saving"] - m["investors"][1]["cum_ng_saving"] \
            + m["cgt"]["inv1"]["cgt_tax"] + m["cgt"]["inv1"]["recapture_tax"] \
            + m["cgt"]["inv2"]["cgt_tax"] + m["cgt"]["inv2"]["recapture_tax"]

    if fifty_tax - best["combined_tax"] < 1:   # nothing to gain: do not suggest a lopsided split
        best = {"inv1_pct": 0.5, "combined_tax": fifty_tax}
    saving = fifty_tax - best["combined_tax"]
    return {
        "optimal_inv1_pct": best["inv1_pct"],
        "optimal_inv2_pct": round(1 - best["inv1_pct"], 2),
        "tax_saving_vs_50_50": round(saving, 2),
        "curve": results,
        "fifty_fifty_tax": round(fifty_tax, 2),
    }


# ─────────────────────────────────────────────────────────────────────────────
#  SCENARIO ENGINE
# ─────────────────────────────────────────────────────────────────────────────

def run_scenario(base_inputs, scenario_name):
    sc = SCENARIOS.get(scenario_name, {})
    inp = {**DEFAULTS, **base_inputs}
    if sc:
        inp = {**inp,
               "capital_growth_rate": sc["cap_growth"],
               "rent_growth_rate": sc["rent_growth"],
               "interest_rate": sc["interest_rate"],
               "occupancy_rate": 1 - sc["vacancy"],
               "inflation_rate": sc["inflation"],
               "repairs_maintenance": float(inp["repairs_maintenance"]) * sc["repairs_factor"]}
    return PropertyModel({**inp, "_skip_regime_comparison": True}).run()


def all_scenarios(base_inputs):
    out = {}
    for name in ["bear", "base", "bull", "rate_spike"]:
        m = run_scenario(base_inputs, name)
        sale_year = m["meta"]["sale_year"]
        out[name] = {
            "assumptions": SCENARIOS[name],
            "kpis": m["kpis"],
            "wealth_curve": [y["equity"] + y["cum_atcf"] for y in m["years"]],
            "sale_year": sale_year,
        }
    return out


# ─────────────────────────────────────────────────────────────────────────────
#  STRESS TESTS
# ─────────────────────────────────────────────────────────────────────────────

def _apply_stress_overrides(inp, overrides):
    """Apply override kinds (rel/mul/abs) and pull out the one-off value haircut."""
    out = dict(inp)
    value_shock = 0.0
    for k, (kind, v) in overrides.items():
        if k == "value_shock":
            value_shock = v
            continue
        cur = float(out.get(k, 0))
        out[k] = cur + v if kind == "rel" else cur * v if kind == "mul" else v
    return out, value_shock


def run_stress(base_inputs, name):
    """Re-run the model under a named shock and grade survival (pass/fail)."""
    spec = STRESS_TESTS[name]
    inp, value_shock = _apply_stress_overrides({**DEFAULTS, **base_inputs}, spec["overrides"])
    m = PropertyModel({**inp, "_skip_regime_comparison": True}).run()
    years = m["years"]
    sale_year = m["meta"]["sale_year"]
    # One-off value haircut applied to equity for the survival check.
    shocked_equity = [years[i]["equity"] + years[i]["property_value"] * value_shock
                      for i in range(sale_year)]
    y1 = years[0]
    weekly = y1["after_tax_cf"] / 52
    # Survival: the out-of-pocket holding cost stays sustainable (a geared IP naturally
    # has interest > rent, so a rent-coverage ratio is not the right test here).
    serviceability_holds = weekly >= -1000
    equity_stays_positive = all(e > 0 for e in shocked_equity)
    passed = serviceability_holds and equity_stays_positive
    return {
        "label": spec["label"],
        "criteria": {
            "serviceability_holds": serviceability_holds,
            "equity_stays_positive": equity_stays_positive,
            "weekly_holding_cost": round(weekly, 2),
            "min_equity": round(min(shocked_equity), 2),
        },
        "pass": passed,
        "kpis": {"irr": m["kpis"].get("irr"), "weekly_holding_cost": round(weekly, 2),
                 "after_tax_cg": m["cgt"]["combined"]["after_tax_cg"]},
    }


def all_stress_tests(base_inputs):
    return {name: run_stress(base_inputs, name) for name in STRESS_TESTS}


# ─────────────────────────────────────────────────────────────────────────────
#  BUY VS RENT (rentvesting)
# ─────────────────────────────────────────────────────────────────────────────

def buy_vs_rent(inp):
    """
    Rentvesting comparison: buy this investment property vs rent where you live and put
    the same money in the index. Rent-to-live is the same in both worlds (it cancels),
    so the honest comparison is property wealth vs investing the deposit PLUS every
    dollar you'd otherwise tip in to hold the property, at the benchmark return.
    Buy wealth = property equity + banked cashflow (+ after-tax gain at sale).
    Reports the crossover year (when buying overtakes investing) and the verdict.
    """
    full = {**DEFAULTS, **inp}
    m = PropertyModel({**full, "_skip_regime_comparison": True}).run()
    sale_year = m["meta"]["sale_year"]
    years = m["years"]
    bench = float(full.get("benchmark_return", 0.075))

    invest_curve = m["returns"]["invest_curve"]   # after tax, same rules as the property
    buy_curve = [round(y["equity"] + y["cum_atcf"], 2) for y in years[:sale_year]]   # paper wealth
    # final year realized: net sale proceeds (after loan, selling costs and CGT) + banked CF
    buy_curve[-1] = round(m["portfolio"]["net_sale_proceeds"] + years[sale_year - 1]["cum_atcf"], 2)

    crossover = next((i + 1 for i in range(sale_year) if buy_curve[i] > invest_curve[i]), None)
    verdict = "Buying" if buy_curve[-1] > invest_curve[-1] else "Rentvesting (index)"
    return {
        "buy_curve": buy_curve, "rent_curve": invest_curve,
        "buy_terminal": buy_curve[-1], "rent_terminal": invest_curve[-1],
        "crossover_year": crossover, "verdict": verdict,
        "sale_year": sale_year, "benchmark_return": bench,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  CORRELATED PORTFOLIO MONTE CARLO
# ─────────────────────────────────────────────────────────────────────────────

def portfolio_monte_carlo(body, n=300):
    """
    Monte Carlo on the whole portfolio with CORRELATED macro draws: every property
    shares the same interest-rate and growth shock each simulation (not independent),
    which is how a real portfolio behaves. Seeded for determinism. Outputs the
    portfolio final-wealth and IRR distributions plus probability of loss.
    """
    props = body.get("properties", []) or []
    pcfg = body.get("portfolio", {}) or {}
    if not props:
        return {"error": "No properties supplied"}
    base = PortfolioModel(body).run()
    base_cash = base["kpis"]["total_cash_invested"]
    rng = np.random.default_rng(7)

    wealth, irrs = [], []
    for _ in range(n):
        ig = rng.normal(0, 0.01)
        gg = rng.normal(0, 0.02)
        sim_props = []
        for p in props:
            merged = {**DEFAULTS, **p}
            q = dict(p)
            q["interest_rate"] = max(0.01, float(merged["interest_rate"]) + ig)
            q["capital_growth_rate"] = float(merged["capital_growth_rate"]) + gg
            sim_props.append(q)
        m = PortfolioModel({"properties": sim_props, "portfolio": pcfg}).run()
        wealth.append(m["kpis"]["final_portfolio_wealth"])
        irrs.append(m["kpis"]["portfolio_irr_levered"] or 0.0)

    w = np.array(wealth)
    ir = np.array(irrs)
    return {
        "n": n,
        "wealth": {"p10": round(float(np.percentile(w, 10)), 0),
                   "p50": round(float(np.percentile(w, 50)), 0),
                   "p90": round(float(np.percentile(w, 90)), 0),
                   "mean": round(float(w.mean()), 0)},
        "irr": {"p10": round(float(np.percentile(ir, 10)), 4),
                "p50": round(float(np.percentile(ir, 50)), 4),
                "p90": round(float(np.percentile(ir, 90)), 4)},
        "prob_loss": round(float((w < base_cash).mean()), 4),
        "total_cash_invested": round(base_cash, 2),
        "samples": [round(float(x), 0) for x in w],
    }


# ─────────────────────────────────────────────────────────────────────────────
#  MONTE CARLO
# ─────────────────────────────────────────────────────────────────────────────

def monte_carlo(base_inputs, n=1000):
    base = {**DEFAULTS, **base_inputs}
    rng = np.random.default_rng(42)
    cap_mu = float(base["capital_growth_rate"])
    rent_mu = float(base["rent_growth_rate"])
    int_mu = float(base["interest_rate"])
    results = []
    for _ in range(n):
        cg = float(np.clip(rng.normal(cap_mu, 0.02), cap_mu - 0.06, cap_mu + 0.06))
        rg = rng.normal(rent_mu, 0.015)
        ir = max(0.01, rng.normal(int_mu, 0.01))
        vac = rng.uniform(0.02, 0.12)
        inp = {**base, "capital_growth_rate": cg, "rent_growth_rate": rg,
               "interest_rate": ir, "occupancy_rate": 1 - vac,
               "_skip_regime_comparison": True}
        m = PropertyModel(inp).run()
        results.append(m["cgt"]["combined"]["after_tax_cg"])
    arr = np.array(results)
    return {
        "samples": [round(float(x), 0) for x in arr],
        "p10": round(float(np.percentile(arr, 10)), 0),
        "p50": round(float(np.percentile(arr, 50)), 0),
        "p90": round(float(np.percentile(arr, 90)), 0),
        "mean": round(float(arr.mean()), 0),
        "min": round(float(arr.min()), 0),
        "max": round(float(arr.max()), 0),
    }


# ─────────────────────────────────────────────────────────────────────────────
#  SENSITIVITY
# ─────────────────────────────────────────────────────────────────────────────

def _metric(model, metric, base):
    if metric == "after_tax_cg":
        return model["cgt"]["combined"]["after_tax_cg"]
    if metric == "yr1_atcf":
        return model["years"][0]["after_tax_cf"]
    if metric == "yr1_atcf_weekly":
        return model["years"][0]["after_tax_cf"] / 52
    if metric == "holding_cost_weekly":
        return model["years"][0]["after_tax_cf"] / 52
    if metric == "combined_cgt":
        return model["cgt"]["inv1"]["cgt_tax"] + model["cgt"]["inv1"]["recapture_tax"] \
            + model["cgt"]["inv2"]["cgt_tax"] + model["cgt"]["inv2"]["recapture_tax"]
    if metric == "irr":
        return (model["kpis"]["irr"] or 0) * 100
    return 0


def sensitivity_table(base_inputs, table_id):
    base = {**DEFAULTS, **base_inputs}
    tables = {
        1: {"v1": ("capital_growth_rate", [0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09]),
            "v2": ("interest_rate", [0.04, 0.05, 0.06, 0.065, 0.07, 0.08, 0.09]),
            "metric": "irr", "title": f"{int(base['target_sale_year'])}-Year IRR (%)"},
        2: {"v1": ("weekly_rent", [350, 450, 550, 600, 650, 700, 800]),
            "v2": ("interest_rate", [0.04, 0.05, 0.06, 0.065, 0.07, 0.08, 0.09]),
            "metric": "yr1_atcf_weekly", "title": "Yr1 Weekly After-Tax Cashflow"},
        3: {"v1": ("deposit_pct", [0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40]),
            "v2": ("interest_rate", [0.04, 0.05, 0.06, 0.065, 0.07, 0.08, 0.09]),
            "metric": "holding_cost_weekly", "title": "Yr1 Weekly Holding Cost"},
        4: {"v1": ("inv1_ownership_pct", [0.10, 0.25, 0.40, 0.50, 0.60, 0.75, 0.90]),
            "v2": ("target_sale_year", [5, 10, 15, 20, 25, 30]),
            "metric": "combined_cgt", "title": "Combined CGT Payable"},
    }
    cfg = tables[table_id]
    v1n, v1vals = cfg["v1"]
    v2n, v2vals = cfg["v2"]
    matrix = []
    for a in v1vals:
        row = []
        for b in v2vals:
            inp = {**base, v1n: a, v2n: b, "_skip_regime_comparison": True}
            m = PropertyModel(inp).run()
            row.append(round(_metric(m, cfg["metric"], base), 2))
        matrix.append(row)
    return {"title": cfg["title"], "v1_name": v1n, "v1_values": v1vals,
            "v2_name": v2n, "v2_values": v2vals, "matrix": matrix,
            "v1_current": base.get(v1n), "v2_current": base.get(v2n)}


# ─────────────────────────────────────────────────────────────────────────────
#  FLASK APP
# ─────────────────────────────────────────────────────────────────────────────

app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 86_400   # let browsers keep scripts, font and logos for a day

# Public hosting mode (set PUBLIC_MODE=1 on the host): server-side scenario storage is
# disabled (shared disk = other people's income data) and the frontend switches to
# browser localStorage instead.
PUBLIC_MODE = os.environ.get("PUBLIC_MODE") == "1"


def validate_inputs(inp):
    """
    API-boundary validation of user-supplied inputs against the VALIDATION table,
    plus cross-field rules. Returns a list of error strings (empty = valid).
    Only keys actually present are checked, and only at the boundary — internal
    engine calls (Monte Carlo draws, stress overrides) stay permissive.
    """
    errors = []

    def human(key):
        return key.replace("inv1_", "investor 1 ").replace("inv2_", "investor 2 ").replace("_", " ")

    for key, rule in VALIDATION.items():
        if key not in inp or inp[key] in (None, ""):
            continue
        try:
            v = float(inp[key])
        except (TypeError, ValueError):
            errors.append({"key": key, "msg": f"{human(key)} must be a number"})
            continue
        if not (rule["min"] <= v <= rule["max"]):
            lo, hi = rule["min"], rule["max"]
            fmt = ((lambda x: f"{x*100:g}%") if rule.get("type") == "pct"
                   else (lambda x: f"{x:.0f}") if rule.get("type") == "year"
                   else (lambda x: f"{x:,.0f}" if abs(x) >= 1000 else f"{x:g}"))
            errors.append({"key": key, "msg": f"{human(key)} must be between {fmt(lo)} and {fmt(hi)}"})

    def num(key, default=0):
        try:
            return float(inp.get(key, default))
        except (TypeError, ValueError):
            return default

    # Cross-field rules
    if "io_period_years" in inp or "loan_term_years" in inp:
        if inp.get("loan_type", DEFAULTS["loan_type"]) == "Interest Only" and \
                num("io_period_years", DEFAULTS["io_period_years"]) >= num("loan_term_years", DEFAULTS["loan_term_years"]):
            errors.append({"key": "io_period_years",
                           "msg": "interest-only period must be shorter than the loan term"})
    if "fixed_rate_years" in inp and num("fixed_rate_years") > num("loan_term_years", DEFAULTS["loan_term_years"]):
        errors.append({"key": "fixed_rate_years", "msg": "fixed period cannot exceed the loan term"})
    if "target_sale_year" in inp and "hold_period_years" in inp \
            and num("target_sale_year") > 30:
        errors.append({"key": "target_sale_year", "msg": "sale year must be within the 30-year projection"})
    return errors


def _validation_error(errors):
    return jsonify({"error": "Invalid input — " + "; ".join(e["msg"] for e in errors[:5]),
                    "fields": errors}), 200


# Guards for the CPU-heavy simulation endpoints (public site):
#  1. a GLOBAL concurrency cap — only one simulation at a time, server-wide
#     (per-IP identity proved unreliable behind proxies/dual-stack in live testing);
#  2. a per-IP minimum interval as a second layer.
_sim_slots = threading.BoundedSemaphore(1)
_last_sim = {}
_sim_lock = threading.Lock()
SIM_MIN_INTERVAL = 3.0   # seconds between simulation runs per IP


def _sim_throttled():
    ip = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
          or request.remote_addr or "?")
    now = time.time()
    # Atomic check-and-set: without the lock, two simultaneous requests both read
    # the old timestamp before either writes, and both slip through (verified live).
    with _sim_lock:
        if now - _last_sim.get(ip, 0) < SIM_MIN_INTERVAL:
            return True
        _last_sim[ip] = now
        if len(_last_sim) > 5000:   # bound memory
            _last_sim.clear()
    return False


# ─────────────────────────────────────────────────────────────────────────────
#  SAVED SCENARIOS (named input sets persisted to disk)
# ─────────────────────────────────────────────────────────────────────────────

SCENARIO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scenarios")


def _scenario_path(name):
    """Sanitise a user-supplied scenario name into a safe filename."""
    safe = "".join(ch for ch in str(name) if ch.isalnum() or ch in " -_").strip()[:60]
    return (safe, os.path.join(SCENARIO_DIR, safe + ".json")) if safe else (None, None)


def _public_mode_block():
    return jsonify({"error": "Saving to the server is disabled on the public site — "
                             "scenarios are stored privately in your browser instead."}), 200


@app.route("/api/scenarios", methods=["GET"])
def api_scenarios_list():
    if PUBLIC_MODE:
        return jsonify({"scenarios": [], "public_mode": True})
    os.makedirs(SCENARIO_DIR, exist_ok=True)
    out = []
    for f in sorted(os.listdir(SCENARIO_DIR)):
        if f.endswith(".json"):
            mtime = os.path.getmtime(os.path.join(SCENARIO_DIR, f))
            out.append({"name": f[:-5],
                        "saved_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))})
    return jsonify({"scenarios": out})


@app.route("/api/scenarios", methods=["POST"])
def api_scenarios_save():
    if PUBLIC_MODE:
        return _public_mode_block()
    try:
        body = request.get_json(force=True) or {}
        inputs = body.get("inputs") or {}
        errs = validate_inputs(inputs)
        if errs:
            return _validation_error(errs)
        safe, path = _scenario_path(body.get("name", ""))
        if not safe:
            return jsonify({"error": "Please provide a scenario name"}), 200
        os.makedirs(SCENARIO_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(inputs, f, indent=1)
        return jsonify({"saved": safe})
    except Exception as e:
        return jsonify({"error": f"Save failed: {e}"}), 200


@app.route("/api/scenarios/<name>", methods=["GET", "DELETE"])
def api_scenario_item(name):
    if PUBLIC_MODE:
        return _public_mode_block()
    safe, path = _scenario_path(name)
    if not safe or not os.path.isfile(path):
        return jsonify({"error": "Scenario not found"}), 200
    if request.method == "DELETE":
        os.remove(path)
        return jsonify({"deleted": safe})
    with open(path, encoding="utf-8") as f:
        return jsonify({"name": safe, "inputs": json.load(f)})


# ─────────────────────────────────────────────────────────────────────────────
#  CALCULATOR DISPATCH  (/?calc=<name>)
# ─────────────────────────────────────────────────────────────────────────────
# The Property Model lives at "/". Sibling calculators are selected with the
# ?calc= query parameter so the whole suite shares one host and one embed
# pattern. Retired names 301 to their replacement (browsers cache 301s, so a
# retired name must never be reused for something else).
CALCULATORS = {"repayment-model": "repayment_model.html"}
CALC_ALIASES = {"repayments": "repayment-model"}


@app.route("/")
def index():
    calc = request.args.get("calc")
    if not calc:
        return render_template("index.html")
    if calc in CALC_ALIASES:
        args = request.args.to_dict(flat=False)
        args["calc"] = [CALC_ALIASES[calc]]
        return redirect(url_for("index", **args), code=301)
    template = CALCULATORS.get(calc)
    if not template:
        abort(404)
    return render_template(template, embed=request.args.get("embed") == "1", public_mode=PUBLIC_MODE)


@app.route("/api/repayment/defaults")
def api_repayment_defaults():
    return jsonify({"defaults": rme.RM_DEFAULTS, "validation": rme.RM_VALIDATION, "enums": rme.ENUMS,
                    "stress_bps": rme.STRESS_BPS, "public_mode": PUBLIC_MODE})


@app.route("/api/repayment/calculate", methods=["POST"])
def api_repayment_calculate():
    try:
        inp = request.get_json(force=True) or {}
        include_periods = bool(inp.pop("include_periods", False))
        errs = rme.validate_inputs(inp)
        if errs:
            return _validation_error(errs)
        return jsonify(rme.calculate(inp, include_periods=include_periods))
    except rme.RepaymentInputError as e:
        return _validation_error(e.fields)
    except Exception as e:
        return jsonify({"error": f"Calculation error: {e}"}), 200


@app.route("/api/repayment/export_pdf", methods=["POST"])
def api_repayment_export_pdf():
    """Client-ready PDF report. ``prepared_for`` is an optional cover name: used once, never stored."""
    try:
        inp = request.get_json(force=True) or {}
        prepared_for = rpdf.clean_prepared_for(inp.pop("prepared_for", ""))
        inp.pop("include_periods", None)
        errs = rme.validate_inputs(inp)
        if errs:
            return _validation_error(errs)
        result = rme.calculate(inp, include_periods=False)
        pdf = rpdf.build_repayment_pdf(inp, result, prepared_for)
        from io import BytesIO
        return send_file(BytesIO(pdf), as_attachment=True, download_name="repayment-report.pdf",
                         mimetype="application/pdf")
    except rme.RepaymentInputError as e:
        return _validation_error(e.fields)
    except Exception as e:
        return jsonify({"error": f"Report error: {e}"}), 200


@app.route("/api/defaults")
def api_defaults():
    return jsonify({"defaults": current_defaults(), "validation": VALIDATION, "scenarios": SCENARIOS,
                    "stress_tests": {k: v["label"] for k, v in STRESS_TESTS.items()},
                    "public_mode": PUBLIC_MODE})


@app.route("/api/portfolio_defaults")
def api_portfolio_defaults():
    defaults = current_defaults()
    starter = {**defaults, "label": "Property 1",
               "acquisition_year": defaults["year_of_purchase"], "deposit_source": "cash"}
    return jsonify({"portfolio_defaults": PORTFOLIO_DEFAULTS, "starter_property": starter})


@app.route("/api/portfolio", methods=["POST"])
def api_portfolio():
    try:
        body = request.get_json(force=True) or {}
        for i, p in enumerate(body.get("properties", []) or []):
            errs = validate_inputs(p)
            if errs:
                return _validation_error([{"key": e["key"], "msg": f"property {i + 1} — {e['msg']}"}
                                          for e in errs])
        return jsonify(PortfolioModel(body).run())
    except Exception as e:
        return jsonify({"error": f"Portfolio error: {e}"}), 200


@app.route("/api/velocity", methods=["POST"])
def api_velocity():
    try:
        body = request.get_json(force=True) or {}
        return jsonify(portfolio_velocity(body))
    except Exception as e:
        return jsonify({"error": f"Velocity error: {e}"}), 200


@app.route("/api/stress", methods=["POST"])
def api_stress():
    try:
        body = request.get_json(force=True) or {}
        base = body.get("base_inputs", body)
        errs = validate_inputs(base)
        if errs:
            return _validation_error(errs)
        return jsonify(all_stress_tests(base))
    except Exception as e:
        return jsonify({"error": f"Stress error: {e}"}), 200


@app.route("/api/buy_vs_rent", methods=["POST"])
def api_buy_vs_rent():
    try:
        body = request.get_json(force=True) or {}
        base = body.get("base_inputs", body)
        errs = validate_inputs(base)
        if errs:
            return _validation_error(errs)
        return jsonify(buy_vs_rent(base))
    except Exception as e:
        return jsonify({"error": f"Buy-vs-rent error: {e}"}), 200


@app.route("/api/portfolio_montecarlo", methods=["POST"])
def api_portfolio_montecarlo():
    try:
        body = request.get_json(force=True) or {}
        for i, p in enumerate(body.get("properties", []) or []):
            errs = validate_inputs(p)
            if errs:
                return _validation_error([{"key": e["key"], "msg": f"property {i + 1} — {e['msg']}"}
                                          for e in errs])
        if not _sim_slots.acquire(blocking=False):
            return jsonify({"error": "A simulation is already running — try again in a few seconds."}), 200
        try:
            if _sim_throttled():
                return jsonify({"error": "A simulation just ran — try again in a few seconds."}), 200
            n = min(int(body.get("n", 300)), 300)
            return jsonify(portfolio_monte_carlo(body, n))
        finally:
            _sim_slots.release()
    except Exception as e:
        return jsonify({"error": f"Portfolio MC error: {e}"}), 200


@app.route("/api/calculate", methods=["POST"])
def api_calculate():
    try:
        inp = request.get_json(force=True) or {}
        errs = validate_inputs(inp)
        if errs:
            return _validation_error(errs)
        result = PropertyModel(inp).run()
        return jsonify(result)
    except ZeroDivisionError:
        return jsonify({"error": "Division by zero — check deposit % and inputs."}), 200
    except Exception as e:
        return jsonify({"error": f"Calculation error: {e}"}), 200


@app.route("/api/scenario", methods=["POST"])
def api_scenario():
    try:
        body = request.get_json(force=True) or {}
        base = body.get("base_inputs", body)
        errs = validate_inputs(base)
        if errs:
            return _validation_error(errs)
        return jsonify(all_scenarios(base))
    except Exception as e:
        return jsonify({"error": str(e)}), 200


@app.route("/api/montecarlo", methods=["POST"])
def api_montecarlo():
    try:
        body = request.get_json(force=True) or {}
        base = body.get("base_inputs", body)
        errs = validate_inputs(base)
        if errs:
            return _validation_error(errs)
        if not _sim_slots.acquire(blocking=False):
            return jsonify({"error": "A simulation is already running — try again in a few seconds."}), 200
        try:
            if _sim_throttled():
                return jsonify({"error": "A simulation just ran — try again in a few seconds."}), 200
            n = min(int(body.get("n", 1000)), 1000)
            return jsonify(monte_carlo(base, n))
        finally:
            _sim_slots.release()
    except Exception as e:
        return jsonify({"error": str(e)}), 200


@app.route("/api/sensitivity", methods=["POST"])
def api_sensitivity():
    try:
        body = request.get_json(force=True) or {}
        base = body.get("base_inputs", body)
        errs = validate_inputs(base)
        if errs:
            return _validation_error(errs)
        table_id = int(body.get("table_id", 1))
        return jsonify(sensitivity_table(base, table_id))
    except Exception as e:
        return jsonify({"error": str(e)}), 200


@app.route("/api/optimise_split", methods=["POST"])
def api_optimise():
    try:
        inp = request.get_json(force=True) or {}
        errs = validate_inputs(inp)
        if errs:
            return _validation_error(errs)
        return jsonify(optimise_split(inp))
    except Exception as e:
        return jsonify({"error": str(e)}), 200


@app.route("/api/export_pdf", methods=["POST"])
def api_export_pdf():
    try:
        inp = request.get_json(force=True) or {}
        errs = validate_inputs(inp)
        if errs:
            return _validation_error(errs)
        result = PropertyModel(inp).run()
        from io import BytesIO
        return send_file(BytesIO(build_pdf(inp, result)), as_attachment=True,
                         download_name="property_report.pdf", mimetype="application/pdf")
    except Exception as e:
        return jsonify({"error": str(e)}), 200


@app.route("/api/export_xlsx", methods=["POST"])
def api_export_xlsx():
    try:
        inp = request.get_json(force=True) or {}
        errs = validate_inputs(inp)
        if errs:
            return _validation_error(errs)
        result = PropertyModel(inp).run()
        buf = build_xlsx(inp, result)
        return send_file(buf, as_attachment=True, download_name="property_model.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except Exception as e:
        return jsonify({"error": str(e)}), 200


def build_xlsx(inp, result):
    """Excel workbook: Inputs / 30-yr Cashflow / Tax Schedule / CGT Worksheet."""
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="262626")

    def style_header(ws, ncols):
        for c in range(1, ncols + 1):
            cell = ws.cell(row=1, column=c)
            cell.font = head_font
            cell.fill = head_fill
        for c in range(1, ncols + 1):
            ws.column_dimensions[get_column_letter(c)].width = 16

    # Inputs
    ws = wb.active
    ws.title = "Inputs"
    ws.append(["Input", "Value"])
    full = {**DEFAULTS, **inp}
    for k in sorted(full):
        if not k.startswith("_"):
            v = full[k]
            ws.append([k, v if isinstance(v, (int, float, str, bool)) else json.dumps(v)])
    style_header(ws, 2)
    ws.column_dimensions["A"].width = 28

    # 30-year cashflow
    ws = wb.create_sheet("Cashflow")
    cols = ["year", "calendar_year", "effective_rental", "cash_expenses", "noi", "cap_rate",
            "interest", "dscr", "depreciation", "borrowing_cost", "net_taxable", "ng_saving",
            "pre_tax_cf", "after_tax_cf", "cum_atcf", "property_value", "loan_balance",
            "equity", "lvr", "usable_equity"]
    ws.append(cols)
    for y in result["years"]:
        ws.append([y.get(c) for c in cols])
    style_header(ws, len(cols))

    # Tax schedule (both investors)
    ws = wb.create_sheet("Tax Schedule")
    tcols = ["investor", "year", "fy_label", "taxable_income", "tax", "medicare", "surcharge",
             "help", "div293", "effective_rate", "marginal_rate", "tax_without", "tax_with",
             "gearing_benefit", "quarantined"]
    ws.append(tcols)
    for key in ("inv1", "inv2"):
        for row in (result.get("tax_schedule") or {}).get(key, []):
            ws.append([key] + [row.get(c) for c in tcols[1:]])
    style_header(ws, len(tcols))

    # CGT worksheet
    ws = wb.create_sheet("CGT Worksheet")
    w = result.get("cgt_worksheet") or {}
    ws.append(["Line", "Amount"])
    ws.append(["Regime", w.get("regime_label", "")])
    for line in w.get("lines", []):
        ws.append([line["label"], line["amount"]])
    style_header(ws, 2)
    ws.column_dimensions["A"].width = 44

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def build_pdf(inp, result):
    """
    Buyers-agent-quality PDF report: full-bleed cover, executive summary with
    verdict callout and stat tiles, styled charts (wealth line, year-1 money
    flow, Monte Carlo histogram), open-style tables, tax & CGT analysis and a
    risk page. Brand identity (navy/gold) on surfaces; validated data palette
    (blue/aqua/yellow) on chart marks with direct labels. Returns bytes.
    """
    from xml.sax.saxutils import escape
    from io import BytesIO
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT, TA_CENTER
    from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                    TableStyle, PageBreak, HRFlowable, KeepTogether)
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.graphics.shapes import Drawing, Line, String, Rect, PolyLine
    from reportlab.graphics.charts.lineplots import LinePlot
    from reportlab.graphics.charts.barcharts import HorizontalBarChart, VerticalBarChart
    from reportlab.lib.utils import ImageReader

    # ── Stride Loans identity (Carbon/Platinum/French Blue; no gold — brand rule).
    # Legacy names kept: NAVY = Carbon Black surfaces, GOLD = Stride blue accent.
    NAVY = colors.HexColor("#262626")
    NAVY_SOFT = colors.HexColor("#0D0D0D")
    GOLD = colors.HexColor("#4A7DE0")
    IVORY = colors.HexColor("#EDEDED")
    PAPER = colors.HexColor("#FCFCFC")
    INK = colors.HexColor("#262626")
    INK2 = colors.HexColor("#5E5E5E")
    HAIR = colors.HexColor("#DDDDDD")
    BLUE = colors.HexColor("#214083")
    # validated Stride categorical data palette (blue → paprika → violet → sea green)
    D_BLUE = colors.HexColor("#2F62C4")
    D_AQUA = colors.HexColor("#079247")
    D_YELLOW = colors.HexColor("#DC5C26")
    GOOD = colors.HexColor("#008300")
    BAD = colors.HexColor("#e34948")

    W, H = A4
    ss = getSampleStyleSheet()

    def PS(name, **kw):
        return ParagraphStyle(name, parent=ss["Normal"], **kw)

    st = {
        "kicker": PS("kick", fontName="Helvetica-Bold", fontSize=8, leading=10,
                     textColor=GOLD, spaceAfter=2),
        "h1": PS("h1", fontName="Helvetica-Bold", fontSize=17, leading=21,
                 textColor=NAVY, spaceAfter=1),
        "h2": PS("h2", fontName="Helvetica-Bold", fontSize=10.5, leading=13,
                 textColor=NAVY, spaceBefore=10, spaceAfter=3),
        "body": PS("body", fontSize=8.6, leading=12, textColor=INK, spaceAfter=4),
        "note": PS("note", fontSize=7.4, leading=10, textColor=INK2),
        "tile_l": PS("tl", fontName="Helvetica-Bold", fontSize=6.4, leading=8,
                     textColor=INK2),
        "tile_v": PS("tv", fontName="Helvetica-Bold", fontSize=14.5, leading=17,
                     textColor=NAVY),
        "tile_s": PS("tsub", fontSize=6.8, leading=8.6, textColor=INK2),
        "th": PS("th", fontName="Helvetica-Bold", fontSize=7.2, leading=9,
                 textColor=colors.white),
        "td": PS("td", fontSize=7.2, leading=9.2, textColor=INK),
        "tdr": PS("tdr", fontSize=7.2, leading=9.2, textColor=INK, alignment=TA_RIGHT),
        "tdb": PS("tdb", fontName="Helvetica-Bold", fontSize=7.2, leading=9.2,
                  textColor=NAVY, alignment=TA_RIGHT),
        "callout_h": PS("ch", fontName="Helvetica-Bold", fontSize=12.5, leading=16,
                        textColor=colors.white),
        "callout_b": PS("cb", fontSize=8.4, leading=11.5,
                        textColor=colors.HexColor("#C9D4E0")),
        "chip": PS("chip", fontName="Helvetica-Bold", fontSize=7.6, leading=9.5,
                   textColor=colors.white, alignment=TA_CENTER),
    }

    def money(v):
        if v is None:
            return "-"
        return f"-${abs(v):,.0f}" if v < 0 else f"${v:,.0f}"

    def pct(v, d=1):
        return f"{v * 100:.{d}f}%" if v is not None else "-"

    def kilo(v):
        a = abs(v)
        s = "-" if v < 0 else ""
        if a >= 1_000_000:
            return f"{s}${a/1_000_000:.2f}m"
        if a >= 1_000:
            return f"{s}${a/1_000:.0f}k"
        return f"{s}${a:.0f}"

    def section(title, kicker):
        return [Paragraph(kicker.upper(), st["kicker"]),
                Paragraph(title, st["h1"]),
                HRFlowable(width="100%", thickness=1.6, color=GOLD, spaceBefore=3,
                           spaceAfter=9)]

    def open_table(header, rows, widths, aligns=None):
        """Premium 'open' table: navy header band, horizontal hairlines only."""
        aligns = aligns or (["L"] + ["R"] * (len(header) - 1))
        data = [[Paragraph(str(h), st["th"]) for h in header]]
        for r in rows:
            cells = []
            for j, c in enumerate(r):
                stl = st["tdr"] if aligns[j] == "R" else st["td"]
                cells.append(Paragraph(str(c), stl))
            data.append(cells)
        t = Table(data, colWidths=widths, repeatRows=1)
        style = [
            ("BACKGROUND", (0, 0), (-1, 0), NAVY),
            ("LINEBELOW", (0, 0), (-1, 0), 1.1, GOLD),
            ("LINEBELOW", (0, 1), (-1, -2), 0.4, HAIR),
            ("LINEBELOW", (0, -1), (-1, -1), 0.8, NAVY),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, PAPER]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ]
        t.setStyle(TableStyle(style))
        return t

    def stat_tiles(items, per_row=4, width=17.4 * cm):
        """Grid of stat tiles: uppercase label, hero number, sub-line."""
        rows, row = [], []
        for label, value, sub in items:
            cell = Table([[Paragraph(label.upper(), st["tile_l"])],
                          [Paragraph(value, st["tile_v"])],
                          [Paragraph(sub, st["tile_s"])]],
                         colWidths=[width / per_row - 0.25 * cm])
            cell.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), IVORY),
                ("LINEABOVE", (0, 0), (-1, 0), 1.6, GOLD),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (0, 0), 5),
                ("TOPPADDING", (0, 1), (0, -1), 1),
                ("BOTTOMPADDING", (0, -1), (0, -1), 6),
            ]))
            row.append(cell)
            if len(row) == per_row:
                rows.append(row)
                row = []
        if row:
            row += [""] * (per_row - len(row))
            rows.append(row)
        g = Table(rows, colWidths=[width / per_row] * per_row)
        g.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2.5),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        return g

    def callout(headline, sub):
        t = Table([[Paragraph(headline, st["callout_h"])],
                   [Paragraph(sub, st["callout_b"])]], colWidths=[17.4 * cm])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), NAVY),
            ("LINEBELOW", (0, -1), (-1, -1), 2, GOLD),
            ("LEFTPADDING", (0, 0), (-1, -1), 14),
            ("RIGHTPADDING", (0, 0), (-1, -1), 14),
            ("TOPPADDING", (0, 0), (0, 0), 10),
            ("BOTTOMPADDING", (0, -1), (0, -1), 10),
        ]))
        return t

    # ── data ──
    full = {**DEFAULTS, **inp}
    k = result["kpis"]
    R = result.get("returns", {})
    td = result.get("tax_detail", {})
    years = result["years"]
    sale_year = result["meta"]["sale_year"]
    stress = all_stress_tests(inp)
    bvr = buy_vs_rent(inp)
    mc = monte_carlo(inp, 400)
    prepared = time.strftime("%d %B %Y")

    # ── cover + page furniture (canvas-painted) ──
    _BRAND_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "brand")

    def paint_cover(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(NAVY_SOFT)                     # near-black #0d0d0d
        canvas.rect(0, 0, W, H, stroke=0, fill=1)
        canvas.setFillColor(colors.HexColor("#161616"))
        canvas.rect(0, 0, W, 8.4 * cm, stroke=0, fill=1)
        canvas.setFillColor(BLUE)                          # French Blue brand band
        canvas.rect(0, H - 0.55 * cm, W, 0.55 * cm, stroke=0, fill=1)
        try:                                               # Stride lockup, top-right
            lock = ImageReader(os.path.join(_BRAND_DIR, "lockup-white.png"))
            lw, lh = lock.getSize()
            dw = 3.1 * cm
            canvas.drawImage(lock, W - 2.2 * cm - dw, H - 3.4 * cm,
                             width=dw, height=dw * lh / lw, mask="auto")
        except Exception:
            pass
        canvas.setStrokeColor(GOLD)
        canvas.setLineWidth(2)
        canvas.line(2.2 * cm, H - 4.6 * cm, 6.2 * cm, H - 4.6 * cm)
        canvas.setFillColor(GOLD)
        canvas.setFont("Helvetica-Bold", 10)
        canvas.drawString(2.2 * cm, H - 4.2 * cm, "P R O P E R T Y   I N V E S T M E N T   A N A L Y S I S")
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 26)
        addr = full["property_address"]
        line1, line2 = (addr, "") if len(addr) <= 34 else (addr[:addr.rfind(",", 0, 40)],
                                                           addr[addr.rfind(",", 0, 40) + 1:].strip())
        canvas.drawString(2.2 * cm, H - 6.1 * cm, line1)
        if line2:
            canvas.drawString(2.2 * cm, H - 7.1 * cm, line2)
        canvas.setFont("Helvetica", 10.5)
        canvas.setFillColor(colors.HexColor("#AFBCCB"))
        y0 = H - (8.2 if line2 else 7.3) * cm
        canvas.drawString(2.2 * cm, y0, f"Prepared for {full['inv1_name']} & {full['inv2_name']}")
        canvas.drawString(2.2 * cm, y0 - 0.55 * cm, f"{prepared}  ·  {sale_year}-year analysis  ·  "
                          f"Tax law as legislated incl. 2026-27 Budget measures")
        # decorative wealth curve across the empty middle (subtle, on-brand)
        n = len(years)
        x0d, x1d = 2.2 * cm, W - 2.2 * cm
        tw_series = [y_["equity"] + y_["cum_atcf"] for y_ in years]
        vlo = min(min(tw_series), 0)
        vhi = max(tw_series) or 1
        pts = []
        for i, v in enumerate(tw_series):
            px = x0d + (x1d - x0d) * i / (n - 1)
            py = 9.6 * cm + (v - vlo) / (vhi - vlo) * 7.0 * cm
            pts.append((px, py))
        canvas.setStrokeColor(colors.HexColor("#2C2C2C"))
        canvas.setLineWidth(0.7)
        canvas.setDash(1, 3)
        for frac in (0.0, 0.33, 0.66, 1.0):
            yy = 9.6 * cm + 7.0 * cm * frac
            canvas.line(x0d, yy, x1d, yy)
        canvas.setDash()
        canvas.setStrokeColor(GOLD)
        canvas.setLineWidth(1.8)
        canvas.lines([(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1])
                      for i in range(len(pts) - 1)])
        canvas.setFillColor(GOLD)
        canvas.circle(pts[-1][0], pts[-1][1], 2.6, stroke=0, fill=1)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#8FA1B3"))
        canvas.drawString(x0d, 9.0 * cm, "projected total wealth, years 1-30")
        canvas.setFont("Helvetica-Bold", 8)
        canvas.setFillColor(GOLD)
        canvas.drawRightString(x1d - 0.3 * cm, pts[-1][1] - 0.12 * cm, "")
        # hero stat strip
        heroes = [
            ("AFTER-TAX IRR", pct(k.get("irr_levered")), "levered, on your cash"),
            ("WEEKLY POSITION", f"{money(k['weekly_holding_cost'])}/wk",
             (f"year 1; {money(k['weekly_holding_ongoing'])}/wk from year {k['weekly_ongoing_year']}"
              if k.get("weekly_holding_ongoing") is not None else "year-1 after tax")),
            (f"WEALTH AT YEAR {sale_year}", kilo(R.get("property_terminal_wealth", 0)),
             "net proceeds + banked cashflow"),
        ]
        x = 2.2 * cm
        for label, value, sub in heroes:
            canvas.setFillColor(GOLD)
            canvas.setFont("Helvetica-Bold", 7.5)
            canvas.drawString(x, 6.6 * cm, label)
            canvas.setFillColor(colors.white)
            canvas.setFont("Helvetica-Bold", 21)
            canvas.drawString(x, 5.75 * cm, value)
            canvas.setFillColor(colors.HexColor("#8FA1B3"))
            canvas.setFont("Helvetica", 7.5)
            canvas.drawString(x, 5.25 * cm, sub)
            x += 5.65 * cm
        canvas.setStrokeColor(colors.HexColor("#333333"))
        canvas.setLineWidth(0.6)
        canvas.line(2.2 * cm, 4.4 * cm, W - 2.2 * cm, 4.4 * cm)
        canvas.setFillColor(colors.HexColor("#8FA1B3"))
        canvas.setFont("Helvetica", 7)
        canvas.drawString(2.2 * cm, 3.9 * cm, rpdf.ATTRIBUTION_LINES[0])
        canvas.drawString(2.2 * cm, 3.55 * cm, rpdf.ATTRIBUTION_LINES[1])
        canvas.drawString(2.2 * cm, 3.05 * cm,
                          "General information and education only - not financial, taxation, investment, legal or credit advice. "
                          "Projections are assumption-driven estimates.")
        canvas.restoreState()

    def paint_page(canvas, doc):
        canvas.saveState()
        # top brand band
        canvas.setFillColor(NAVY)
        canvas.rect(0, H - 1.05 * cm, W, 1.05 * cm, stroke=0, fill=1)
        try:
            mk = ImageReader(os.path.join(_BRAND_DIR, "mark-white.png"))
            mw, mh = mk.getSize()
            canvas.drawImage(mk, 1.8 * cm, H - 0.88 * cm, width=0.55 * cm * mw / mh,
                             height=0.55 * cm, mask="auto")
        except Exception:
            pass
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 7)
        canvas.drawString(2.55 * cm, H - 0.68 * cm, "STRIDE LOANS  ·  PROPERTY INVESTMENT ANALYSIS")
        canvas.setFillColor(colors.HexColor("#AFBCCB"))
        canvas.setFont("Helvetica", 7)
        canvas.drawRightString(W - 1.8 * cm, H - 0.68 * cm,
                               f"{full['property_address']}  ·  {prepared}")
        # footer
        canvas.setStrokeColor(GOLD)
        canvas.setLineWidth(0.8)
        canvas.line(1.8 * cm, 1.35 * cm, W - 1.8 * cm, 1.35 * cm)
        canvas.setFillColor(INK2)
        canvas.setFont("Helvetica", 6.6)
        canvas.drawString(1.8 * cm, 0.95 * cm,
                          f"{rpdf.FOOTER_ENTITY} · General information only - "
                          "not financial, taxation or credit advice.")
        canvas.setFont("Helvetica-Bold", 7)
        canvas.setFillColor(NAVY)
        canvas.drawRightString(W - 1.8 * cm, 0.95 * cm, f"{doc.page:02d}")
        canvas.restoreState()

    story = [Spacer(1, 1), PageBreak()]   # page 1 is fully canvas-painted

    # ── page 2: executive summary ──
    story += section("Executive Summary", "The verdict, on one page")
    if R.get("beats_benchmark"):
        margin = (R.get("property_terminal_wealth", 0) or 0) - (R.get("benchmark_terminal_wealth", 0) or 0)
        story.append(callout(
            f"This property is projected to BEAT the after-tax index alternative by {money(margin)}.",
            f"Terminal wealth {money(R.get('property_terminal_wealth'))} vs {money(R.get('benchmark_terminal_wealth'))} "
            f"if the same cash compounded in a {pct(R.get('benchmark_return'))} benchmark, both after tax, "
            f"over {sale_year} years."))
    else:
        margin = (R.get("benchmark_terminal_wealth", 0) or 0) - (R.get("property_terminal_wealth", 0) or 0)
        story.append(callout(
            f"On these assumptions the after-tax index alternative finishes {money(margin)} AHEAD.",
            f"Property terminal wealth {money(R.get('property_terminal_wealth'))} vs benchmark "
            f"{money(R.get('benchmark_terminal_wealth'))} over {sale_year} years - test the sensitivity "
            f"of the growth assumption before proceeding."))
    story.append(Spacer(1, 0.3 * cm))
    # Negative gearing is quarantined for post-reform established property, so a
    # year-1 saving is not necessarily an annual one — label it accurately.
    ng_flow_years = sum(1 for y in years[:sale_year]
                        if not y.get("ng_quarantined") and y["ng_saving"] > 0)
    first_q = next((y for y in years[:sale_year] if y.get("ng_quarantined")), None)
    if ng_flow_years >= sale_year:
        ng_period, ng_note = "/yr", "year 1, both investors"
    elif ng_flow_years > 0 and first_q:
        ng_period = " (yr 1)"
        ng_note = "losses to 30 Jun 2027 only, then quarantined"
    elif first_q:
        ng_period, ng_note = "", "quarantined - none against salary"
    else:
        ng_period, ng_note = "", "positively geared - no offset"
    story.append(stat_tiles([
        ("Purchase price", money(k["purchase_price"]), f"{full['state']} · {full['new_or_established']}"),
        ("Cash invested", money(k["cash_invested"]), f"deposit + costs at {pct(k['lvr'], 0)} LVR"),
        ("Weekly position", f"{money(k['weekly_holding_cost'])}/wk",
         (f"year 1 only; {money(k['weekly_holding_ongoing'])}/wk from year {k['weekly_ongoing_year']}"
          if k.get("weekly_holding_ongoing") is not None else "year-1, after tax")),
        ("NG tax saving", money(k["combined_ng_saving"]) + ng_period,
         "year 1, both investors" if ng_flow_years >= sale_year else ng_note),
        ("IRR - levered", pct(k.get("irr_levered")), f"unlevered {pct(k.get('irr_unlevered'))}"),
        ("Equity multiple", f"{(k.get('equity_multiple') or 0):.2f}x", f"real IRR {pct(k.get('irr_real_levered'))}"),
        (f"Sale price · yr {sale_year}", money(k["sale_price"]), f"gross yield {pct(k['gross_yield'])}"),
        ("After-tax gain", money(k["after_tax_cg"]), f"total return {money(k['total_return'])}"),
    ]))
    story.append(Spacer(1, 0.25 * cm))
    story.append(Paragraph("Health checks", st["h2"]))
    lvl_col = {"ok": "#008300", "info": "#5B6B7B", "warn": "#B07C1F", "error": "#e34948"}
    lvl_word = {"ok": "PASS", "info": "NOTE", "warn": "WATCH", "error": "RISK"}
    for h in result.get("health", []):
        story.append(Paragraph(
            f'<font color="{lvl_col.get(h["level"], "#5B6B7B")}"><b>{lvl_word.get(h["level"], "NOTE")}</b></font>'
            f'&nbsp;&nbsp;{h["msg"]}', st["body"]))
    story.append(Spacer(1, 0.2 * cm))
    story.append(Paragraph("Year one, dollar by dollar", st["h2"]))
    y1 = years[0]
    flows = [("Rental income", y1["effective_rental"]),
             ("Operating expenses", -y1["cash_expenses"]),
             ("Loan interest", -y1["interest"]),
             ("Tax saving (negative gearing)", y1["ng_saving"]),
             ("Net after-tax position", y1["after_tax_cf"])]
    bar = Drawing(492, 122)
    bar.add(Rect(0, 0, 492, 122, strokeColor=None, fillColor=PAPER))
    hb = HorizontalBarChart()
    hb.x, hb.y, hb.width, hb.height = 150, 12, 320, 100
    hb.data = [[v for _, v in flows]]
    hb.categoryAxis.categoryNames = [n for n, _ in flows]
    hb.categoryAxis.labels.fontName = "Helvetica"
    hb.categoryAxis.labels.fontSize = 7
    hb.categoryAxis.labels.fillColor = INK
    hb.categoryAxis.labels.dx = -6
    hb.categoryAxis.labelAxisMode = "low"
    hb.categoryAxis.strokeColor = HAIR
    hb.valueAxis.labels.fontName = "Helvetica"
    hb.valueAxis.labels.fontSize = 6.4
    hb.valueAxis.labels.fillColor = INK2
    hb.valueAxis.strokeColor = colors.transparent
    hb.valueAxis.visibleGrid = True
    hb.valueAxis.gridStrokeColor = HAIR
    hb.valueAxis.gridStrokeWidth = 0.5
    hb.valueAxis.labelTextFormat = lambda v: kilo(v)
    hb.bars[0].strokeColor = colors.white
    hb.bars[0].strokeWidth = 1
    for i, (_, v) in enumerate(flows):
        hb.bars[(0, i)].fillColor = D_AQUA if v >= 0 else D_BLUE
    hb.barWidth = 10
    bar.add(hb)
    story.append(bar)
    story.append(Paragraph(
        f'<font color="#128a60"><b>&#9632; money in</b></font>&nbsp;&nbsp;'
        f'<font color="#2a78d6"><b>&#9632; money out</b></font> - net after-tax position '
        f'<b>{money(y1["after_tax_cf"])}</b> ({money(y1["after_tax_cf"] / 52)}/week).', st["note"]))
    story.append(PageBreak())

    # ── page 3: wealth build ──
    story += section("Wealth Build over 30 Years", "Where the money ends up")
    d = Drawing(492, 218)
    d.add(Rect(0, 0, 492, 218, strokeColor=None, fillColor=PAPER))
    lp = LinePlot()
    lp.x, lp.y, lp.width, lp.height = 52, 30, 415, 168
    xs = list(range(1, 31))
    eq = [y["equity"] for y in years]
    cf = [y["cum_atcf"] for y in years]
    tw = [y["equity"] + y["cum_atcf"] for y in years]
    lp.data = [list(zip(xs, tw)), list(zip(xs, eq)), list(zip(xs, cf))]
    lp.lines[0].strokeColor = D_BLUE
    lp.lines[0].strokeWidth = 2.4
    lp.lines[1].strokeColor = D_AQUA
    lp.lines[1].strokeWidth = 1.6
    lp.lines[2].strokeColor = D_YELLOW
    lp.lines[2].strokeWidth = 1.6
    lp.xValueAxis.valueMin, lp.xValueAxis.valueMax = 1, 30
    lp.xValueAxis.valueSteps = [1, 5, 10, 15, 20, 25, 30]
    lp.xValueAxis.labels.fontName = "Helvetica"
    lp.xValueAxis.labels.fontSize = 6.5
    lp.xValueAxis.labels.fillColor = INK2
    lp.xValueAxis.strokeColor = HAIR
    lp.yValueAxis.labels.fontName = "Helvetica"
    lp.yValueAxis.labels.fontSize = 6.5
    lp.yValueAxis.labels.fillColor = INK2
    lp.yValueAxis.strokeColor = colors.transparent
    lp.yValueAxis.visibleGrid = True
    lp.yValueAxis.gridStrokeColor = HAIR
    lp.yValueAxis.gridStrokeWidth = 0.5
    lp.yValueAxis.labelTextFormat = lambda v: kilo(v)
    d.add(lp)
    # direct end labels (relief rule for sub-3:1 hues)
    def end_label(series, text, color, dy=0):
        yv = series[-1]
        ypix = 30 + (yv - lp.yValueAxis.valueMin) / (lp.yValueAxis.valueMax - lp.yValueAxis.valueMin) * 168
        s = String(470, min(max(ypix + dy, 34), 192), text, fontName="Helvetica-Bold",
                   fontSize=6.6, fillColor=color, textAnchor="start")
        d.add(s)
    # place after axis computed: approximate using data ranges
    lo = min(min(eq), min(cf), min(tw), 0)
    hi = max(max(eq), max(cf), max(tw))
    def ypix(v):
        return 30 + (v - lo) / (hi - lo or 1) * 168
    lbls = [("Total", ypix(tw[-1]), D_BLUE),
            ("Equity", ypix(eq[-1]), colors.HexColor("#128a60")),
            ("Cashflow", ypix(cf[-1]), colors.HexColor("#b47a00"))]
    lbls.sort(key=lambda t: -t[1])
    placed = []
    for name, yv, col in lbls:
        yv = min(max(yv, 30), 192)
        while any(abs(yv - p) < 9 for p in placed):
            yv -= 9
        placed.append(yv)
        d.add(String(470, yv, name, fontName="Helvetica-Bold", fontSize=6.6, fillColor=col))
    story.append(d)
    story.append(Paragraph(
        f'<font color="#2a78d6"><b>&#9632; Total wealth</b></font>&nbsp;&nbsp; '
        f'<font color="#128a60"><b>&#9632; Equity</b></font>&nbsp;&nbsp; '
        f'<font color="#b47a00"><b>&#9632; Cumulative after-tax cashflow</b></font>', st["note"]))
    story.append(Spacer(1, 0.3 * cm))
    att = R.get("attribution", {})
    story.append(stat_tiles([
        ("Lifetime rental cashflow", money(att.get("income")),
         f"{pct(att.get('income_pct'), 0)} of total profit"),
        ("Capital growth, after tax", money(att.get("capital")),
         f"{pct(att.get('capital_pct'), 0)} of total profit"),
        ("Yield on cost", pct(R.get("yield_on_cost")), "stabilised net rent / all-in cost"),
        ("Implied exit cap rate", pct(R.get("terminal_value", {}).get("implied_exit_cap_rate")),
         "sanity check on the exit price"),
    ]))
    story.append(Spacer(1, 0.25 * cm))
    mil = []
    f70 = next((y for y in years if y["lvr"] <= 0.70), None)
    ue100 = next((y for y in years if y["usable_equity"] >= 100_000), None)
    dscr1 = next((y for y in years if (y.get("dscr") or 0) >= 1), None)
    if f70:
        mil.append(f"LVR reaches 70% in year {f70['year']}")
    if ue100:
        mil.append(f"$100k of usable equity by year {ue100['year']} - enough for the next deposit")
    if dscr1:
        mil.append(f"rent fully covers the mortgage (DSCR &gt;= 1) from year {dscr1['year']}")
    if mil:
        story.append(Paragraph("Milestones: " + "; ".join(mil) + ".", st["body"]))
    story.append(Spacer(1, 0.1 * cm))
    story.append(Paragraph("Returns &amp; valuation, in full", st["h2"]))
    story.append(open_table(
        ["Metric", "Value", "Metric", "Value"],
        [["IRR - levered (your cash)", pct(R.get("irr_levered")),
          "IRR - unlevered (the asset)", pct(R.get("irr_unlevered"))],
         ["Leverage contribution", pct(R.get("leverage_contribution")),
          "IRR - real (after inflation)", pct(R.get("irr_real_levered"))],
         ["Equity multiple (MOIC)", f"{(R.get('equity_multiple') or 0):.2f}x",
          "Cash-on-cash (yr 1)", pct(R.get("coc_year1"))],
         ["Market yield at purchase", pct(R.get("market_yield")),
          "Yield on cost", pct(R.get("yield_on_cost"))],
         ["Benchmark wealth (after tax)", money(R.get("benchmark_terminal_wealth")),
          "Property wealth", money(R.get("property_terminal_wealth"))]],
        [5.1 * cm, 3.6 * cm, 5.1 * cm, 3.6 * cm], aligns=["L", "R", "L", "R"]))
    story.append(PageBreak())

    # ── page 5: inputs ──
    story += section("Your Inputs", "Every number in this report comes from these")
    groups = [
        ("Property", [("State / status", f"{full['state']} · {full['new_or_established']}"),
                      ("Purchase price", money(full["purchase_price"])),
                      ("Purchased", f"{full['purchase_month']}/{full['year_of_purchase']}"),
                      ("Analysis horizon", f"{sale_year} years")]),
        ("Finance", [("Deposit", pct(full["deposit_pct"], 0) + (" + LMI capitalised" if full.get("capitalise_lmi") else "")),
                     ("Loan", f"{full['loan_type']}, {full['loan_term_years']} yrs"
                              + (f", IO {full['io_period_years']} yrs" if full["loan_type"] == "Interest Only" else "")),
                     ("Interest rate", pct(full["interest_rate"], 2)
                      + (f" (fixed {pct(full['fixed_rate'], 2)} for {full['fixed_rate_years']} yrs)" if full.get("fixed_rate_years") else "")),
                     ("Offset balance", money(full.get("offset_balance", 0)))]),
        ("Rental", [("Weekly rent", money(full["weekly_rent"]) + "/wk"),
                    ("Occupancy", pct(full["occupancy_rate"], 0)),
                    ("Rent growth", pct(full["rent_growth_rate"])),
                    ("Management fee", pct(full["management_fee_pct"], 1))]),
        ("Ownership", [("Structure", str(full["ownership_structure"]).upper()),
                       ("Split", f"{escape(full['inv1_name'])} {pct(full['inv1_ownership_pct'], 0)} / "
                                 f"{escape(full['inv2_name'])} {pct(1 - full['inv1_ownership_pct'], 0)} ({full['ownership_type']})"),
                       ("Incomes", f"{money(full['inv1_other_income'])} / {money(full['inv2_other_income'])}"),
                       ("Land value", money(full.get("land_value", 0)) if full.get("land_value") else "not supplied (manual land tax)")]),
        ("Growth &amp; exit", [("Capital growth", pct(full["capital_growth_rate"])),
                               ("Inflation / salary growth", f"{pct(full['inflation_rate'])} / {pct(full['income_growth_rate'])}"),
                               ("Selling costs", f"{pct(full['selling_agent_fee_pct'])} + {money(full['other_selling_costs'])}"),
                               ("Terminal value", str(full["terminal_valuation_method"])
                                + (f" @ {pct(full['exit_yield'])}" if full["terminal_valuation_method"] != "growth" else " (price x growth)"))]),
        ("Benchmark", [("Index return", pct(full["benchmark_return"])),
                       ("Distribution yield", pct(full["benchmark_dist_yield"])),
                       ("Tax basis", "distributions taxed annually; same CGT rules as the property"),
                       ("", "")]),
    ]
    grows = []
    for gname, pairs in groups:
        cell_rows = [[Paragraph(gname, st["h2"])]]
        inner = [[Paragraph(a, st["td"]), Paragraph(str(b), st["tdb"])] for a, b in pairs if a]
        it = Table(inner, colWidths=[3.6 * cm, 4.6 * cm])
        it.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -2), 0.4, HAIR),
            ("TOPPADDING", (0, 0), (-1, -1), 2.4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.4),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ]))
        cell_rows.append([it])
        cell = Table(cell_rows, colWidths=[8.35 * cm])
        cell.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0),
                                  ("BOTTOMPADDING", (0, -1), (-1, -1), 8)]))
        grows.append(cell)
    pairs2 = [[grows[i], grows[i + 1] if i + 1 < len(grows) else ""] for i in range(0, len(grows), 2)]
    gt = Table(pairs2, colWidths=[8.8 * cm, 8.8 * cm])
    gt.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story.append(gt)
    story.append(Paragraph(
        "The full input set (every expense line, depreciation settings, borrowing costs and "
        "reform-timing fields) travels with your shareable link and the Excel export.", st["note"]))
    story.append(PageBreak())

    # ── page 6: 30-year cashflow ──
    story += section("30-Year Cashflow", "The full projection, year by year")
    cf_rows = []
    for y in years:
        cf_rows.append([y["year"], kilo(y["effective_rental"]), kilo(y["cash_expenses"]),
                        kilo(y["noi"]), f"{y['dscr']:.2f}" if y.get("dscr") else "-",
                        kilo(y["interest"]), kilo(y["net_taxable"]), kilo(y["ng_saving"]),
                        kilo(y["after_tax_cf"]), kilo(y["property_value"]),
                        kilo(y["loan_balance"]), kilo(y["equity"]), pct(y["lvr"], 0)])
    story.append(open_table(
        ["Yr", "Rent", "Expense", "NOI", "DSCR", "Interest", "Taxable", "Tax fx",
         "ATCF", "Value", "Loan", "Equity", "LVR"],
        cf_rows,
        [0.7 * cm, 1.45 * cm, 1.45 * cm, 1.35 * cm, 1.15 * cm, 1.4 * cm, 1.5 * cm, 1.35 * cm,
         1.5 * cm, 1.55 * cm, 1.55 * cm, 1.55 * cm, 0.9 * cm]))
    story.append(Paragraph(
        "Figures rounded to the nearest $1k for readability - the Excel export carries exact "
        "values. ATCF = after-tax cashflow; Tax fx = tax saved (positive) or paid (negative) "
        "on the rental result.", st["note"]))
    story.append(PageBreak())

    # ── page 7: tax analysis ──
    story += section("Tax Analysis", "Year-aware brackets and the 2026-27 reforms")
    gf = td.get("ng_grandfathered")
    story.append(callout(
        f"Negative gearing: {'NEW BUILD' if td.get('ng_exempt_new_build') else 'GRANDFATHERED'} - "
        "full deductibility retained." if gf else
        "The 2026-27 Budget negative-gearing reform APPLIES to this purchase.",
        (f"Purchased {td.get('fy_label_purchase', '')} "
         f"({'exempt as a new build' if td.get('ng_exempt_new_build') else 'before the 12 May 2026 cutoff'}), sold "
         f"{td.get('fy_label_sale', '')}. Losses keep offsetting salaries. CGT at sale: "
         f"{td['cgt_treatment']['long']}." if gf else
         f"Purchased {td.get('fy_label_purchase', '')}, sold {td.get('fy_label_sale', '')}. From "
         f"FY2027-28, losses are quarantined to property income and the capital gain at sale; the "
         f"carried-loss schedule below tracks every dollar until it is recovered.")))
    story.append(Spacer(1, 0.3 * cm))
    rc = result.get("regime_comparison")
    if rc:
        story.append(Paragraph("What the reforms change (old law vs current law)", st["h2"]))
        story.append(open_table(
            ["Measure", "Old law", "Current law", "Impact"],
            [["Lifetime negative-gearing benefit", money(rc["ng_benefit_old"]),
              money(rc["ng_benefit_new"]), money(rc["ng_benefit_impact"])],
             ["After-tax capital gain", money(rc["after_tax_cg_old"]),
              money(rc["after_tax_cg_new"]), money(rc["cg_impact"])],
             ["Total impact (ignores timing)", "", "", money(rc["total_impact"])],
             ["<b>After-tax return a year (IRR)</b>", pct(rc["irr_old"]), pct(rc["irr_new"]),
              f"<b>{pct((rc['irr_new'] or 0) - (rc['irr_old'] or 0))}</b>"]],
            [7 * cm, 3.4 * cm, 3.4 * cm, 3.4 * cm], aligns=["L", "R", "R", "R"]))
    ts = result.get("tax_schedule", {})
    for key, label in (("inv1", full["inv1_name"]), ("inv2", full["inv2_name"])):
        rows = [[r["year"], r["fy_label"], money(r["taxable_income"]), money(r["total_tax"]),
                 pct(r["marginal_rate"], 1), money(r["gearing_benefit"])]
                for r in ts.get(key, [])]
        if rows:
            story.append(Paragraph(f"Per-Year Tax Position - {escape(label)}", st["h2"]))
            story.append(open_table(
                ["Yr", "FY", "Taxable income", "Total tax", "Marginal", "Property benefit"],
                rows, [1 * cm, 2.2 * cm, 3.4 * cm, 3.2 * cm, 2.2 * cm, 3.4 * cm]))
    cl = [x for x in result.get("carried_loss_schedule", [])
          if x["quarantined"] or x["carried_loss_balance"] > 0]
    if cl:
        story.append(Paragraph("Carried-forward (quarantined) losses", st["h2"]))
        story.append(open_table(
            ["Yr", "FY year", "Loss added", "Absorbed", "Balance"],
            [[x["year"], x["calendar_year"], money(x["loss_added"]),
              money(x["loss_absorbed"]), money(x["carried_loss_balance"])] for x in cl],
            [1.2 * cm, 2.4 * cm, 3.6 * cm, 3.6 * cm, 3.8 * cm]))
    story.append(PageBreak())

    # ── page 8: CGT worksheet ──
    story += section("CGT Worksheet", "The sale, line by line")
    w = result.get("cgt_worksheet", {})
    badge = f"Regime: <b>{w.get('regime_label', '')}</b>"
    if w.get("min_tax_applied"):
        badge += " &nbsp;·&nbsp; the 30% minimum tax binds"
    if w.get("elected") == "new":
        badge += f" &nbsp;·&nbsp; new-build election: <b>{w.get('elected')} method</b>"
    story.append(Paragraph(badge, st["body"]))
    wl_rows = []
    for li in w.get("lines", []):
        lab = li["label"]
        bold = lab in ("Net proceeds", "Adjusted cost base", "Gross capital gain",
                       "CGT payable", "After-tax capital gain")
        wl_rows.append([f"<b>{lab}</b>" if bold else lab,
                        f"<b>{money(li['amount'])}</b>" if bold else money(li["amount"])])
    story.append(open_table(["Line", "Amount"], wl_rows, [12.4 * cm, 4.6 * cm]))
    story.append(Spacer(1, 0.25 * cm))
    story.append(stat_tiles([
        ("Net sale proceeds", money(result["portfolio"]["net_sale_proceeds"]),
         "after loan repayment and all taxes"),
        ("Effective tax on gain", pct((w and result["cgt"]["combined"]["cgt_tax"] /
                                       max(1, result["cgt"]["combined"]["gross_cg"])) or 0),
         "CGT / gross capital gain"),
        ("Div 43 claimed", money(result["cgt"]["div43_claimed"]), "reduces the cost base at sale"),
        ("Selling costs", money(result["cgt"]["selling_costs"]), "agent + legals at exit"),
    ]))
    story.append(PageBreak())

    # ── page 9: risk ──
    story += section("Risk Analysis", "Survival before returns")
    story.append(Paragraph("Stress Tests", st["h2"]))
    story.append(Paragraph(
        "Pass criteria: after-tax holding cost stays within $1,000/week AND equity remains "
        "positive after the shock (including the value haircut where applicable).", st["note"]))
    chip_row = []
    for v in stress.values():
        okc = GOOD if v["pass"] else BAD
        cell = Table([[Paragraph("PASS" if v["pass"] else "FAIL", st["chip"])],
                      [Paragraph(v["label"], PS("cl", fontSize=6.6, leading=8.4,
                                                textColor=INK, alignment=TA_CENTER))],
                      [Paragraph(f"{money(v['criteria']['weekly_holding_cost'])}/wk",
                                 PS("cs", fontSize=6.4, leading=8, textColor=INK2,
                                    alignment=TA_CENTER))]],
                     colWidths=[3.25 * cm])
        cell.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, 0), okc),
            ("BACKGROUND", (0, 1), (0, -1), IVORY),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        chip_row.append(cell)
    ct = Table([chip_row], colWidths=[3.48 * cm] * len(chip_row))
    ct.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                            ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(ct)
    story.append(Spacer(1, 0.3 * cm))
    story.append(Paragraph("Monte Carlo - 400 randomised futures", st["h2"]))
    samples = mc["samples"]
    lo_s, hi_s = min(samples), max(samples)
    nbins = 24
    wbin = (hi_s - lo_s) / nbins or 1
    counts = [0] * nbins
    for s_ in samples:
        counts[min(nbins - 1, int((s_ - lo_s) / wbin))] += 1
    hist = Drawing(492, 140)
    hist.add(Rect(0, 0, 492, 140, strokeColor=None, fillColor=PAPER))
    vb = VerticalBarChart()
    vb.x, vb.y, vb.width, vb.height = 40, 22, 430, 100
    vb.data = [counts]
    vb.categoryAxis.categoryNames = ["" for _ in counts]
    vb.categoryAxis.strokeColor = HAIR
    vb.valueAxis.visible = False
    vb.bars[0].fillColor = D_BLUE
    vb.bars[0].strokeColor = colors.white
    vb.bars[0].strokeWidth = 0.7
    hist.add(vb)
    for label, val in (("P10", mc["p10"]), ("P50", mc["p50"]), ("P90", mc["p90"])):
        xpix = 40 + (val - lo_s) / (hi_s - lo_s or 1) * 430
        hist.add(Line(xpix, 22, xpix, 128, strokeColor=NAVY, strokeWidth=0.9,
                      strokeDashArray=[2, 2]))
        hist.add(String(xpix, 131, f"{label} {kilo(val)}", fontName="Helvetica-Bold",
                        fontSize=6.6, fillColor=NAVY, textAnchor="middle"))
    hist.add(String(46, 8, f"after-tax capital gain across simulations ({kilo(lo_s)} to {kilo(hi_s)})",
                    fontName="Helvetica", fontSize=6.4, fillColor=INK2))
    story.append(hist)
    story.append(Spacer(1, 0.3 * cm))
    story.append(Paragraph("Buy vs Rentvest (after tax)", st["h2"]))
    cross = (f" Buying overtakes the index in year {bvr['crossover_year']}."
             if bvr.get("crossover_year") else " Buying never overtakes within the hold.")
    story.append(callout(
        f"{bvr['verdict']} wins over {bvr['sale_year']} years.",
        f"Buying reaches {money(bvr['buy_terminal'])} vs {money(bvr['rent_terminal'])} from "
        f"investing the same cash in a {pct(bvr['benchmark_return'])} index, both after tax."
        + cross))
    story.append(Spacer(1, 0.35 * cm))
    story.append(Paragraph("Glossary", st["h2"]))
    story.append(open_table(
        ["Term", "Meaning"],
        [["IRR", "Internal rate of return — the annualised return on every dollar in and out, "
                 "including the sale. The single best like-for-like return figure."],
         ["Equity multiple (MOIC)", "Total cash you get out divided by total cash you put in. "
                 "2.0x means every dollar invested came back twice."],
         ["DSCR", "Debt service cover ratio — net rent divided by loan payments. Below 1.0 the "
                 "rent doesn't cover the loan and salary funds the gap."],
         ["ICR", "Interest cover ratio — net rent divided by interest only."],
         ["LVR", "Loan-to-value ratio — the loan as a share of the property value."],
         ["Gross / net yield", "Annual rent as a share of the price, before / after running costs."],
         ["Yield on cost", "Net rent divided by the all-in cost including stamp duty and fees."],
         ["Negative gearing", "When deductible costs exceed rent; the loss reduces tax on salary "
                 "(from 2027-28, new purchases store the loss for use at sale instead)."],
         ["Div 43 / Div 40", "Building depreciation (construction cost, 2.5%/yr for 40 years) / "
                 "fixtures depreciation (not claimable on second-hand purchases)."],
         ["WDV", "Written-down value — what remains of an asset's value still to depreciate."],
         ["Exit cap rate", "The rental yield a future buyer would price the property at; used to "
                 "sanity-check the sale price instead of pure growth compounding."],
         ["Yield shift", "Assumed change in that exit yield — compression lifts the sale price, "
                 "expansion cuts it."],
         ["Terminal value", "The modelled sale price at the end of the hold."]],
        [3.6 * cm, 13.8 * cm], aligns=["L", "L"]))
    story.append(Spacer(1, 0.35 * cm))
    story.append(Paragraph("Disclaimer &amp; basis of preparation", st["h2"]))
    story.append(Paragraph(
        "This report is generated by an educational modelling tool from the inputs shown on the "
        "Your Inputs page and does not constitute financial, taxation, investment or legal advice. "
        "Projections are assumption-driven estimates, not predictions. Tax treatments reflect "
        "legislation as at the preparation date, including the 2026-27 Federal Budget property "
        "measures (Act No. 49 of 2026, as amended). State duty and land tax use the "
        "principal residential schedules. Obtain advice from a registered tax agent, solicitor and "
        "licensed financial adviser before acting. References: ITAA 1997 s.8-1, Div 40, Div 43, "
        "s.110-25/45, Div 115; s.25-25; Medicare Levy Act 1986.", st["note"]))

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=1.7 * cm, bottomMargin=1.9 * cm,
                            leftMargin=1.8 * cm, rightMargin=1.8 * cm,
                            title="Stride Loans - Property Investment Analysis")
    doc.build(story, onFirstPage=paint_cover, onLaterPages=paint_page)
    buf.seek(0)
    return buf.read()


def _find_free_port(preferred=5000):
    """Use the preferred port if free, otherwise pick the next available one."""
    import socket
    for port in [preferred] + list(range(5001, 5051)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:   # nothing listening -> free
                return port
    return preferred


def _open_browser_when_ready(port, timeout=15):
    """Open the browser only once the server actually accepts connections."""
    import socket
    import time
    url = f"http://localhost:{port}"
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.3)
    try:
        webbrowser.open(url)
    except Exception:
        pass


if __name__ == "__main__":
    # Cloud hosts (Render/Railway/Heroku) inject a PORT env var and need 0.0.0.0;
    # locally we pick a free port on localhost and auto-open the browser.
    env_port = os.environ.get("PORT")
    if env_port:
        host, port = "0.0.0.0", int(env_port)
        print(f"Serving on {host}:{port} (cloud mode)")
    else:
        host, port = "127.0.0.1", _find_free_port(5000)
        url = f"http://localhost:{port}"
        print("=" * 60)
        print("  Stride Loans — Property Investment Analyser")
        print("=" * 60)
        print(f"  Dashboard:  {url}")
        print("  If your browser does not open automatically, copy the")
        print("  link above into Chrome/Edge. Keep this window open.")
        print("  To stop: close this window or press Ctrl+C.")
        print("=" * 60)
        # Single stable process (no debug reloader) so the auto-open can't race a
        # restart, and open the browser only after the server is listening.
        threading.Thread(target=_open_browser_when_ready, args=(port,), daemon=True).start()
    try:
        # Production WSGI server (quiet, multi-threaded) when available.
        from waitress import serve
        serve(app, host=host, port=port, threads=8)
    except ImportError:
        app.run(host=host, port=port, debug=False, use_reloader=False)
