"""
Builds "User Guide.pdf" — the comprehensive end-user guide to the
Australian Investment Property Analyser.

Run:  python build_user_guide.py
"""
import os
import time

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (BaseDocTemplate, Frame, KeepTogether, NextPageTemplate,
                                PageBreak, PageTemplate, Paragraph, Spacer, Table,
                                TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents

VERSION = "2.0 (post 2026-27 Federal Budget)"
NAVY = colors.HexColor("#0D1B2A")
TEAL = colors.HexColor("#1B7F79")
GOLD = colors.HexColor("#C9A84C")
GREY = colors.HexColor("#5B6B7B")
LINE = colors.HexColor("#D8E0E8")
FILL = colors.HexColor("#F4F7FA")

SS = getSampleStyleSheet()
ST = {
    "title": ParagraphStyle("t", parent=SS["Title"], fontSize=26, leading=32, textColor=NAVY),
    "subtitle": ParagraphStyle("st", parent=SS["Normal"], fontSize=12, leading=16,
                               textColor=GREY, spaceAfter=6),
    "h1": ParagraphStyle("h1", parent=SS["Heading1"], fontSize=16, leading=20, textColor=NAVY,
                         spaceBefore=18, spaceAfter=6),
    "h2": ParagraphStyle("h2", parent=SS["Heading2"], fontSize=12, leading=15, textColor=TEAL,
                         spaceBefore=12, spaceAfter=4),
    "body": ParagraphStyle("b", parent=SS["Normal"], fontSize=9.5, leading=13.5, spaceAfter=5),
    "bullet": ParagraphStyle("bl", parent=SS["Normal"], fontSize=9.5, leading=13.5,
                             leftIndent=14, bulletIndent=4, spaceAfter=2.5),
    "note": ParagraphStyle("n", parent=SS["Normal"], fontSize=8.8, leading=12, textColor=GREY,
                           leftIndent=8, spaceAfter=5),
    "cell": ParagraphStyle("c", parent=SS["Normal"], fontSize=8, leading=10.5),
    "cellb": ParagraphStyle("cb", parent=SS["Normal"], fontSize=8, leading=10.5,
                            fontName="Helvetica-Bold", textColor=NAVY),
    "cellw": ParagraphStyle("cw", parent=SS["Normal"], fontSize=8.2, leading=10.5,
                            fontName="Helvetica-Bold", textColor=colors.white),
    "toch1": ParagraphStyle("toc1", fontSize=10.5, leading=16, fontName="Helvetica-Bold",
                            textColor=NAVY),
    "toch2": ParagraphStyle("toc2", fontSize=9, leading=13, leftIndent=14, textColor=GREY),
}


class GuideDoc(BaseDocTemplate):
    """Doc template that feeds H1/H2 headings into the table of contents."""

    def afterFlowable(self, fl):
        if isinstance(fl, Paragraph):
            if fl.style.name == "h1":
                self.notify("TOCEntry", (0, fl.getPlainText(), self.page))
            elif fl.style.name == "h2":
                self.notify("TOCEntry", (1, fl.getPlainText(), self.page))


def footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(GREY)
    canvas.drawString(2 * cm, 1.1 * cm, "Australian Investment Property Analyser — User Guide")
    canvas.drawRightString(A4[0] - 2 * cm, 1.1 * cm, f"Page {doc.page}")
    canvas.setStrokeColor(LINE)
    canvas.line(2 * cm, 1.45 * cm, A4[0] - 2 * cm, 1.45 * cm)
    canvas.restoreState()


def h1(t):
    return Paragraph(t, ST["h1"])


def h2(t):
    return Paragraph(t, ST["h2"])


def p(t):
    return Paragraph(t, ST["body"])


def note(t):
    return Paragraph(t, ST["note"])


def bullets(items):
    return [Paragraph(f"•  {i}", ST["bullet"]) for i in items]


def tbl(header, rows, widths):
    data = [[Paragraph(h, ST["cellw"]) for h in header]]
    for r in rows:
        data.append([Paragraph(str(c), ST["cell"]) for c in r])
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, FILL]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
    ]))
    return t


def input_table(rows):
    return tbl(["Input", "Default", "What it does"], rows, [4.2 * cm, 2.2 * cm, 10.6 * cm])


story = []

# ── Cover ────────────────────────────────────────────────────────────────────
story += [
    Spacer(1, 4.2 * cm),
    Paragraph("Australian Investment<br/>Property Analyser", ST["title"]),
    Spacer(1, 0.5 * cm),
    Paragraph("User Guide &amp; Reference Manual", ST["subtitle"]),
    Paragraph(f"Version {VERSION}", ST["subtitle"]),
    Paragraph(time.strftime("Prepared %d %B %Y"), ST["subtitle"]),
    Spacer(1, 1.4 * cm),
    p("A full-featured analysis tool for Australian residential property investors: "
      "after-tax cashflow, institutional returns metrics, the complete post-Budget tax "
      "engine (negative-gearing reform, CGT indexation and the 30% minimum tax), land tax, "
      "multi-property portfolio modelling with equity recycling, stress testing, Monte Carlo "
      "simulation and rent-vs-buy analysis."),
    Spacer(1, 7 * cm),
    note("This tool and guide are for educational and illustrative purposes only. They do not "
         "constitute financial, taxation, investment or legal advice. Always consult a "
         "registered tax agent and licensed financial adviser before making investment decisions."),
    PageBreak(),
]

# ── Table of contents ────────────────────────────────────────────────────────
toc = TableOfContents()
toc.levelStyles = [ST["toch1"], ST["toch2"]]
# Same look as h1 but a different style name, so it doesn't list itself in the TOC.
contents_hdr = Paragraph("Contents", ParagraphStyle("h1toc", parent=ST["h1"]))
story += [contents_hdr, toc, PageBreak()]

# ── 1. Getting started ───────────────────────────────────────────────────────
story += [
    h1("1. Getting Started"),
    h2("1.1 What you need"),
    *bullets([
        "A Windows PC with <b>Python 3.10+</b> installed (tick “Add Python to PATH” during install — "
        "download from python.org if you don't have it).",
        "A modern browser (Chrome or Edge recommended).",
        "No internet connection is required once installed — all assets are bundled.",
    ]),
    h2("1.2 Launching the dashboard"),
    p("Double-click <b>Open Dashboard.bat</b> in the model folder. A console window opens, checks "
      "dependencies (the first run may take a minute), starts the server and opens your browser "
      "automatically. The window prints the exact address, e.g.:"),
    note("Dashboard:  http://localhost:5000"),
    *bullets([
        "<b>Keep the console window open</b> while you use the dashboard — closing it stops the server.",
        "If the browser doesn't open by itself, copy the printed link into Chrome/Edge.",
        "If it prints port <b>5001</b> (or higher) instead of 5000, something else on your PC is using "
        "5000 — always use the link the window prints.",
        "To stop: close the window or press Ctrl+C.",
    ]),
    h2("1.3 Five-minute quick start"),
    *bullets([
        "1. In the left sidebar, open <b>Property Details</b> and enter the purchase price, state and "
        "whether the property is New or Established.",
        "2. Under <b>Finance</b>, set your deposit % and interest rate. Under <b>Rental &amp; Income</b>, "
        "set the weekly rent.",
        "3. Under <b>Investors</b>, enter each owner's salary — negative gearing and CGT are computed "
        "at your actual tax brackets, not an approximation.",
        "4. Every keystroke recalculates automatically. Read the <b>KPI strip</b> at the top (weekly "
        "holding cost, IRR, negative-gearing saving) and the coloured <b>health flags</b> below it.",
        "5. Work through the tabs left to right — each is explained in Section 4.",
    ]),
    p("Use <b>💾 Save</b> in the sidebar to keep a scenario, <b>⬇ PDF</b> for a report, and "
      "<b>⬇ XLSX</b> to take the full 30-year numbers to Excel."),
]

# ── 2. Inputs reference ─────────────────────────────────────────────────────
story += [
    h1("2. Input Reference (the left sidebar)"),
    p("Every input recalculates the model instantly. Defaults are a realistic starting point — "
      "the model is most useful once the inputs describe <i>your</i> deal. Values outside sensible "
      "ranges are rejected with a message."),

    h2("2.1 Property Details"),
    input_table([
        ["State", "VIC", "Drives stamp duty and land tax schedules (all 8 states/territories)."],
        ["Status (New/Established)", "Established", "Critical after the 2026-27 Budget: new builds keep full "
         "negative gearing and may elect the old 50% CGT discount; established purchases after 12 May 2026 "
         "have losses quarantined from FY2027-28 (see Section 5)."],
        ["Purchase Price", "$750,000", "Contract price. Drives duty, loan, yields and growth."],
        ["Year / Month of Purchase", "Today", "Sets the calendar timeline: which tax brackets apply each year "
         "and whether you're before or after the 7:30pm 12 May 2026 grandfathering cutoff."],
        ["Hold Period", "10 yrs", "Default analysis horizon (the sale-year slider can override)."],
        ["First Home Buyer / Foreign", "Off", "First home duty concession (only if you live there first, so not "
         "for a property rented out from settlement) / foreign purchaser surcharge."],
    ]),

    h2("2.2 Finance"),
    input_table([
        ["Deposit %", "20%", "Cash deposit. Below 20% triggers an LMI premium estimate."],
        ["Capitalise LMI into Loan", "Off", "Adds the LMI premium to the loan (the usual arrangement) instead "
         "of paying it in cash — less cash in, more interest, higher true LVR."],
        ["Loan Type / IO Period", "Interest Only, 5 yrs", "IO then principal-and-interest, or P&amp;I throughout."],
        ["Interest Rate / Term", "6.25% / 30 yrs", "Variable rate and loan term."],
        ["Fixed Period / Fixed Rate", "0 yrs / 6.5%", "Fix for N years, then revert to the variable rate."],
        ["Rate Spike Year / Rate", "Off", "Model a rate shock from a chosen year onward."],
        ["Offset Balance", "$0", "Reduces interest-bearing balance."],
        ["Deduct Borrowing Costs", "On", "LMI + establishment costs deducted over 5 years (s25-25) — a tax "
         "deduction only; the cash was spent at settlement."],
    ]),

    h2("2.3 Rental &amp; Income"),
    input_table([
        ["Weekly Rent", "$600", "Starting rent; grows at Rent Growth."],
        ["Occupancy %", "96%", "General vacancy allowance applied to every year."],
        ["Re-letting Weeks", "0", "Extra weeks of lost rent at each tenancy turnover (every Avg Tenancy years — "
         "years 4, 7, 10… on the default 3-year tenancy)."],
        ["Letting Fee (weeks rent)", "0", "Agent's re-letting fee in turnover years (tax-deductible)."],
        ["Rent Growth", "3.5%", "Annual rent growth."],
        ["Rent if Renting", "$0", "For the Buy-vs-Rentvest comparison (0 = ignore)."],
    ]),

    h2("2.4 Expenses"),
    p("Council rates, water, insurance, body corporate, pest, advertising, gardening and other lines "
      "all grow with inflation. Management fee is a % of rent collected. Two items deserve care:"),
    *bullets([
        "<b>Repairs (deductible) vs Capital Improvements</b>: genuine repairs are immediately deductible; "
        "capital improvements are instead depreciated (Div 43/40) and added to the CGT cost base. If you "
        "leave both at 0, the single legacy “Repairs &amp; Maint.” line is used as fully deductible.",
        "<b>Land Tax (manual)</b>: only used when you have NOT entered a Land Value in the Structure &amp; "
        "Land Tax section. Enter a Land Value and the model computes the correct progressive state land "
        "tax for you each year instead.",
    ]),

    h2("2.5 Structure &amp; Land Tax"),
    input_table([
        ["Ownership Structure", "Individual", "Individual / SMSF / Trust / Company. Drives the CGT discount "
         "(50% / 33⅓% / 50% / none), the tax rate (marginal / 15% / beneficiary / 30-25%), whether rental "
         "losses offset salaries now or are quarantined, and land-tax thresholds."],
        ["Land Value", "$0", "Unimproved land value. When set, annual land tax is computed from the state's "
         "progressive schedule (and grown with the property). Also reported as the land-to-asset ratio."],
        ["Absentee/Foreign Owner", "Off", "Adds the state absentee land-tax surcharge."],
    ]),

    h2("2.6 Depreciation"),
    input_table([
        ["Construction Cost (Div 43)", "$200,000", "Capital works claimed at 2.5%/yr for 40 years (needs a "
         "QS report). Div 43 claimed reduces the CGT cost base at sale — the model handles this."],
        ["Plant &amp; Equipment (Div 40)", "$18,000", "Depreciated over its life (prime cost or diminishing "
         "value). Not claimable on second-hand residential property (post-May 2017 rule) — but NEW plant "
         "you install (e.g. in a renovation) still is."],
    ]),

    h2("2.7 Investors &amp; Co-Ownership"),
    input_table([
        ["Inv 1 / Inv 2 Income", "$120k / $85k", "Each owner's other taxable income. All tax is computed at "
         "real brackets, per financial year, with salaries growing at the Salary Growth rate."],
        ["HECS / Private Health", "Off / On", "HELP repayments and the Medicare Levy Surcharge."],
        ["Concessional Super", "$0", "Triggers Division 293 (extra 15%) for incomes above $250k."],
        ["Ownership / Inv 1 %", "Tenants in Common, 50%", "Income, deductions and CGT split by ownership share. "
         "The Co-Ownership tab finds the tax-optimal split."],
    ]),

    h2("2.8 Growth &amp; Sale"),
    input_table([
        ["Capital Growth", "6%", "Annual property value growth."],
        ["Inflation", "3%", "Grows expenses; also the CPI proxy for post-2027 CGT cost-base indexation."],
        ["Salary Growth", "3%", "Grows both investors' wages — marginal rates drift up through the brackets "
         "over the hold, which the model prices into gearing benefits and the CGT rate at sale."],
        ["Agent Fee / Other Costs", "2.5% / $3,000", "Selling costs at exit."],
        ["Target Sale Year", "10", "The analysis exit year (slider on the Tax tab to test others)."],
    ]),

    h2("2.9 Valuation &amp; Returns"),
    input_table([
        ["Terminal Value Method", "Growth", "How the exit price is set: pure growth, an exit yield (cap rate "
         "on final-year net operating income), or a blend. The implied exit cap rate is always reported as a "
         "sanity check on the growth assumption."],
        ["Benchmark (ETF/Super)", "7.5%", "The opportunity-cost alternative. Compared AFTER TAX: the "
         "distribution part (Benchmark Dist. Yield, 2%) is taxed annually at your marginal rate; growth is "
         "taxed on sale under the same CGT rules as the property."],
        ["Market Value at Purchase", "$0", "If you bought below market, enter true value — day-one equity and "
         "the manufactured-value premium are reported."],
    ]),

    h2("2.10 Header buttons &amp; scenarios"),
    *bullets([
        "<b>↺ Reset</b> — back to defaults.  <b>🔗 Share</b> — copies a link that encodes every input.",
        "<b>⬇ PDF</b> — a summary report.  <b>⬇ XLSX</b> — full Excel workbook: Inputs, 30-year Cashflow "
        "(incl. NOI, cap rate, DSCR), per-year Tax Schedule for both investors, and the CGT Worksheet.",
        "<b>💾 Save / dropdown / 🗑</b> — save the current inputs as a named scenario, reload it any time, "
        "or delete it. Scenarios persist on disk between sessions.",
    ]),
    PageBreak(),
]

# ── 3. Reading the headline numbers ─────────────────────────────────────────
story += [
    h1("3. Reading the Headline Numbers"),
    h2("3.1 The KPI strip"),
    p("Always visible at the top: purchase metrics (price, loan, LVR, cash invested), year-1 yields, "
      "the combined negative-gearing saving, weekly holding cost, and the projected result at sale "
      "(sale price, after-tax capital gain, IRR, total return)."),
    h2("3.2 Health flags"),
    p("Colour-coded checks under the KPIs: LVR and LMI warnings, gross-yield floors, gearing status, "
      "IO-period scrutiny, DSCR self-funding status, serviceability pressure, and reminders such as "
      "restricted Div 40 on second-hand property. Red = act, amber = check, green = fine."),
    h2("3.3 Returns &amp; Valuation Rigour (Overview tab)"),
    tbl(["Metric", "Meaning"], [
        ["IRR — Levered", "The geared return on your actual cash, after tax — the headline number."],
        ["IRR — Unlevered", "What the asset itself earns with no debt. The gap between the two is the "
         "leverage contribution — how much the loan adds (or subtracts, when rates exceed asset returns)."],
        ["IRR — Real", "Levered IRR after inflation — the purchasing-power return."],
        ["Equity Multiple (MOIC)", "Total dollars back ÷ total dollars in. 2.0× doubles your money."],
        ["Cash-on-Cash", "A year's after-tax cashflow ÷ cash invested — the income yield on your equity."],
        ["Income vs Capital split", "How much of the total profit came from rent vs growth. Heavily "
         "capital-weighted deals depend on the growth assumption holding."],
        ["Yield on Cost", "Stabilised net rent ÷ all-in cost. Compare to the market yield — the gap is "
         "value you manufactured by buying/renovating well."],
        ["Implied Exit Cap Rate", "The rental yield your assumed sale price implies. If it is far below "
         "today's yields, the growth assumption is doing a lot of work — treat with caution."],
        ["vs Index (ETF/Super)", "Terminal wealth vs putting the same cash in the benchmark, both after "
         "tax. The honest answer to “should I just buy the index?”"],
    ], [4.6 * cm, 12.4 * cm]),
    PageBreak(),
]

# ── 4. The tabs ──────────────────────────────────────────────────────────────
story += [
    h1("4. The Tabs, One by One"),
    h2("4.1 Overview"),
    p("The 30-year wealth build (equity + banked cashflow), a year-1 income-vs-outgoings bar, equity "
      "milestones (LVR thresholds, usable-equity marks), the investment summary grid and the Returns "
      "&amp; Valuation Rigour card described above."),

    h2("4.2 Cashflow"),
    *bullets([
        "<b>After-Tax Cash Flow</b> chart — your yearly out-of-pocket (or income) in annual, monthly or "
        "weekly view, with the tax saving overlaid.",
        "<b>Debt Coverage</b> chart — DSCR (net operating income ÷ debt service), ICR (NOI ÷ interest) and "
        "a stressed DSCR at +3% against the red 1.0 line. Below 1.0 the rent doesn't cover the debt and "
        "salary funds the gap — normal early on for geared residential; watch how quickly it climbs.",
        "<b>30-Year table</b> — every year: rent, expenses, NOI, cap rate, interest, DSCR, taxable result, "
        "tax saving, after-tax cashflow, value, loan, equity, LVR and usable equity.",
    ]),

    h2("4.3 Tax &amp; CGT"),
    *bullets([
        "<b>Regime banner</b> — which financial-year brackets apply across your hold and whether the "
        "2026-27 Budget reforms hit this property or it is grandfathered.",
        "<b>Old vs New Regime card</b> — the dollar impact of the Budget reforms on THIS deal: lifetime "
        "negative-gearing benefit and after-tax capital gain under pre-Budget rules vs current law.",
        "<b>Year-1 tax position</b> per investor — tax with and without the property, the saving per week, "
        "and the PAYG withholding variation you could apply for.",
        "<b>Per-Year Tax Table</b> — every year: taxable income (salary grown + rental result), tax, "
        "Medicare, MLS, HELP, Div 293, effective and marginal rates, and the true gearing benefit "
        "(tax without minus tax with — computed at real brackets, not a flat rate).",
        "<b>CGT Waterfall &amp; Worksheet</b> — sale price down to after-tax gain, including Div 43 "
        "cost-base reduction, Div 40 recapture, the pre/post-1-July-2027 gain split, indexation, the 30% "
        "minimum tax, carried-forward losses applied, and the new-build election.",
        "<b>Carried-Forward Loss Schedule</b> — appears when losses are quarantined (entity structures, or "
        "established property bought after the Budget cutoff): watch losses build, be absorbed by later "
        "rental profits, and offset the capital gain at sale.",
        "<b>What-if sale slider</b> and the full depreciation schedule.",
    ]),

    h2("4.4 Co-Ownership"),
    p("Tests every ownership split from 5/95 to 95/5 and recommends the combination that minimises "
      "lifetime tax (gearing benefits at each owner's bracket now vs CGT at sale). One click applies "
      "the optimal split. Includes the PAYG variation figures per owner."),

    h2("4.5 Scenarios"),
    p("Four preset economies — Bear, Base, Bull and Rate Spike — re-run the whole model and compare "
      "wealth curves. The Monte Carlo card runs 1,000 randomised simulations (growth, rates, rent, "
      "vacancy) and shows the P10/P50/P90 range of your after-tax gain — the P10 line is the "
      "realistic downside."),

    h2("4.6 Portfolio"),
    *bullets([
        "Model several properties bought over time. Property 1 mirrors your sidebar; add more with "
        "their own price, rent, year and deposit source.",
        "<b>Equity recycling</b> — set a later property's deposit source to “Released equity” and it is "
        "funded from earlier properties' usable equity (raising their loans) instead of new cash, so "
        "portfolio returns reflect true out-of-pocket money.",
        "Consolidated wealth, debt and blended LVR curves; portfolio IRR (dated cashflows, tax pooled "
        "correctly across properties per investor); land tax aggregated per owner per state — the "
        "progressive scale on total holdings, which per-property calculators understate.",
        "<b>Velocity</b> — how many properties you could acquire over the horizon given starting cash, "
        "equity growth and APRA-style serviceability, and which constraint binds.",
        "<b>Correlated Monte Carlo</b> — all properties share each simulation's rate/growth shock (real "
        "portfolios move together), giving honest downside numbers and probability of loss.",
    ]),

    h2("4.7 Risk &amp; Structure"),
    *bullets([
        "<b>Stress tests</b> — five named shocks with PASS/FAIL: rates +3%, value −20%, a 12-week "
        "vacancy, rent −10%, and a GFC-style combination. Pass requires the weekly holding cost to stay "
        "manageable and equity to stay positive after the shock.",
        "<b>Buy vs Rentvest</b> — property wealth vs investing the deposit and every holding-cost dollar "
        "in the after-tax benchmark, with the crossover year.",
        "<b>Structure card</b> — the tax profile of your chosen ownership structure.",
    ]),

    h2("4.8 Deep Analytics"),
    p("Four two-way sensitivity heat-maps (growth × rates, rent × rates, deposit × rates, split × sale "
      "year), the NPV-vs-discount-rate curve, equity-vs-interest build, yield trajectories and the "
      "cumulative break-even chart."),
    PageBreak(),
]

# ── 5. Tax engine reference ──────────────────────────────────────────────────
story += [
    h1("5. The Tax Engine (what's implemented)"),
    h2("5.1 Income tax — year-aware brackets"),
    p("Every projection year is taxed under the schedule legislated for that financial year:"),
    tbl(["Financial year", "Brackets (resident)"], [
        ["FY2024-25 &amp; FY2025-26", "0% to $18,200 · 16% to $45,000 · 30% to $135,000 · 37% to $190,000 · 45% above"],
        ["FY2026-27", "Bottom bracket falls to 15%"],
        ["FY2027-28 onward", "Bottom bracket falls to 14%"],
    ], [4.6 * cm, 12.4 * cm]),
    p("Plus: 2% Medicare levy with the low-income shade-in, Medicare Levy Surcharge tiers (no private "
      "health), HELP/HECS repayment rates, LITO, and Division 293 (extra 15% on concessional super "
      "contributions once income exceeds $250k)."),

    h2("5.2 The 2026-27 Budget property reforms"),
    p("Announced 7:30pm AEST 12 May 2026; operative 1 July 2027. The model applies these "
      "automatically from your purchase date and New/Established status:"),
    tbl(["Your situation", "Negative gearing", "CGT at sale"], [
        ["Bought before 12 May 2026", "Grandfathered — losses offset salaries indefinitely",
         "Gain to 1 Jul 2027 keeps the 50% discount; gain after is measured from an inflation-indexed cost "
         "base, with a minimum tax of 30%"],
        ["New build (any date)", "Full negative gearing retained",
         "May ELECT the better of the old 50% discount or the new indexation method — the model picks "
         "the cheaper automatically"],
        ["Established, bought after 12 May 2026", "From FY2027-28 losses are QUARANTINED — deductible "
         "only against rental income or property capital gains; excess carries forward",
         "New method on post-2027 gains; stored losses come off the gain at sale (the part to 1 Jul 2027 "
         "first, then the rest, both before any discount)"],
    ], [4.2 * cm, 6 * cm, 6.8 * cm]),
    note("The Old-vs-New card on the Tax tab quantifies exactly what the reforms cost (or don't) for "
         "your specific deal."),

    h2("5.3 Other tax treatments"),
    *bullets([
        "<b>Stamp duty</b> — investor scales for all 8 states/territories as at December 2026, first-home-buyer "
        "concession and foreign purchaser surcharge (simplified to the main residential schedules).",
        "<b>Land tax</b> — 2026-27 scales per state incl. trust/company scales and "
        "absentee surcharges; portfolios aggregate each owner's holdings per state before assessing, "
        "as the law does.",
        "<b>Depreciation</b> — Div 43 capital works (2.5%, 40 yrs, reduces CGT cost base) and Div 40 "
        "plant (prime cost / diminishing value, second-hand restrictions, new-plant carve-out).",
        "<b>Borrowing costs</b> — LMI + establishment deducted straight-line over 5 years (s25-25).",
        "<b>Ownership structures</b> — individual, SMSF (15%, 33⅓% discount kept after 2027), trust and company "
        "(30%/25%, no discount or indexation), with losses kept in the entity and carried forward. SMSFs "
        "cannot take out new loans for residential property from 10 August 2026.",
        "<b>Tax on the gain</b> — the gain is added to your other income in the sale year, so a large gain "
        "moves up through the brackets.",
        "<b>CGT mechanics</b> — Div 43 cost-base reduction, Div 40 balancing charge at marginal rate, "
        "renovation capex added to cost base, carried losses offset at sale.",
    ]),
    PageBreak(),
]

# ── 6. Glossary ──────────────────────────────────────────────────────────────
story += [
    h1("6. Glossary"),
    tbl(["Term", "Meaning"], [
        ["LVR", "Loan-to-value ratio. Above 80% usually triggers LMI."],
        ["LMI", "Lenders Mortgage Insurance — protects the lender, paid by you."],
        ["NOI", "Net operating income: rent minus cash running costs, before debt and depreciation."],
        ["Cap rate", "NOI ÷ property value — the property's underlying income yield."],
        ["DSCR / ICR", "NOI ÷ total debt service / NOI ÷ interest. Below 1.0 = rent alone doesn't cover it."],
        ["Negative gearing", "Rental losses reducing tax on your other income."],
        ["Quarantined losses", "Losses that can't touch your salary — held over for rental profits or the "
         "capital gain at sale."],
        ["Div 43 / Div 40", "Building depreciation / fixtures-and-fittings depreciation."],
        ["CGT discount", "50% of the gain tax-free after 12 months (pre-reform rules)."],
        ["Cost-base indexation", "Post-2027 replacement: the cost base is inflated by CPI before "
         "measuring the gain."],
        ["Usable equity", "80% of value minus the loan — what a lender would let you redraw."],
        ["Equity recycling", "Using usable equity from one property as the deposit on the next."],
        ["IRR / XIRR", "The annualised return implied by all cash in and out, time-weighted."],
        ["MOIC / Equity multiple", "Total money out ÷ total money in."],
        ["P10 / P50 / P90", "Pessimistic / median / optimistic percentiles from Monte Carlo simulation."],
        ["Serviceability", "Whether income (shaded rent + salaries) covers the stressed loan repayments — "
         "assessed at the actual rate + 3% buffer, as lenders do."],
    ], [4.2 * cm, 12.8 * cm]),
    PageBreak(),
]

# ── 7. For testers ───────────────────────────────────────────────────────────
story += [
    h1("7. For Beta Testers"),
    h2("7.1 Suggested test drive"),
    *bullets([
        "Model a property you actually own or recently appraised — do the yields, holding cost and "
        "tax numbers match your accountant's figures?",
        "Flip New ↔ Established with a 2027 purchase year and watch the Tax tab: quarantined losses, "
        "the carried-loss schedule, and the Old-vs-New impact card.",
        "Push the extremes: 5% deposit, 15% rates, 50% occupancy, sale in year 1 and year 30 — the "
        "model should always produce finite, explainable numbers or a clear input error.",
        "Build a 2-3 property portfolio with “Released equity” deposits and run Velocity and the "
        "correlated Monte Carlo.",
        "Run the stress tests on a thin deal (5-10% deposit) — value −20% should fail; check the "
        "explanation makes sense to you.",
        "Save a scenario, close everything, relaunch, reload it. Export the XLSX and reconcile a "
        "couple of years by hand.",
    ]),
    h2("7.2 What feedback helps most"),
    *bullets([
        "Any number that looks wrong — say which input set produced it (use 🔗 Share and send the link, "
        "it encodes every input).",
        "Anything confusing or mislabelled, or a metric you expected but couldn't find.",
        "Crashes or error messages (screenshot the console window as well as the browser).",
        "Your machine details if it fails to start: Windows version and “python --version”.",
    ]),
    h2("7.3 Troubleshooting"),
    tbl(["Symptom", "Fix"], [
        ["Window flashes and closes", "Python isn't installed or not on PATH. Install from python.org "
         "with “Add to PATH” ticked, then run the .bat again."],
        ["Browser shows “can't connect”", "Use the exact link printed in the console window (the port "
         "may be 5001+ if 5000 is taken). Make sure the window is still open."],
        ["Page loads but looks broken", "Hard-refresh (Ctrl+F5). All assets are local, so this should "
         "not depend on your internet."],
        ["“Invalid input …” message", "An input is outside its allowed range — the message names the "
         "field and the range."],
        ["First run is slow", "Dependencies install once; later launches are quick."],
    ], [5.6 * cm, 11.4 * cm]),
]

# ── 8. Assumptions & limitations ─────────────────────────────────────────────
story += [
    h1("8. Assumptions &amp; Limitations (read this)"),
    *bullets([
        "<b>Annual granularity.</b> Cashflows are yearly; the loan itself runs monthly. "
        "The purchase month sets the 12 May 2026 cutoff and the months owned before 1 July 2027.",
        "<b>Projections, not predictions.</b> Growth, rents, rates and inflation are your assumptions "
        "compounded — use Scenarios, Monte Carlo and the stress tests, not a single run.",
        "<b>CGT apportionment</b> uses the growth-implied value at 1 July 2027 and your inflation input "
        "as the CPI proxy for indexation. Actual assessments will use real valuations and CPI.",
        "<b>Simplified schedules.</b> Stamp duty and land tax use the main residential schedules; "
        "concessions, aggregation nuances and joint-assessment credits vary by state.",
        "<b>Not modelled.</b> The 30% minimum tax on discretionary trusts from 1 July 2028, the Perth "
        "Metropolitan Region Improvement Tax, and off-the-plan duty concessions (VIC, WA).",
        "<b>Benchmark tax</b> assumes a simple distribution/growth split under the same CGT rules "
        "and ignores franking credits.",
        "<b>The tax law itself may change.</b> This build reflects law as legislated at the version "
        "date, including the 2026-27 Budget property measures with grandfathering.",
        "<b>Not advice.</b> Educational and illustrative only. Confirm everything with a registered tax "
        "agent and licensed adviser before acting.",
    ]),
]

# ── build ────────────────────────────────────────────────────────────────────
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "User Guide.pdf")
doc = GuideDoc(out, pagesize=A4, topMargin=2 * cm, bottomMargin=2 * cm,
               leftMargin=2 * cm, rightMargin=2 * cm,
               title="AU Investment Property Analyser — User Guide")
frame = Frame(2 * cm, 2 * cm, A4[0] - 4 * cm, A4[1] - 4 * cm, id="main")
doc.addPageTemplates([PageTemplate(id="page", frames=[frame], onPage=footer)])
doc.multiBuild(story)
print(f"Wrote {out}")
