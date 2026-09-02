# Repayment Modeller

A full amortisation and scenario tool that sits alongside the Property Investment
Analyser on the same Flask app and Render service.

| | |
|---|---|
| Route | `/?calc=repayment-model` |
| Embed variant | `/?calc=repayment-model&embed=1` |
| Retired route | `/?calc=repayments` → **301** to the route above (other query params are carried across) |
| Engine | `repayment_engine.py` (pure Python, stdlib only) |
| PDF report | `repayment_pdf.py` (reportlab; same chrome as the Property Model report) |
| API | `GET /api/repayment/defaults`, `POST /api/repayment/calculate`, `POST /api/repayment/export_pdf` |
| Frontend | `templates/repayment_model.html` (same vendored Tailwind / Chart.js / Manrope as the Property Model) |
| Tests | `pytest tests -q` → `tests/test_repayment_engine.py` |

## What changed from the old Loan Repayments calculator

The old tab in the static calculator suite gave one number from a closed-form formula.
This tool runs a period-by-period ledger and models the loan the way a lender does.

| Old calculator | Repayment Modeller |
|---|---|
| Offset balance was **subtracted from the principal** | Offset reduces only the balance interest is charged on, capped at the loan balance; principal and the scheduled repayment are unchanged |
| Offset saving was a fudge (`min(offset × rate × term × 0.65, interest × 0.35)`) | Interest and time saved come from the actual schedule versus the base loan |
| Extra repayments approximated with a growth loop | Extras and lump sums reduce principal in the period they land and shorten the term; the scheduled repayment stays fixed |
| Interest-only treated as IO for the whole term | IO for the chosen years, then P&I recalculated over the **remaining** term |
| No schedule, no charts beyond a balance line | Annual schedule expandable to months, balance / principal-vs-interest / cumulative-interest charts |
| Nothing to keep or send | Branded **PDF report** (cover, summary, inputs, charts, comparison, schedule, compliance page) that a client can keep or a broker can send, with an optional "Prepared for" name that is never stored or put in the link |
| No splits, no rate scenarios | Up to two splits (fixed with revert, or variable), ±bps rate change from a chosen month, APRA +3.00% stress column |
| Inputs lost on reload | Every input lives in the URL, so a scenario is a shareable link |
| Dead booking link (`calendly.com/stride-loans`) | Live link (`calendly.com/strideloans-info/30min`) with UTM tags, shown after results, no gating |
| No attribution, no NCCP wording | Persistent disclaimer and the Stride Loans credit-representative footer |

Nothing here shows a comparison rate: that is a regulated presentation that needs a defined
fee set and is deliberately out of scope.

## How the maths works

* Per-period rate = annual rate ÷ periods per year (12 / 26 / 52). No effective-annual conversion.
* P&I repayment = `P·r·(1+r)^n / ((1+r)^n − 1)`; `P / n` when the rate is 0%.
* The scheduled repayment is only re-set at contractual events (IO → P&I revert, fixed rate
  ending, the rate-change scenario) and always over the remaining *contractual* term, so
  extras shorten the term rather than lowering the repayment.
* The final repayment is the residual balance plus that period's interest. A residual smaller
  than 1% of a repayment (cent-rounding drift) is absorbed into the last regular repayment.
* **Fortnightly / weekly basis.** "Half of monthly" (default) pays half the monthly P&I amount
  each fortnight (a quarter each week) with interest accruing at annual/26 or annual/52, which
  is why it pays the loan off years early. "Even split" is the pure per-period annuity, which
  lands exactly on the contractual term. Both are labelled in the UI.
* Periods sit on equal fractions of a month (26 fortnights = 12 months exactly), so the payoff
  date and the term shown always agree.
* Splits are amortised independently and aggregated. Extras, lump sums and the offset go to the
  variable split first (pro rata if both are the same kind); if both are fixed they go to split 1
  and a warning is shown.
* Timing inputs (extra start, lump sum, rate change) are loan **months**, so changing the
  frequency never moves an event.
* Stress test = every rate in force (including fixed and revert rates) + 300 bps.

## Verification against public calculators (2 September 2026)

Figures below were read from the live calculators in a headless browser with the same inputs
and compared with `repayment_engine.calculate`.

| Scenario | CommBank | MoneySmart (ASIC) | Repayment Modeller |
|---|---|---|---|
| $600k, 6.00%, 30y, monthly P&I | $3,598/mth, total $1,295,030, interest $695,030 | $3,597/mth, total $1,295,029 | $3,597.30, total $1,295,031, interest $695,031 |
| same, fortnightly | $1,661/fn, interest $693,293 (monthly × 12/26) | $1,659/fn, total $1,294,408 (per-period annuity) | Even split: $1,659.50, total $1,294,406 · Half of monthly: $1,798.65, 24 yrs 6 mths, interest $546,159 |
| same, weekly | $831/wk, interest $692,548 (monthly × 12/52) | $830/wk, total $1,294,142 | Even split: $829.58, total $1,294,138 · Half of monthly: $899.33, 24 yrs 6 mths |
| same + $200/mth extra | total $1,188,337, interest $588,337, term cut 3 yrs 11 mths | $3,797/mth: 26 yrs 2 mths, total $1,188,470 | total $1,188,338, interest $588,338, 26 yrs 1 mth (3 yrs 11 mths sooner) |
| same, IO 5 yrs then P&I | $3,000 then $3,866; total $1,339,743, interest $739,743 | n/a | $3,000.00 then $3,865.81; total $1,339,742, interest $739,742 |
| $500k, 5.50%, 25y, monthly | $3,071/mth, total $921,132, interest $421,132 | | $3,070.44, total $921,131, interest $421,131 |
| MoneySmart "repay sooner": $1,799/fn, $899/wk, $1,660/fn on $600k at 6% | | 24 yrs 6 mths / $1,145,873; 24 yrs 7 mths / $1,146,027; 30 yrs / $1,293,704 | same repayments through the engine's loop: $1,145,873; $1,146,027; $1,293,704 (exact) |

CommBank's interest-only repayment table (principal remaining by years left) matches the
engine's monthly balances within $1 once you allow for CommBank snapshotting each row one
repayment later than the loan-year boundary.

Conventions differ between calculators for non-monthly repayments: MoneySmart uses the exact
per-period annuity (our **Even split**), CommBank uses the monthly repayment × 12/26 or × 12/52
(about $0.80 a fortnight more than the annuity, so it finishes a month early), and many broker
calculators use half the monthly repayment (our **Half of monthly**, the default). All three
charge interest at annual ÷ 26 or ÷ 52 per period; only the instalment amount differs.

## URL keys

Only values that differ from the defaults are written. `calc`, `embed` and any UTM parameters
are preserved.

| Key | Input | Key | Input |
|---|---|---|---|
| `amt` | loan amount | `extra`, `extrafrom` | extra repayment, start month |
| `rate` | rate % p.a. (e.g. `6.25`) | `lump`, `lumpm` | lump sum, month |
| `yrs`, `mos` | term years / months | `off`, `offm` | offset balance, monthly contribution |
| `freq` | `m` / `f` / `w` | `splits` | `1` when splits are on |
| `type` | `pi` / `io` | `s1a s1r s1f s1fy s1rv` | split 1 amount, rate %, fixed, fixed years, revert % (`s2…` for split 2) |
| `io` | IO years | `bps`, `bpsm` | rate change (signed bps), from month |
| `basis` | `half` / `ann` | `stress` | `1` when the stress column is on |
| `start` | loan start `YYYY-MM` | `tab` | `ov` / `am` / `cmp` |
| `mode` | `adv` for the Advanced view (Quick is the default; a link carrying any advanced key opens Advanced automatically) | | |

## PDF report

The **PDF** button (sidebar, and on the Amortisation tab) posts the current inputs to
`/api/repayment/export_pdf` and downloads `repayment-report.pdf`. The dialog takes an optional
"Prepared for" name: it appears on the cover and in the PDF metadata only, is capped at 60
characters, and is never stored on the server or written to the share link. The report contains
the summary tiles, the inputs used, the three charts, the base / scenario / stress comparison, the
loan splits (when used), the annual amortisation schedule, and an "Important information" page with
the disclaimer, calculation notes and attribution.

## Embedding in Framer

Add an **Embed** element with this HTML. The iframe reports its height, so set `scrolling="no"`
and let the parent size it. The embed opens in the **Quick** view (core inputs, four headline
cards, balance chart, CTA); visitors can switch to Advanced, or add `&mode=adv` to the `src` to
open the full modeller by default.

```html
<iframe id="stride-rm" title="Stride Loans repayment modeller"
  src="https://tools.stride.loans/?calc=repayment-model&embed=1" scrolling="no"
  style="width:100%;height:900px;border:0;display:block"></iframe>
<script>
(function () {
  var f = document.getElementById('stride-rm');
  var q = location.search.slice(1);
  if (q) f.src += '&' + q;                                   /* forward a shared scenario */
  addEventListener('message', function (e) {
    var d = e.data || {};
    if (e.source !== f.contentWindow || d.calc !== 'repayment-model') return;
    if (d.type === 'stride:resize') f.style.height = Math.ceil(d.height) + 'px';
    if (d.type === 'stride:state') history.replaceState(null, '', d.query ? '?' + d.query : location.pathname);
  });
})();
</script>
```

Messages the page sends (no user data is ever included):

| `type` | When | Payload |
|---|---|---|
| `stride:ready` | after the first render | `{calc}` |
| `stride:resize` | ResizeObserver on the document, page load, tab changes | `{calc, height}` |
| `stride:state` | after every recalculation | `{calc, query}` — the scenario's query string (scenario keys and `tab` only, never `calc`/`embed`) |

Flask sets no `X-Frame-Options` / CSP headers. If you ever add `frame-ancestors`, list the
Framer domain.

## Compliance

General information only. Results are estimates based on the figures entered, do not account
for fees, charges or lender-specific policy, and do not constitute credit assistance or a credit
quote under the NCCP Act. No product recommendations, no lender names, no advertised rates and
no comparison rate. Footer attribution matches the Property Model. The single call-to-action is a
non-blocking link to book a call; there is no email capture.
