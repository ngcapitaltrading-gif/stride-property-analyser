"""
Stride Loans — Repayment Modeller engine
========================================
Pure-Python amortisation and scenario engine for the Repayment Modeller
(``/?calc=repayment-model``). No Flask, no numpy: the standard library only, so
it can be imported and unit-tested on its own and reused by other tools.

Calculation rules (implemented exactly as specified):

* Per-period rate = annual rate / periods per year (12 / 26 / 52). Never an
  effective-annual conversion.
* P&I repayment = P·r·(1+r)^n / ((1+r)^n − 1), guarded for r = 0 (P / n).
* Interest-only phase pays the interest charged each period; at the end of the
  IO term the P&I repayment is recalculated over the REMAINING contractual term
  on the full balance.
* An offset account reduces the balance interest is charged on, capped at the
  loan balance. It never reduces the principal owing and never reduces the
  scheduled P&I repayment.
* Extra repayments and lump sums reduce principal immediately and shorten the
  term; the scheduled repayment stays fixed (it is only re-set at contractual
  events: the IO→P&I revert and rate changes).
* Loan splits are amortised independently and aggregated for headline figures.
* The loop terminates cleanly at a zero balance: no negative balances, no
  over-payment. The final repayment is the residual balance plus that period's
  interest.

Non-monthly frequencies (``basis``):
* ``half`` (default) — fortnightly repayment = monthly P&I ÷ 2, weekly = ÷ 4,
  interest still accrues at annual/26 or annual/52 per period. This is the
  common Australian "26 fortnights = 13 monthly repayments" convention and pays
  the loan off early.
* ``annuity`` — the pure per-period annuity (rate/26 over 26 × years periods),
  which lands exactly on the contractual term.

Timing inputs (extra start, lump sum, rate change) are expressed in LOAN MONTHS
so that changing the repayment frequency never moves an event.
"""

import calendar
import math
from datetime import date, timedelta

# ─────────────────────────────────────────────────────────────────────────────
#  CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

PERIODS_PER_YEAR = {"monthly": 12, "fortnightly": 26, "weekly": 52}
PERIOD_LABEL = {"monthly": "per month", "fortnightly": "per fortnight", "weekly": "per week"}
PERIOD_NOUN = {"monthly": "month", "fortnightly": "fortnight", "weekly": "week"}
HALF_DIVISOR = {"fortnightly": 2, "weekly": 4}      # "half of monthly" basis
STRESS_BPS = 300                                     # APRA serviceability buffer
CLOSE_OUT_TOL = 0.005                                # dollars; below this a balance is paid out
ENGINE_VERSION = "1"

ENUMS = {
    "frequency": [["monthly", "Monthly"], ["fortnightly", "Fortnightly"], ["weekly", "Weekly"]],
    "repayment_type": [["pi", "Principal & interest"], ["io", "Interest only"]],
    "basis": [["half", "Half of monthly (pays off sooner)"], ["annuity", "Even split (exact term)"]],
}

RM_DEFAULTS = {
    # Core
    "loan_amount": 600000,
    "annual_rate": 0.06,
    "term_years": 30,
    "term_months": 0,
    "frequency": "monthly",
    "repayment_type": "pi",
    "io_years": 5,
    "basis": "half",
    "start_date": "",                 # "" = first day of next month
    # Extra repayments
    "extra_amount": 0,
    "extra_start_month": 1,
    "lump_amount": 0,
    "lump_month": 12,
    # Offset
    "offset_balance": 0,
    "offset_monthly": 0,
    # Splits
    "splits_enabled": False,
    "split1_amount": 300000,
    "split1_rate": 0.06,
    "split1_fixed": False,
    "split1_fixed_years": 2,
    "split1_revert_rate": 0.065,
    "split2_amount": 300000,
    "split2_rate": 0.06,
    "split2_fixed": False,
    "split2_fixed_years": 2,
    "split2_revert_rate": 0.065,
    # Rate scenarios
    "rate_change_bps": 0,
    "rate_change_month": 13,
    "stress": False,
}

# Same rule shape as app.VALIDATION so the frontend field builder works unchanged.
RM_VALIDATION = {
    "loan_amount":        {"min": 10000, "max": 20000000, "step": 1000, "type": "currency"},
    "annual_rate":        {"min": 0.0, "max": 0.20, "step": 0.0005, "type": "pct"},
    "term_years":         {"min": 1, "max": 40, "step": 1, "type": "int"},
    "term_months":        {"min": 0, "max": 11, "step": 1, "type": "int"},
    "io_years":           {"min": 1, "max": 15, "step": 1, "type": "int"},
    "extra_amount":       {"min": 0, "max": 50000, "step": 50, "type": "currency"},
    "extra_start_month":  {"min": 1, "max": 480, "step": 1, "type": "int"},
    "lump_amount":        {"min": 0, "max": 20000000, "step": 1000, "type": "currency"},
    "lump_month":         {"min": 1, "max": 480, "step": 1, "type": "int"},
    "offset_balance":     {"min": 0, "max": 20000000, "step": 1000, "type": "currency"},
    "offset_monthly":     {"min": 0, "max": 100000, "step": 100, "type": "currency"},
    "split1_amount":      {"min": 0, "max": 20000000, "step": 1000, "type": "currency"},
    "split1_rate":        {"min": 0.0, "max": 0.20, "step": 0.0005, "type": "pct"},
    "split1_fixed_years": {"min": 1, "max": 10, "step": 1, "type": "int"},
    "split1_revert_rate": {"min": 0.0, "max": 0.20, "step": 0.0005, "type": "pct"},
    "split2_amount":      {"min": 0, "max": 20000000, "step": 1000, "type": "currency"},
    "split2_rate":        {"min": 0.0, "max": 0.20, "step": 0.0005, "type": "pct"},
    "split2_fixed_years": {"min": 1, "max": 10, "step": 1, "type": "int"},
    "split2_revert_rate": {"min": 0.0, "max": 0.20, "step": 0.0005, "type": "pct"},
    "rate_change_bps":    {"min": -500, "max": 500, "step": 5, "type": "int"},
    "rate_change_month":  {"min": 1, "max": 480, "step": 1, "type": "int"},
}

_BOOL_KEYS = ("splits_enabled", "split1_fixed", "split2_fixed", "stress")
_INT_KEYS = ("term_years", "term_months", "io_years", "extra_start_month", "lump_month",
             "split1_fixed_years", "split2_fixed_years", "rate_change_bps", "rate_change_month")

_LABELS = {
    "loan_amount": "loan amount", "annual_rate": "interest rate", "term_years": "loan term (years)",
    "term_months": "loan term (months)", "io_years": "interest-only period", "extra_amount": "extra repayment",
    "extra_start_month": "extra repayment start month", "lump_amount": "lump sum", "lump_month": "lump sum month",
    "offset_balance": "offset balance", "offset_monthly": "offset contribution",
    "split1_amount": "split 1 amount", "split1_rate": "split 1 rate", "split1_fixed_years": "split 1 fixed term",
    "split1_revert_rate": "split 1 revert rate", "split2_amount": "split 2 amount", "split2_rate": "split 2 rate",
    "split2_fixed_years": "split 2 fixed term", "split2_revert_rate": "split 2 revert rate",
    "rate_change_bps": "rate change", "rate_change_month": "rate change month", "start_date": "start date",
    "frequency": "repayment frequency", "repayment_type": "repayment type", "basis": "repayment basis",
}


class RepaymentInputError(ValueError):
    """Raised by calculate() when inputs fail validation. ``fields`` mirrors app._validation_error."""

    def __init__(self, fields):
        self.fields = fields
        super().__init__("Invalid input — " + "; ".join(f["msg"] for f in fields[:5]))


# ─────────────────────────────────────────────────────────────────────────────
#  COERCION & VALIDATION
# ─────────────────────────────────────────────────────────────────────────────

def _to_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _parse_start(value):
    """Accept 'YYYY-MM' or 'YYYY-MM-DD'; the day is always forced to the 1st."""
    s = str(value or "").strip()
    if not s:
        return None
    parts = s.split("-")
    if len(parts) not in (2, 3):
        raise ValueError(s)
    y, m = int(parts[0]), int(parts[1])
    if not (1 <= m <= 12) or not (1990 <= y <= 2100):
        raise ValueError(s)
    return date(y, m, 1)


def _add_months(d, n):
    y = d.year + (d.month - 1 + n) // 12
    m = (d.month - 1 + n) % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _label(d):
    return d.strftime("%b %Y")


def validate_inputs(inp):
    """
    Boundary validation of user-supplied inputs. Returns a list of
    ``{"key", "msg"}`` errors (empty = valid). Only keys present are range-checked;
    cross-field rules use defaults for absent keys.
    """
    inp = inp or {}
    errors = []
    merged = {**RM_DEFAULTS, **inp}

    def human(k):
        return _LABELS.get(k, k.replace("_", " "))

    # Enums
    for key in ("frequency", "repayment_type", "basis"):
        allowed = [v for v, _ in ENUMS[key]]
        if merged.get(key) not in allowed:
            errors.append({"key": key, "msg": f"{human(key)} must be one of {', '.join(allowed)}"})

    # Numeric ranges
    for key, rule in RM_VALIDATION.items():
        if key not in inp or inp[key] in (None, ""):
            continue
        try:
            v = float(inp[key])
        except (TypeError, ValueError):
            errors.append({"key": key, "msg": f"{human(key)} must be a number"})
            continue
        if not (rule["min"] <= v <= rule["max"]):
            lo, hi = rule["min"], rule["max"]
            if rule.get("type") == "pct":
                fmt = lambda x: f"{x*100:g}%"
            elif rule.get("type") == "currency":
                fmt = lambda x: f"${x:,.0f}"
            else:
                fmt = lambda x: f"{x:g}"
            errors.append({"key": key, "msg": f"{human(key)} must be between {fmt(lo)} and {fmt(hi)}"})

    def num(key):
        try:
            return float(merged.get(key, 0) or 0)
        except (TypeError, ValueError):
            return 0.0

    # Start date
    try:
        _parse_start(merged.get("start_date", ""))
    except ValueError:
        errors.append({"key": "start_date", "msg": "start date must be a month like 2026-10"})

    # Cross-field rules (skip if the underlying numbers already failed)
    bad = {e["key"] for e in errors}
    total_months = num("term_years") * 12 + num("term_months")
    if "term_years" not in bad and "term_months" not in bad and total_months < 12:
        errors.append({"key": "term_years", "msg": "loan term must be at least 12 months"})
    if merged.get("repayment_type") == "io" and "io_years" not in bad and num("io_years") * 12 >= total_months:
        errors.append({"key": "io_years", "msg": "interest-only period must be shorter than the loan term"})
    if "extra_start_month" not in bad and num("extra_amount") > 0 and num("extra_start_month") > total_months:
        errors.append({"key": "extra_start_month", "msg": "extra repayments must start within the loan term"})
    if "lump_amount" not in bad and num("lump_amount") > num("loan_amount"):
        errors.append({"key": "lump_amount", "msg": "lump sum cannot exceed the loan amount"})
    if "lump_month" not in bad and num("lump_amount") > 0 and num("lump_month") > total_months:
        errors.append({"key": "lump_month", "msg": "lump sum must land within the loan term"})
    if "rate_change_month" not in bad and num("rate_change_bps") != 0 and num("rate_change_month") > total_months:
        errors.append({"key": "rate_change_month", "msg": "rate change must start within the loan term"})
    if _to_bool(merged.get("splits_enabled")):
        s1, s2 = num("split1_amount"), num("split2_amount")
        if s1 <= 0:
            errors.append({"key": "split1_amount", "msg": "split 1 amount must be greater than zero"})
        if s2 <= 0:
            errors.append({"key": "split2_amount", "msg": "split 2 amount must be greater than zero"})
        if s1 > 0 and s2 > 0 and abs(s1 + s2 - num("loan_amount")) > 1.0:
            errors.append({"key": "split2_amount", "msg": "split amounts must add up to the loan amount"})
        for n in ("1", "2"):
            if _to_bool(merged.get(f"split{n}_fixed")) and f"split{n}_fixed_years" not in bad \
                    and num(f"split{n}_fixed_years") * 12 >= total_months:
                errors.append({"key": f"split{n}_fixed_years",
                               "msg": f"split {n} fixed term must be shorter than the loan term"})
    return errors


def normalise(inp, today=None):
    """Defaults + type coercion + derived timing. Assumes validate_inputs() passed."""
    n = {**RM_DEFAULTS, **{k: v for k, v in (inp or {}).items() if v is not None and v != ""}}
    for k in _BOOL_KEYS:
        n[k] = _to_bool(n[k])
    for k in _INT_KEYS:
        n[k] = int(round(float(n[k])))
    for k, rule in RM_VALIDATION.items():
        if rule["type"] in ("currency", "pct"):
            n[k] = float(n[k])
    n["frequency"] = str(n["frequency"])
    n["repayment_type"] = str(n["repayment_type"])
    n["basis"] = str(n["basis"])
    if n["frequency"] == "monthly":
        n["basis"] = "annuity"          # basis only matters for non-monthly frequencies

    today = today or date.today()
    start = _parse_start(n.get("start_date")) or _add_months(today.replace(day=1), 1)
    n["start"] = start
    n["start_date"] = start.isoformat()

    ppy = PERIODS_PER_YEAR[n["frequency"]]
    n["ppy"] = ppy
    n["total_months"] = n["term_years"] * 12 + n["term_months"]
    n["n_contract"] = int(round(n["total_months"] * ppy / 12))
    n["io_months"] = n["io_years"] * 12 if n["repayment_type"] == "io" else 0
    n["io_periods"] = n["io_years"] * ppy if n["repayment_type"] == "io" else 0
    n["extra_start_p"] = first_period_of_month(n["extra_start_month"], ppy)
    n["lump_p"] = first_period_of_month(n["lump_month"], ppy)
    n["rate_change_p"] = first_period_of_month(n["rate_change_month"], ppy)
    n["offset_per_period"] = n["offset_monthly"] * 12.0 / ppy
    return n


# ─────────────────────────────────────────────────────────────────────────────
#  PERIOD / DATE HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def first_period_of_month(month, ppy):
    """First repayment period that falls in loan month ``month`` (1-based)."""
    return int(math.floor((month - 1) * ppy / 12)) + 1


def month_of_period(k, ppy):
    """Loan month (1-based) that repayment period ``k`` belongs to, by period count."""
    return int(math.floor((k - 1) * 12 / ppy)) + 1


def period_date(start, k, ppy):
    """
    Due date of period k. The loan starts on ``start`` and repayments fall at equal
    fractions of a month (12/ppy months apart), so 26 fortnights or 52 weeks span
    exactly one year and the payoff date always agrees with the term shown.
    (Real fortnights are 14 days; 26 of them are 364 days, a drift that would show
    a "30-year" fortnightly loan ending six weeks early.)
    """
    f = k * 12.0 / ppy
    whole = int(f + 1e-9)
    frac = f - whole
    d = _add_months(start, whole)
    if frac > 1e-9:
        d = d + timedelta(days=int(round(frac * calendar.monthrange(d.year, d.month)[1])))
    return d


def loan_month_of_period(k, ppy):
    """Loan month bucket of period k: month m covers periods with (m-1) < k*12/ppy <= m."""
    return int(math.ceil(k * 12.0 / ppy - 1e-9))


def months_between(start, d):
    m = (d.year - start.year) * 12 + (d.month - start.month)
    if d.day < start.day:
        m -= 1
    return max(0, m)


def term_label(months):
    y, m = divmod(int(months), 12)
    parts = []
    if y:
        parts.append(f"{y} yr" + ("s" if y != 1 else ""))
    if m or not y:
        parts.append(f"{m} mth" + ("s" if m != 1 else ""))
    return " ".join(parts)


def pmt(principal, r, n):
    """Level repayment for ``principal`` over ``n`` periods at per-period rate ``r``."""
    if n <= 0:
        return float(principal)
    if r == 0:
        return principal / n
    f = (1 + r) ** n
    return principal * r * f / (f - 1)


# ─────────────────────────────────────────────────────────────────────────────
#  SCENARIOS
# ─────────────────────────────────────────────────────────────────────────────

class _Split:
    __slots__ = ("label", "amount", "rate0", "fixed", "fixed_years", "revert_rate", "schedule",
                 "recalc", "balance", "payment", "payoff_period", "interest", "principal",
                 "payment_initial", "is_target")

    def __init__(self, label, amount, rate0, fixed, fixed_years, revert_rate):
        self.label = label
        self.amount = float(amount)
        self.rate0 = float(rate0)
        self.fixed = bool(fixed)
        self.fixed_years = int(fixed_years)
        self.revert_rate = float(revert_rate)
        self.schedule = []
        self.recalc = set()
        self.balance = float(amount)
        self.payment = 0.0
        self.payoff_period = None
        self.interest = 0.0
        self.principal = 0.0
        self.payment_initial = None
        self.is_target = True

    def rate_at(self, k):
        rate = self.schedule[0][1]
        for frm, r, _ in self.schedule:
            if frm <= k:
                rate = r
        return rate


def build_scenario(n, mode):
    """
    Assemble the split objects and behaviour flags for one scenario.
    mode: 'base' (contractual loan only), 'current' (all inputs), 'stress' (current + 300 bps).
    """
    ppy = n["ppy"]
    delta_bps = n["rate_change_bps"] if mode != "base" else 0
    stress_add = STRESS_BPS / 10000.0 if mode == "stress" else 0.0
    rc_p = n["rate_change_p"]

    if n["splits_enabled"]:
        specs = [("Split 1", n["split1_amount"], n["split1_rate"], n["split1_fixed"],
                  n["split1_fixed_years"], n["split1_revert_rate"]),
                 ("Split 2", n["split2_amount"], n["split2_rate"], n["split2_fixed"],
                  n["split2_fixed_years"], n["split2_revert_rate"])]
    else:
        specs = [("Loan", n["loan_amount"], n["annual_rate"], False, 0, n["annual_rate"])]

    splits = []
    for label, amount, rate0, fixed, fixed_years, revert in specs:
        s = _Split(label, amount, rate0, fixed, fixed_years, revert)
        entries = [(1, rate0, "initial")]
        fixed_end = 0
        if fixed:
            fixed_end = first_period_of_month(fixed_years * 12 + 1, ppy) - 1
            entries.append((fixed_end + 1, revert, "revert"))
        if delta_bps:
            d = delta_bps / 10000.0
            if not fixed:
                entries.append((rc_p, rate0 + d, "rate change"))
            else:
                entries.append((max(rc_p, fixed_end + 1), revert + d, "rate change"))
        s.schedule = [(frm, max(0.0, r + stress_add), lbl) for frm, r, lbl in entries]
        s.recalc = {1} | {frm for frm, _, _ in s.schedule if frm > 1}
        if n["io_periods"]:
            s.recalc.add(n["io_periods"] + 1)
        splits.append(s)

    # Extras / lump / offset go to the variable split(s); both fixed -> split 1 (with a warning).
    variable = [s for s in splits if not s.fixed]
    targets = variable if variable else [splits[0]]
    for s in splits:
        s.is_target = s in targets

    extras = mode != "base"
    return {
        "mode": mode,
        "splits": splits,
        "extra_amount": n["extra_amount"] if extras else 0.0,
        "lump_amount": n["lump_amount"] if extras else 0.0,
        "offset_balance": n["offset_balance"] if extras else 0.0,
        "offset_per_period": n["offset_per_period"] if extras else 0.0,
        "both_fixed_warning": extras and not variable and (n["extra_amount"] > 0 or n["lump_amount"] > 0
                                                            or n["offset_balance"] > 0 or n["offset_monthly"] > 0),
    }


def _payment_for(split, k, n):
    """Scheduled P&I repayment re-set at a contractual event, over the REMAINING contractual term."""
    ppy = n["ppy"]
    ann = split.rate_at(k)
    if ppy == 12 or n["basis"] == "annuity":
        n_rem = n["n_contract"] - (k - 1)
        pay = pmt(split.balance, ann / ppy, n_rem)
    else:
        rem_months = n["total_months"] - (month_of_period(k, ppy) - 1)
        pay = pmt(split.balance, ann / 12.0, rem_months) / HALF_DIVISOR[n["frequency"]]
    return round(pay, 2)


def _pro_rata(total, splits, cap=False):
    """Share ``total`` across splits by opening balance (optionally capped at each balance)."""
    out = {}
    if total <= 0 or not splits:
        return out
    pool = sum(s.balance for s in splits)
    for s in splits:
        share = total * s.balance / pool if pool > 0 else 0.0
        out[s] = min(s.balance, share) if cap else share
    if cap:
        remaining = total - sum(out.values())
        if remaining > 0.005:
            for s in splits:                      # a split hit its cap: spread the rest where there is room
                room = s.balance - out[s]
                take = min(room, remaining)
                if take > 0:
                    out[s] += take
                    remaining -= take
    return out


def amortise(n, sc, include_periods=True):
    """Run one scenario. Returns the SCENARIO dict described in the plan."""
    ppy, freq, start = n["ppy"], n["frequency"], n["start"]
    splits = sc["splits"]
    io_periods = n["io_periods"]
    cap_k = n["n_contract"] + ppy + 1
    offset_bal = float(sc["offset_balance"])
    rows = []
    steps = []
    warnings = []
    unused_lump = 0.0
    k = 0
    last_step_amount = None
    closing = float(n["loan_amount"])

    while any(s.balance > 0 for s in splits):
        k += 1
        if k > cap_k:
            raise RuntimeError("amortisation did not terminate")
        if k > 1:
            offset_bal += sc["offset_per_period"]

        live = [s for s in splits if s.balance > 0]
        # Re-set scheduled repayments at contractual events (P&I phase only)
        for s in live:
            if k in s.recalc and k > io_periods:
                s.payment = _payment_for(s, k, n)
                if s.payment_initial is None:
                    s.payment_initial = s.payment

        live_targets = [s for s in live if s.is_target] or live
        alloc_offset = _pro_rata(offset_bal, live_targets, cap=True)
        extra_k = sc["extra_amount"] if k >= n["extra_start_p"] else 0.0
        lump_k = sc["lump_amount"] if k == n["lump_p"] else 0.0
        alloc_extra = _pro_rata(extra_k + lump_k, live_targets)

        agg = {"opening": 0.0, "interest": 0.0, "scheduled": 0.0, "principal": 0.0,
               "payment": 0.0, "offset": 0.0, "rate_w": 0.0}
        carry = 0.0
        extra_applied = 0.0
        order = live_targets + [s for s in live if s not in live_targets]
        for s in order:
            r = s.rate_at(k) / ppy
            opening = s.balance
            off = alloc_offset.get(s, 0.0)
            eff = max(0.0, opening - off)
            interest = round(eff * r, 2)
            if k <= io_periods:
                scheduled = interest
                sched_principal = 0.0
            else:
                scheduled = s.payment
                sched_principal = max(0.0, round(scheduled - interest, 2))
            extra_s = alloc_extra.get(s, 0.0) + carry
            principal = sched_principal + extra_s
            # Close-out rule: the final repayment is the residual balance plus this
            # period's interest. A residual smaller than 1% of a regular repayment
            # (cent-rounding drift) is absorbed into the last regular repayment rather
            # than spilling into an extra tiny period, and the contractual last period
            # always clears the balance.
            residual = opening - principal
            close_tol = max(CLOSE_OUT_TOL, 0.01 * (s.payment if k > io_periods else 0.0))
            if residual <= close_tol or k >= n["n_contract"]:
                extra_used = min(extra_s, max(0.0, opening - sched_principal))
                carry = round(extra_s - extra_used, 2)
                principal = opening
                payment = round(opening + interest, 2)
                s.balance = 0.0
                s.payoff_period = k
            else:
                carry = 0.0
                extra_used = extra_s
                payment = round(interest + principal, 2)
                s.balance = round(opening - principal, 2)
            s.interest += interest
            s.principal += principal
            agg["opening"] += opening
            agg["interest"] += interest
            agg["scheduled"] += scheduled
            agg["principal"] += principal
            agg["payment"] += payment
            agg["offset"] += min(off, opening)
            agg["rate_w"] += opening * r
            extra_applied += extra_used
        if carry > 0.005 and lump_k > 0:
            unused_lump += carry

        # Split extra_applied back into "extra" and "lump" for display
        lump_used = min(lump_k, extra_applied)
        extra_used_total = max(0.0, extra_applied - lump_used)

        d = period_date(start, k, ppy)
        closing = round(sum(s.balance for s in splits), 2)
        row = {
            "k": k,
            "date": d.isoformat(),
            "month": loan_month_of_period(k, ppy),
            "opening": round(agg["opening"], 2),
            "rate": round(agg["rate_w"] / agg["opening"], 10) if agg["opening"] else 0.0,
            "interest": round(agg["interest"], 2),
            "scheduled": round(agg["scheduled"], 2),
            "extra": round(extra_used_total, 2),
            "lump": round(lump_used, 2),
            "principal": round(agg["principal"], 2),
            "payment": round(agg["payment"], 2),
            "offset": round(agg["offset"], 2),
            "closing": closing,
        }
        rows.append(row)

        # Repayment steps: the aggregate scheduled amount at each contractual event
        is_event = any(k in s.recalc for s in splits)
        if k == 1 or (k > io_periods and is_event):
            amount = round(agg["scheduled"], 2)
            if k == 1 and io_periods:
                label = "Interest only"
            elif io_periods and k == io_periods + 1:
                label = "Principal & interest"
            elif k == 1:
                label = "Principal & interest"
            elif any(lbl == "rate change" for s in splits for frm, _, lbl in s.schedule if frm == k):
                label = "Rate change"
            else:
                label = "Fixed rate ends"
            if k == 1 or (io_periods and k == io_periods + 1) or amount != last_step_amount:
                steps.append({"from_period": k, "from_month": row["month"], "date": d.isoformat(),
                              "label_date": _label(d), "amount": amount, "label": label})
                last_step_amount = amount

    if unused_lump > 0.005:
        warnings.append(f"${unused_lump:,.0f} of the lump sum was not needed: the loan was already paid out.")
    if k > io_periods and sc["lump_amount"] == 0 and rows[-1]["payment"] > 2 * max(rows[-1]["scheduled"], 1.0):
        warnings.append("The final repayment clears a larger-than-usual balance.")
    if sc["both_fixed_warning"]:
        warnings.append("Both splits are fixed: extras and the offset were applied to split 1. "
                        "Most fixed loans cap extra repayments and do not support an offset account.")

    # ── Roll-ups: loan months (by due date) and loan years ─────────────────
    months = []
    cum = 0.0
    cur = None
    for r in rows:
        m = r["month"]
        if cur is None or cur["month"] != m:
            if cur is not None:
                months.append(cur)
            cur = {"month": m, "year": (m - 1) // 12 + 1, "date": r["date"],
                   "label": _label(date.fromisoformat(r["date"])), "periods": 0,
                   "opening": r["opening"], "payments": 0.0, "interest": 0.0, "principal": 0.0,
                   "extra": 0.0, "lump": 0.0, "offset_end": 0.0, "closing": 0.0, "cum_interest": 0.0}
        cur["periods"] += 1
        cur["payments"] += r["payment"]
        cur["interest"] += r["interest"]
        cur["principal"] += r["principal"]
        cur["extra"] += r["extra"]
        cur["lump"] += r["lump"]
        cur["offset_end"] = r["offset"]
        cur["closing"] = r["closing"]
        cum += r["interest"]
        cur["cum_interest"] = round(cum, 2)
    if cur is not None:
        months.append(cur)
    for mrow in months:
        for key in ("payments", "interest", "principal", "extra", "lump", "opening", "closing", "offset_end"):
            mrow[key] = round(mrow[key], 2)

    years = []
    cur = None
    for mrow in months:
        y = mrow["year"]
        if cur is None or cur["year"] != y:
            if cur is not None:
                years.append(cur)
            cur = {"year": y, "label": f"Year {y}", "range": mrow["label"], "first_label": mrow["label"],
                   "opening": mrow["opening"], "payments": 0.0, "interest": 0.0, "principal": 0.0,
                   "extra": 0.0, "lump": 0.0, "offset_end": 0.0, "closing": 0.0, "periods": 0,
                   "cum_interest": 0.0, "months": []}
        cur["payments"] += mrow["payments"]
        cur["interest"] += mrow["interest"]
        cur["principal"] += mrow["principal"]
        cur["extra"] += mrow["extra"]
        cur["lump"] += mrow["lump"]
        cur["offset_end"] = mrow["offset_end"]
        cur["closing"] = mrow["closing"]
        cur["periods"] += mrow["periods"]
        cur["cum_interest"] = mrow["cum_interest"]
        cur["range"] = cur["first_label"] + (" – " + mrow["label"] if mrow["label"] != cur["first_label"] else "")
        cur["months"].append(mrow["month"])
    if cur is not None:
        years.append(cur)
    for yrow in years:
        yrow.pop("first_label", None)
        for key in ("payments", "interest", "principal", "extra", "lump", "opening", "closing", "offset_end"):
            yrow[key] = round(yrow[key], 2)

    # ── Headline ──────────────────────────────────────────────────────────
    total_interest = round(sum(r["interest"] for r in rows), 2)
    total_principal = round(sum(r["principal"] for r in rows), 2)
    total_extra = round(sum(r["extra"] for r in rows), 2)
    total_lump = round(sum(r["lump"] for r in rows), 2)
    payoff = date.fromisoformat(rows[-1]["date"])
    term_months = k if freq == "monthly" else months_between(start, payoff)
    first = rows[0]
    io_repayment = round(first["scheduled"], 2) if io_periods else None
    if io_periods:
        pi_rows = [r for r in rows if r["k"] == io_periods + 1]
        pi_repayment = round(pi_rows[0]["scheduled"], 2) if pi_rows else None
    else:
        pi_repayment = round(first["scheduled"], 2)
    repayment = round(first["scheduled"], 2)
    monthly_equiv = round(repayment * ppy / 12.0, 2) if ppy != 12 else None
    pool = sum(s.amount for s in splits)
    blended = sum(s.amount * s.rate0 for s in splits) / pool if pool else 0.0

    scenario = {
        "headline": {
            "repayment": repayment,
            "repayment_label": PERIOD_LABEL[freq],
            "monthly_equivalent": monthly_equiv,
            "io_repayment": io_repayment,
            "pi_repayment": pi_repayment,
            "repayment_steps": steps,
            "total_interest": total_interest,
            "total_principal": total_principal,
            "total_cost": round(total_interest + total_principal, 2),
            "total_extra": total_extra,
            "total_lump": total_lump,
            "periods": k,
            "term_months": term_months,
            "term": {"years": term_months // 12, "months": term_months % 12},
            "term_label": term_label(term_months),
            "payoff_date": payoff.isoformat(),
            "payoff_label": _label(payoff),
            "final_payment": rows[-1]["payment"],
            "blended_rate": round(blended, 6),
        },
        "years": years,
        "months": months,
        "splits": [{
            "label": s.label, "amount": s.amount, "rate_initial": s.rate0, "fixed": s.fixed,
            "fixed_years": s.fixed_years if s.fixed else None,
            "revert_rate": s.revert_rate if s.fixed else None,
            "payment_initial": s.payment_initial, "payoff_period": s.payoff_period,
            "total_interest": round(s.interest, 2),
        } for s in splits],
        "warnings": warnings,
    }
    if include_periods:
        scenario["periods"] = rows
    return scenario


# ─────────────────────────────────────────────────────────────────────────────
#  PUBLIC ENTRY POINT
# ─────────────────────────────────────────────────────────────────────────────

def _series_by_month(scn, loan_amount, n_months):
    """Balance / cumulative interest at the end of each loan month (index 0 = start)."""
    bal = [loan_amount]
    cum = [0.0]
    last_bal, last_cum = loan_amount, 0.0
    by_month = {m["month"]: m for m in scn["months"]}
    for m in range(1, n_months + 1):
        row = by_month.get(m)
        if row:
            last_bal, last_cum = row["closing"], row["cum_interest"]
        elif m > scn["months"][-1]["month"]:
            last_bal = 0.0
        bal.append(last_bal)
        cum.append(last_cum)
    return bal, cum


def calculate(inp, today=None, include_periods=True):
    """Validate, run base / current / stress scenarios and assemble the API payload."""
    errs = validate_inputs(inp or {})
    if errs:
        raise RepaymentInputError(errs)
    n = normalise(inp, today=today)

    current = amortise(n, build_scenario(n, "current"), include_periods=include_periods)
    base = amortise(n, build_scenario(n, "base"), include_periods=False)
    stress = amortise(n, build_scenario(n, "stress"), include_periods=False)

    extras_active = (n["extra_amount"] > 0 or n["lump_amount"] > 0
                     or n["offset_balance"] > 0 or n["offset_monthly"] > 0)
    savings = None
    if extras_active:
        hb, hc = base["headline"], current["headline"]
        saved_months = hb["term_months"] - hc["term_months"]
        savings = {
            "interest_saved": round(hb["total_interest"] - hc["total_interest"], 2),
            "time_saved_months": saved_months,
            "time_saved": {"years": saved_months // 12, "months": saved_months % 12},
            "time_saved_label": term_label(saved_months) if saved_months > 0 else "0 mths",
            "base_payoff_label": hb["payoff_label"],
            "new_payoff_label": hc["payoff_label"],
            "new_payoff_date": hc["payoff_date"],
            "base_total_interest": hb["total_interest"],
            "total_extra_paid": hc["total_extra"],
            "total_lump_paid": hc["total_lump"],
        }

    def col(h):
        return {"repayment": h["repayment"], "monthly_equivalent": h["monthly_equivalent"] or h["repayment"],
                "total_interest": h["total_interest"], "total_cost": h["total_cost"],
                "payoff_label": h["payoff_label"], "term_label": h["term_label"], "term_months": h["term_months"]}

    hb, hc, hs = base["headline"], current["headline"], stress["headline"]
    rows = [
        {"key": "repayment", "label": f"Repayment {PERIOD_LABEL[n['frequency']]}", "fmt": "money"},
        {"key": "monthly_equivalent", "label": "Monthly equivalent", "fmt": "money"},
        {"key": "total_interest", "label": "Total interest", "fmt": "money"},
        {"key": "total_cost", "label": "Total cost (principal + interest)", "fmt": "money"},
        {"key": "payoff_label", "label": "Payoff date", "fmt": "text"},
        {"key": "term_label", "label": "Actual term", "fmt": "text"},
    ]
    cb, cc, cs = col(hb), col(hc), col(hs)
    for r in rows:
        r["base"], r["current"], r["stress"] = cb[r["key"]], cc[r["key"]], cs[r["key"]]
    comparison = {
        "columns": ["base", "current", "stress"],
        "rows": rows,
        "stress_repayment_delta": round(hs["repayment"] - hc["repayment"], 2),
        "stress_monthly_delta": round(cs["monthly_equivalent"] - cc["monthly_equivalent"], 2),
        "stress_interest_delta": round(hs["total_interest"] - hc["total_interest"], 2),
        "interest_vs_base": round(hc["total_interest"] - hb["total_interest"], 2),
        "months_vs_base": hc["term_months"] - hb["term_months"],
    }

    n_months = max(base["months"][-1]["month"], current["months"][-1]["month"], stress["months"][-1]["month"])
    labels = ["Start"] + [_label(_add_months(n["start"], m)) for m in range(1, n_months + 1)]
    bb, ib = _series_by_month(base, n["loan_amount"], n_months)
    bc, ic = _series_by_month(current, n["loan_amount"], n_months)
    bs, is_ = _series_by_month(stress, n["loan_amount"], n_months)
    series = {
        "labels": labels,
        "year_ticks": list(range(0, n_months + 1, 12)),
        "balance": {"base": bb, "current": bc, "stress": bs},
        "cum_interest": {"base": ib, "current": ic, "stress": is_},
        "years": {
            "labels": [f"Yr {y['year']}" for y in current["years"]],
            "principal": [y["principal"] for y in current["years"]],
            "interest": [y["interest"] for y in current["years"]],
        },
    }

    meta = {
        "engine_version": ENGINE_VERSION,
        "frequency": n["frequency"],
        "periods_per_year": n["ppy"],
        "period_label": PERIOD_LABEL[n["frequency"]],
        "period_noun": PERIOD_NOUN[n["frequency"]],
        "basis": n["basis"],
        "start_date": n["start_date"],
        "start_label": _label(n["start"]),
        "total_months": n["total_months"],
        "n_periods_contractual": n["n_contract"],
        "io_months": n["io_months"],
        "extras_active": extras_active,
        "rate_change_active": n["rate_change_bps"] != 0,
        "splits_enabled": n["splits_enabled"],
        "stress_bps": STRESS_BPS,
        "stress_toggle": n["stress"],
    }
    for scn in (base, stress):          # headline figures only; month/year tables are the current scenario's
        scn.pop("months", None)
        scn.pop("years", None)
    return {"meta": meta, "current": current, "base": base, "stress": stress,
            "savings": savings, "comparison": comparison, "series": series}
