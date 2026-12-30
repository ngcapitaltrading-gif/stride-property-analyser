"""
Stride Loans — Repayment Modeller PDF report
============================================
Builds the client-ready report for a modelled loan: full-bleed cover, one-page
summary with stat tiles and the inputs used, charts (balance, principal vs
interest, cumulative interest), the base / scenario / stress comparison, the
annual amortisation schedule and the compliance page.

The chrome (colours, tiles, open tables, page furniture, attribution) mirrors
``build_pdf`` in app.py so the two Stride tools produce matching documents.
``build_repayment_pdf`` returns bytes.
"""

import os
import re
import time
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.charts.lineplots import LinePlot
from reportlab.graphics.shapes import Drawing, Rect
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (HRFlowable, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate,
                                Spacer, Table, TableStyle)

import repayment_engine as rme

_BRAND_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "brand")

# Same licence wording as the strideloans.com.au footer; app.py's PDF reuses these.
# Two lines because the full sentence is wider than the cover page.
ATTRIBUTION_LINES = ("Stride Loans Pty Ltd (ABN 43 695 325 430) is an authorised credit representative of",
                     "Yellow Brick Road Aggregation Pty Ltd (ACN 138 789 161), Australian Credit Licence 390261.")
ATTRIBUTION = " ".join(ATTRIBUTION_LINES)
FOOTER_ENTITY = "Stride Loans Pty Ltd · ABN 43 695 325 430 · Credit rep. of ACL 390261"
FOOTER_LINE = (f"{FOOTER_ENTITY} · General information only - "
               "estimates, not credit assistance or a credit quote under the NCCP Act.")
DISCLAIMER = (
    "This report is produced by the Stride Loans Repayment Modeller from the figures shown on the "
    "inputs page and is general information and education only. Results are estimates: they do not "
    "account for fees, charges, lender-specific policy, rate movements or your circumstances, and they "
    "do not constitute credit assistance, a credit quote or an offer of credit under the National "
    "Consumer Credit Protection Act 2009 (NCCP Act). No product or lender is being recommended and no "
    "rate is being advertised: the rates used are the ones entered. Before acting, speak with a "
    "licensed credit adviser."
)
PREPARED_FOR_MAX = 60


def clean_prepared_for(value):
    """Optional cover-page name: trimmed, single-spaced, capped, never stored anywhere."""
    s = re.sub(r"\s+", " ", str(value or "")).strip()
    return s[:PREPARED_FOR_MAX]


def build_repayment_pdf(inp, result, prepared_for=None):
    """Render the report for ``inp`` / ``result`` (as returned by repayment_engine.calculate)."""
    # ── identity (same tokens as the Property Model report) ──
    NAVY = colors.HexColor("#262626")
    NAVY_SOFT = colors.HexColor("#0D0D0D")
    GOLD = colors.HexColor("#4A7DE0")            # accent blue for rules and kickers
    IVORY = colors.HexColor("#EDEDED")
    PAPER = colors.HexColor("#FCFCFC")
    INK = colors.HexColor("#262626")
    INK2 = colors.HexColor("#5E5E5E")
    HAIR = colors.HexColor("#DDDDDD")
    BLUE = colors.HexColor("#214083")
    D_BLUE = colors.HexColor("#2F62C4")
    D_STEEL = colors.HexColor("#6C7A96")
    D_PAPRIKA = colors.HexColor("#DC5C26")
    D_GREEN = colors.HexColor("#079247")

    W, H = A4
    ss = getSampleStyleSheet()

    def PS(name, **kw):
        return ParagraphStyle(name, parent=ss["Normal"], **kw)

    st = {
        "kicker": PS("kick", fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=GOLD, spaceAfter=2),
        "h1": PS("h1", fontName="Helvetica-Bold", fontSize=17, leading=21, textColor=NAVY, spaceAfter=1),
        "h2": PS("h2", fontName="Helvetica-Bold", fontSize=10.5, leading=13, textColor=NAVY, spaceBefore=10, spaceAfter=3),
        "body": PS("body", fontSize=8.6, leading=12, textColor=INK, spaceAfter=4),
        "note": PS("note", fontSize=7.4, leading=10, textColor=INK2),
        "tile_l": PS("tl", fontName="Helvetica-Bold", fontSize=6.4, leading=8, textColor=INK2),
        "tile_v": PS("tv", fontName="Helvetica-Bold", fontSize=14.5, leading=17, textColor=NAVY),
        "tile_s": PS("tsub", fontSize=6.8, leading=8.6, textColor=INK2),
        "th": PS("th", fontName="Helvetica-Bold", fontSize=7.2, leading=9, textColor=colors.white),
        "thr": PS("thr", fontName="Helvetica-Bold", fontSize=7.2, leading=9, textColor=colors.white, alignment=TA_RIGHT),
        "td": PS("td", fontSize=7.2, leading=9.2, textColor=INK),
        "tdr": PS("tdr", fontSize=7.2, leading=9.2, textColor=INK, alignment=TA_RIGHT),
        "tdb": PS("tdb", fontName="Helvetica-Bold", fontSize=7.2, leading=9.2, textColor=NAVY),
        "tdbr": PS("tdbr", fontName="Helvetica-Bold", fontSize=7.2, leading=9.2, textColor=NAVY, alignment=TA_RIGHT),
        "callout_h": PS("ch", fontName="Helvetica-Bold", fontSize=12.5, leading=16, textColor=colors.white),
        "callout_b": PS("cb", fontSize=8.4, leading=11.5, textColor=colors.HexColor("#C9D4E0")),
        "legend": PS("lg", fontSize=7.2, leading=9.5, textColor=INK2, alignment=TA_CENTER),
    }

    # ── formatting helpers ──
    def money(v):
        if v is None:
            return "-"
        return f"-${abs(v):,.0f}" if v < 0 else f"${v:,.0f}"

    def money2(v):
        if v is None:
            return "-"
        return f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"

    def pct(v, d=2):
        return f"{v * 100:.{d}f}%" if v is not None else "-"

    def kilo(v):
        a = abs(v)
        s = "-" if v < 0 else ""
        if a >= 1_000_000:
            return f"{s}${a / 1_000_000:.2f}m"
        if a >= 1_000:
            return f"{s}${a / 1_000:.0f}k"
        return f"{s}${a:.0f}"

    def esc(s):
        return escape(str(s))

    def section(title, kicker):
        return [Paragraph(kicker.upper(), st["kicker"]),
                Paragraph(title, st["h1"]),
                HRFlowable(width="100%", thickness=1.6, color=GOLD, spaceBefore=3, spaceAfter=9)]

    def open_table(header, rows, widths, aligns=None, bold_last=False):
        aligns = aligns or (["L"] + ["R"] * (len(header) - 1))
        data = [[Paragraph(esc(h), st["thr"] if aligns[j] == "R" else st["th"]) for j, h in enumerate(header)]]
        for i, r in enumerate(rows):
            last = bold_last and i == len(rows) - 1
            cells = []
            for j, c in enumerate(r):
                if aligns[j] == "R":
                    stl = st["tdbr"] if last else st["tdr"]
                else:
                    stl = st["tdb"] if last else st["td"]
                cells.append(Paragraph(esc(c), stl))
            data.append(cells)
        t = Table(data, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([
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
        ]))
        return t

    def stat_tiles(items, per_row=4, width=17.4 * cm):
        rows, row = [], []
        for label, value, sub in items:
            cell = Table([[Paragraph(esc(label).upper(), st["tile_l"])],
                          [Paragraph(esc(value), st["tile_v"])],
                          [Paragraph(esc(sub), st["tile_s"])]],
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
        t = Table([[Paragraph(headline, st["callout_h"])], [Paragraph(sub, st["callout_b"])]],
                  colWidths=[17.4 * cm])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), NAVY),
            ("LINEBELOW", (0, -1), (-1, -1), 2, GOLD),
            ("LEFTPADDING", (0, 0), (-1, -1), 14),
            ("RIGHTPADDING", (0, 0), (-1, -1), 14),
            ("TOPPADDING", (0, 0), (0, 0), 10),
            ("BOTTOMPADDING", (0, -1), (0, -1), 10),
        ]))
        return t

    def axis_style(axis, fmt=None, grid=False):
        axis.labels.fontName = "Helvetica"
        axis.labels.fontSize = 6.5
        axis.labels.fillColor = INK2
        if grid:
            axis.strokeColor = colors.transparent
            axis.visibleGrid = True
            axis.gridStrokeColor = HAIR
            axis.gridStrokeWidth = 0.5
        else:
            axis.strokeColor = HAIR
        if fmt:
            axis.labelTextFormat = fmt

    def line_chart(series_list, n_months, height=170):
        """series_list: [(values, colour, width, dash)] over month index 0..n_months."""
        d = Drawing(492, height + 40)
        d.add(Rect(0, 0, 492, height + 40, strokeColor=None, fillColor=PAPER))
        lp = LinePlot()
        lp.x, lp.y, lp.width, lp.height = 52, 26, 420, height
        lp.data = [list(zip(range(len(vals)), vals)) for vals, _, _, _ in series_list]
        for i, (_, col, width, dash) in enumerate(series_list):
            lp.lines[i].strokeColor = col
            lp.lines[i].strokeWidth = width
            if dash:
                lp.lines[i].strokeDashArray = dash
        lp.xValueAxis.valueMin, lp.xValueAxis.valueMax = 0, n_months
        step_years = 5 if n_months > 240 else 2 if n_months > 120 else 1
        lp.xValueAxis.valueSteps = list(range(0, n_months + 1, 12 * step_years))
        axis_style(lp.xValueAxis, fmt=lambda v: "Start" if v == 0 else f"Yr {int(round(v / 12))}")
        lp.yValueAxis.valueMin = 0
        axis_style(lp.yValueAxis, fmt=kilo, grid=True)
        d.add(lp)
        return d

    def legend(items):
        return Paragraph("&nbsp;&nbsp;&nbsp;".join(
            f'<font color="{col}"><b>&#9632;</b></font> {esc(label)}' for label, col in items), st["legend"])

    # ── data ──
    n = rme.normalise(inp)
    meta, cur, base, stress = result["meta"], result["current"], result["base"], result["stress"]
    h, hb, hs = cur["headline"], base["headline"], stress["headline"]
    savings, cmp, S = result["savings"], result["comparison"], result["series"]
    prepared = time.strftime("%d %B %Y")
    prepared_for = clean_prepared_for(prepared_for)
    freq_word = n["frequency"].capitalize()
    per = meta["period_label"]
    differs = meta["extras_active"] or meta["rate_change_active"]
    n_months = len(S["labels"]) - 1

    if n["splits_enabled"]:
        rate_txt = f"{pct(h['blended_rate'])} blended, two splits"
    else:
        rate_txt = f"{pct(n['annual_rate'])} p.a."
    term_txt = f"{n['term_years']} years" + (f" {n['term_months']} months" if n["term_months"] else "")
    type_txt = (f"interest only for {n['io_years']} years, then principal & interest"
                if n["repayment_type"] == "io" else "principal & interest")
    type_short = (f"interest only {n['io_years']} yrs, then P&I" if n["repayment_type"] == "io" else "P&I")

    def fit_font(canvas, text, max_width, size, min_size=11, bold=True):
        """Largest font size (down to min_size) at which ``text`` fits ``max_width``."""
        face = "Helvetica-Bold" if bold else "Helvetica"
        while size > min_size and canvas.stringWidth(text, face, size) > max_width:
            size -= 0.5
        return size
    basis_txt = ""
    if n["frequency"] != "monthly":
        basis_txt = ("half the monthly repayment each fortnight" if n["frequency"] == "fortnightly"
                     else "a quarter of the monthly repayment each week") if n["basis"] == "half" \
            else f"even {n['frequency']} split of the term"
    summary_short = f"{money(n['loan_amount'])} · {rate_txt} · {term_txt}"

    # ── page furniture ──
    def paint_cover(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(NAVY_SOFT)
        canvas.rect(0, 0, W, H, stroke=0, fill=1)
        canvas.setFillColor(colors.HexColor("#161616"))
        canvas.rect(0, 0, W, 8.4 * cm, stroke=0, fill=1)
        canvas.setFillColor(BLUE)
        canvas.rect(0, H - 0.55 * cm, W, 0.55 * cm, stroke=0, fill=1)
        try:
            lock = ImageReader(os.path.join(_BRAND_DIR, "lockup-white.png"))
            lw, lh = lock.getSize()
            dw = 3.1 * cm
            canvas.drawImage(lock, W - 2.2 * cm - dw, H - 3.4 * cm, width=dw, height=dw * lh / lw, mask="auto")
        except Exception:
            pass
        canvas.setStrokeColor(GOLD)
        canvas.setLineWidth(2)
        canvas.line(2.2 * cm, H - 4.6 * cm, 6.2 * cm, H - 4.6 * cm)
        canvas.setFillColor(GOLD)
        canvas.setFont("Helvetica-Bold", 10)
        canvas.drawString(2.2 * cm, H - 4.2 * cm, "R E P A Y M E N T   M O D E L L E R")
        canvas.setFillColor(colors.white)
        title = f"{money(n['loan_amount'])} at {rate_txt}"
        canvas.setFont("Helvetica-Bold", fit_font(canvas, title, W - 4.4 * cm, 26))
        canvas.drawString(2.2 * cm, H - 6.1 * cm, title)
        sub_title = f"over {term_txt} · {freq_word.lower()} · {type_short}"
        canvas.setFont("Helvetica-Bold", fit_font(canvas, sub_title, W - 4.4 * cm, 15))
        canvas.drawString(2.2 * cm, H - 6.95 * cm, sub_title)
        canvas.setFont("Helvetica", 10.5)
        canvas.setFillColor(colors.HexColor("#AFBCCB"))
        y0 = H - 8.1 * cm
        if prepared_for:
            canvas.drawString(2.2 * cm, y0, f"Prepared for {prepared_for}")
            y0 -= 0.55 * cm
        canvas.drawString(2.2 * cm, y0, f"{prepared}  ·  loan start {meta['start_label']}"
                          + (f"  ·  {basis_txt}" if basis_txt else ""))
        # decorative balance curve across the middle: scenario solid, base dashed when they differ
        x0d, x1d = 2.2 * cm, W - 2.2 * cm
        top = max(max(S["balance"]["base"]), max(S["balance"]["current"])) or 1

        def pts(vals):
            m = len(vals)
            return [(x0d + (x1d - x0d) * i / max(m - 1, 1), 9.6 * cm + v / top * 7.0 * cm) for i, v in enumerate(vals)]

        canvas.setStrokeColor(colors.HexColor("#2C2C2C"))
        canvas.setLineWidth(0.7)
        canvas.setDash(1, 3)
        for frac in (0.0, 0.33, 0.66, 1.0):
            yy = 9.6 * cm + 7.0 * cm * frac
            canvas.line(x0d, yy, x1d, yy)
        canvas.setDash()
        if differs:
            bp = pts(S["balance"]["base"])
            canvas.setStrokeColor(colors.HexColor("#6C7A96"))
            canvas.setLineWidth(1.2)
            canvas.setDash(4, 3)
            canvas.lines([(bp[i][0], bp[i][1], bp[i + 1][0], bp[i + 1][1]) for i in range(len(bp) - 1)])
            canvas.setDash()
        cp = pts(S["balance"]["current"])
        canvas.setStrokeColor(GOLD)
        canvas.setLineWidth(1.8)
        canvas.lines([(cp[i][0], cp[i][1], cp[i + 1][0], cp[i + 1][1]) for i in range(len(cp) - 1)])
        canvas.setFillColor(GOLD)
        payoff_idx = next((i for i, v in enumerate(S["balance"]["current"]) if v <= 0), len(cp) - 1)
        canvas.circle(cp[payoff_idx][0], cp[payoff_idx][1], 2.6, stroke=0, fill=1)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#8FA1B3"))
        canvas.drawString(x0d, 9.0 * cm, "loan balance over the life of the loan"
                          + (" - dashed: the loan as contracted, solid: your scenario" if differs else ""))
        # hero strip
        heroes = [
            (f"REPAYMENT {per.upper()}", money2(h["repayment"]),
             f"about {money(h['monthly_equivalent'])} a month" if h["monthly_equivalent"] else
             (f"then {money2(h['repayment_steps'][1]['amount'])} from {h['repayment_steps'][1]['label_date']}"
              if len(h["repayment_steps"]) > 1 else f"{h['periods']} scheduled repayments")),
            ("TOTAL INTEREST", money(h["total_interest"]), f"over {h['term_label']}"),
            ("PAID OFF", h["payoff_label"], f"{h['term_label']} · {h['periods']:,} repayments"),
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
        canvas.drawString(2.2 * cm, 3.9 * cm, ATTRIBUTION_LINES[0])
        canvas.drawString(2.2 * cm, 3.55 * cm, ATTRIBUTION_LINES[1])
        canvas.drawString(2.2 * cm, 3.05 * cm,
                          "General information only - estimates from the figures entered, not credit assistance "
                          "or a credit quote under the NCCP Act. Excludes fees, charges and lender policy.")
        canvas.restoreState()

    def paint_page(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(NAVY)
        canvas.rect(0, H - 1.05 * cm, W, 1.05 * cm, stroke=0, fill=1)
        try:
            mk = ImageReader(os.path.join(_BRAND_DIR, "mark-white.png"))
            mw, mh = mk.getSize()
            canvas.drawImage(mk, 1.8 * cm, H - 0.88 * cm, width=0.55 * cm * mw / mh, height=0.55 * cm, mask="auto")
        except Exception:
            pass
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 7)
        canvas.drawString(2.55 * cm, H - 0.68 * cm, "STRIDE LOANS  ·  REPAYMENT MODELLER")
        canvas.setFillColor(colors.HexColor("#AFBCCB"))
        canvas.setFont("Helvetica", 7)
        canvas.drawRightString(W - 1.8 * cm, H - 0.68 * cm, f"{summary_short}  ·  {prepared}")
        canvas.setStrokeColor(GOLD)
        canvas.setLineWidth(0.8)
        canvas.line(1.8 * cm, 1.35 * cm, W - 1.8 * cm, 1.35 * cm)
        canvas.setFillColor(INK2)
        canvas.setFont("Helvetica", 6)   # sized to clear the page number
        canvas.drawString(1.8 * cm, 0.95 * cm, FOOTER_LINE)
        canvas.setFont("Helvetica-Bold", 7)
        canvas.setFillColor(NAVY)
        canvas.drawRightString(W - 1.8 * cm, 0.95 * cm, f"{doc.page:02d}")
        canvas.restoreState()

    story = [Spacer(1, 1), PageBreak()]          # page 1 is fully canvas-painted

    # ── page 2: summary ──
    story += section("Your loan, at a glance", "Summary")
    share = h["total_interest"] / h["total_cost"] * 100 if h["total_cost"] else 0
    if savings:
        story.append(callout(
            f"Your extra repayments and offset save {money(savings['interest_saved'])} in interest"
            + (f" and clear the loan {savings['time_saved_label']} sooner." if savings["time_saved_months"] > 0 else "."),
            f"Compared with the same loan with no extras, lump sum or offset: paid off {savings['new_payoff_label']} "
            f"instead of {savings['base_payoff_label']}, with {money(h['total_interest'])} of interest instead of "
            f"{money(savings['base_total_interest'])}."))
    elif meta["rate_change_active"]:
        d = cmp["interest_vs_base"]
        story.append(callout(
            f"The rate change adds {money(abs(d))} of interest over the loan." if d >= 0 else
            f"The rate change removes {money(abs(d))} of interest over the loan.",
            f"Repayments are re-set over the remaining term when the rate moves, so the loan still ends "
            f"{h['payoff_label']}. Total interest {money(h['total_interest'])} against {money(hb['total_interest'])} "
            f"at the original rate."))
    else:
        story.append(callout(
            f"A {money(n['loan_amount'])} loan at {rate_txt} over {term_txt} costs {money(h['total_interest'])} in interest.",
            f"That is {share:.0f}% of every dollar repaid. Total cost {money(h['total_cost'])}; last repayment "
            f"{h['payoff_label']}."))
    story.append(Spacer(1, 0.3 * cm))
    tiles = [
        (f"Repayment {per}", money2(h["repayment"]),
         f"about {money(h['monthly_equivalent'])} a month" if h["monthly_equivalent"] else
         (f"then {money2(h['repayment_steps'][1]['amount'])} from {h['repayment_steps'][1]['label_date']}"
          if len(h["repayment_steps"]) > 1 else "principal & interest")),
        ("Total interest", money(h["total_interest"]), f"over {h['term_label']}"),
        ("Total cost", money(h["total_cost"]), "principal + interest"),
        ("Paid off", h["payoff_label"], f"{h['term_label']} · {h['periods']:,} repayments"),
        ("Stress test +3.00%", money2(hs["repayment"]),
         f"{per}, +{money2(cmp['stress_repayment_delta'])} if every rate were 3.00% higher"),
        ("Interest share of cost", f"{share:.1f}%", "of every dollar repaid"),
    ]
    if savings:
        tiles += [("Interest saved", money(savings["interest_saved"]), "versus the loan as contracted"),
                  ("Time saved", savings["time_saved_label"] if savings["time_saved_months"] > 0 else "0 mths",
                   f"paid off {savings['new_payoff_label']} instead of {savings['base_payoff_label']}")]
    else:
        tiles += [("Scheduled repayments", f"{meta['n_periods_contractual']:,}", f"{freq_word.lower()}, over the contract"),
                  ("Loan start", meta["start_label"], "first repayment one period later")]
    story.append(stat_tiles(tiles))

    if len(h["repayment_steps"]) > 1:
        story.append(Paragraph("When the repayment changes", st["h2"]))
        rows = [("From the first repayment" if i == 0 else f"From {s['label_date']} (loan month {s['from_month']})",
                 s["label"], money2(s["amount"]) + f" {per}") for i, s in enumerate(h["repayment_steps"])]
        story.append(open_table(["When", "Why", "Repayment"], rows, [7.4 * cm, 5.5 * cm, 4.5 * cm], ["L", "L", "R"]))

    story.append(Paragraph("The inputs behind these figures", st["h2"]))
    inputs = [
        ("Loan amount", money(n["loan_amount"])),
        ("Interest rate", rate_txt if not n["splits_enabled"] else "see splits below"),
        ("Loan term", term_txt),
        ("Repayment frequency", freq_word + (f" - {basis_txt}" if basis_txt else "")),
        ("Repayment type", type_txt.capitalize()),
        ("Loan start", meta["start_label"]),
    ]
    if n["extra_amount"] > 0:
        inputs.append(("Extra repayment", f"{money(n['extra_amount'])} {per}"
                       + (f", from loan month {n['extra_start_month']}" if n["extra_start_month"] > 1 else "")))
    if n["lump_amount"] > 0:
        inputs.append(("Lump sum", f"{money(n['lump_amount'])} in loan month {n['lump_month']}"))
    if n["offset_balance"] > 0 or n["offset_monthly"] > 0:
        inputs.append(("Offset account", f"{money(n['offset_balance'])} balance"
                       + (f", plus {money(n['offset_monthly'])} added each month" if n["offset_monthly"] > 0 else "")))
    if n["splits_enabled"]:
        for i in ("1", "2"):
            fixed = n[f"split{i}_fixed"]
            inputs.append((f"Split {i}", f"{money(n[f'split{i}_amount'])} at {pct(n[f'split{i}_rate'])}"
                           + (f", fixed {n[f'split{i}_fixed_years']} years then {pct(n[f'split{i}_revert_rate'])}"
                              if fixed else ", variable")))
    if n["rate_change_bps"] != 0:
        bps = n["rate_change_bps"]
        inputs.append(("Rate change scenario", f"{'+' if bps > 0 else ''}{bps / 100:.2f}% from loan month "
                                               f"{n['rate_change_month']}"))
    story.append(open_table(["Input", "Value"], inputs, [6.0 * cm, 11.4 * cm], ["L", "L"]))
    for w in cur.get("warnings", []):
        story.append(Paragraph(f"<b>Note</b>&nbsp;&nbsp;{esc(w)}", st["body"]))
    story.append(PageBreak())

    # ── page 3: charts + comparison ──
    story += section("How the balance and interest evolve", "Charts")
    story.append(Paragraph("Loan balance over time", st["h2"]))
    series = []
    lg = []
    if differs:
        series.append((S["balance"]["base"], D_STEEL, 1.4, [4, 3]))
        lg.append(("Loan as contracted", "#6C7A96"))
    series.append((S["balance"]["current"], D_BLUE, 2.2, None))
    lg.append(("Your scenario" if differs else "Loan balance", "#2F62C4"))
    if meta["stress_toggle"]:
        series.append((S["balance"]["stress"], D_PAPRIKA, 1.4, [2, 3]))
        lg.append(("Stress +3.00%", "#DC5C26"))
    story.append(KeepTogether([line_chart(series, n_months, height=150), legend(lg)]))

    story.append(Paragraph("Principal vs interest, each year", st["h2"]))
    yrs = cur["years"]
    d = Drawing(492, 190)
    d.add(Rect(0, 0, 492, 190, strokeColor=None, fillColor=PAPER))
    vb = VerticalBarChart()
    vb.x, vb.y, vb.width, vb.height = 52, 26, 420, 150
    vb.data = [[y["principal"] for y in yrs], [y["interest"] for y in yrs]]
    vb.categoryAxis.style = "stacked"
    step = 5 if len(yrs) > 20 else 2 if len(yrs) > 10 else 1
    vb.categoryAxis.categoryNames = [f"Yr {y['year']}" if (y["year"] == 1 or y["year"] % step == 0) else ""
                                     for y in yrs]
    axis_style(vb.categoryAxis)
    vb.categoryAxis.labels.angle = 0
    vb.valueAxis.valueMin = 0
    axis_style(vb.valueAxis, fmt=kilo, grid=True)
    vb.bars[0].fillColor = D_BLUE
    vb.bars[1].fillColor = D_PAPRIKA
    vb.bars[0].strokeColor = colors.white
    vb.bars[1].strokeColor = colors.white
    vb.bars[0].strokeWidth = 0.4
    vb.bars[1].strokeWidth = 0.4
    vb.groupSpacing = 3
    d.add(vb)
    story.append(KeepTogether([d, legend([("Principal", "#2F62C4"), ("Interest", "#DC5C26")])]))

    story.append(Paragraph("Cumulative interest paid", st["h2"]))
    series = []
    lg = []
    if differs:
        series.append((S["cum_interest"]["base"], D_STEEL, 1.4, [4, 3]))
        lg.append(("Loan as contracted", "#6C7A96"))
    series.append((S["cum_interest"]["current"], D_PAPRIKA, 2.2, None))
    lg.append(("Your scenario" if differs else "Interest paid so far", "#DC5C26"))
    if meta["stress_toggle"]:
        series.append((S["cum_interest"]["stress"], D_BLUE, 1.4, [2, 3]))
        lg.append(("Stress +3.00%", "#2F62C4"))
    story.append(KeepTogether([line_chart(series, n_months, height=120), legend(lg)]))
    story.append(PageBreak())

    story += section("Base loan, your scenario and the stress test", "Comparison")
    story.append(Paragraph(
        "<b>Base</b> is the loan as contracted with no extras, offset or rate change. <b>Your scenario</b> applies "
        "everything entered. <b>Stress +3.00%</b> is your scenario if every rate were 3.00% higher, the buffer "
        "lenders assess serviceability at.", st["body"]))
    rows = []
    for r in cmp["rows"]:
        f = money2 if r["fmt"] == "money" else (lambda v: v)
        rows.append((r["label"], f(r["base"]), f(r["current"]), f(r["stress"])))
    dI, dM = cmp["interest_vs_base"], cmp["months_vs_base"]
    versus = ("no change" if dI == 0 else f"{'+' if dI > 0 else '-'}{money(abs(dI))} interest")
    if dM:
        versus += f", {abs(dM)} mths {'sooner' if dM < 0 else 'later'}"
    rows.append(("Versus the base loan", "-", versus, f"+{money2(cmp['stress_repayment_delta'])} {per}"))
    story.append(open_table(["Metric", "Base loan", "Your scenario", "Stress +3.00%"], rows,
                            [5.4 * cm, 4.0 * cm, 4.0 * cm, 4.0 * cm], bold_last=True))
    story.append(Spacer(1, 0.2 * cm))
    story.append(Paragraph(
        f"If every rate were 3.00% higher the repayment would be <b>{money2(hs['repayment'])} {per}</b> "
        f"(+{money2(cmp['stress_repayment_delta'])}) and total interest <b>{money(hs['total_interest'])}</b> "
        f"(+{money(cmp['stress_interest_delta'])}). Whether a loan would be approved at that buffer depends on "
        f"a full assessment of income, expenses and other commitments, which this report does not do.", st["note"]))

    if n["splits_enabled"]:
        story.append(Paragraph("Loan splits", st["h2"]))
        rows = []
        for s in cur["splits"]:
            rows.append((s["label"], money(s["amount"]), pct(s["rate_initial"]),
                         f"Fixed {s['fixed_years']} yrs" if s["fixed"] else "Variable",
                         pct(s["revert_rate"]) if s["fixed"] else "-",
                         money2(s["payment_initial"]) if s["payment_initial"] is not None else "interest only",
                         money(s["total_interest"])))
        story.append(open_table(["Split", "Amount", "Rate", "Type", "Reverts to", "First repayment", "Interest"],
                                rows, [2.0 * cm, 2.6 * cm, 2.0 * cm, 2.8 * cm, 2.2 * cm, 3.0 * cm, 2.8 * cm]))
        story.append(Paragraph("Each split is amortised on its own and the headline figures add them together. "
                               "Extra repayments, lump sums and the offset go to the variable split first.", st["note"]))
    story.append(PageBreak())

    # ── schedule ──
    story += section("Amortisation schedule", "Year by year")
    story.append(Paragraph(
        f"Each row is a loan year of {meta['periods_per_year']} scheduled {freq_word.lower()} repayments. "
        "Repayments include any extras and lump sums that landed in the year; the offset column is the "
        "offset balance at the end of the year.", st["note"]))
    story.append(Spacer(1, 0.15 * cm))
    rows = []
    for y in yrs:
        rows.append((f"Yr {y['year']}", y["range"], money(y["opening"]), money(y["payments"]), money(y["interest"]),
                     money(y["principal"]), money(y["extra"] + y["lump"]) if (y["extra"] + y["lump"]) > 0 else "-",
                     money(y["offset_end"]) if y["offset_end"] > 0 else "-", money(y["closing"])))
    rows.append(("Total", f"{h['periods']:,} repayments", "", money(h["total_cost"]),
                 money(h["total_interest"]), money(h["total_principal"]),
                 money(h["total_extra"] + h["total_lump"]) if (h["total_extra"] + h["total_lump"]) > 0 else "-", "", "$0"))
    story.append(open_table(
        ["Year", "Period", "Opening", "Repayments", "Interest", "Principal", "Extra & lump", "Offset", "Closing"],
        rows, [1.15 * cm, 2.85 * cm, 1.95 * cm, 2.05 * cm, 1.85 * cm, 1.85 * cm, 1.8 * cm, 1.9 * cm, 2.0 * cm],
        ["L", "L", "R", "R", "R", "R", "R", "R", "R"], bold_last=True))
    story.append(PageBreak())

    # ── important information ──
    story += section("Important information", "Please read")
    story.append(Paragraph(DISCLAIMER, st["body"]))
    story.append(Paragraph("How the figures are calculated", st["h2"]))
    for b in [
        "Interest is charged each repayment period at the annual rate divided by the number of repayments in a year "
        "(12, 26 or 52). No effective-annual conversion is applied.",
        "The principal-and-interest repayment is the standard level repayment over the remaining contractual term. "
        "It is re-set only at contractual events: the end of an interest-only period, the end of a fixed term, or "
        "the rate-change scenario.",
        "Extra repayments and lump sums reduce the balance in the period they are paid and shorten the loan; the "
        "scheduled repayment does not change. An offset balance reduces the balance interest is charged on, never the "
        "principal owing.",
        "For fortnightly and weekly repayments, \"half of monthly\" pays half (or a quarter) of the monthly amount each "
        "period, which is why it clears the loan early; \"even split\" is the exact per-period amount over the full term.",
        "The final repayment is the balance remaining plus that period's interest. Small cent-rounding residuals are "
        "absorbed into the last regular repayment.",
        "The stress test adds 3.00% to every rate in force, including fixed and revert rates.",
    ]:
        story.append(Paragraph(f"&bull;&nbsp;&nbsp;{b}", st["body"]))
    story.append(Spacer(1, 0.3 * cm))
    story.append(Paragraph(ATTRIBUTION, st["note"]))
    story.append(Paragraph("Talk these numbers through with a Stride broker: "
                           "<link href=\"https://calendly.com/strideloans-info/30min?utm_source=stride_tools&amp;utm_medium=pdf"
                           "&amp;utm_campaign=repayment_modeller\" color=\"#214083\">calendly.com/strideloans-info/30min</link>",
                           st["note"]))

    buf = BytesIO()
    subject = "Repayment Modeller report" + (f" - Prepared for {prepared_for}" if prepared_for else "")
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=1.7 * cm, bottomMargin=1.9 * cm,
                            leftMargin=1.8 * cm, rightMargin=1.8 * cm,
                            title="Stride Loans - Repayment Modeller report", author="Stride Loans",
                            subject=subject)
    doc.build(story, onFirstPage=paint_cover, onLaterPages=paint_page)
    buf.seek(0)
    return buf.read()
