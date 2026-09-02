# Australian Investment Property Analyser

A full-featured analysis tool for Australian residential property investors:
after-tax cashflow, institutional returns metrics (levered/unlevered IRR, MOIC,
DSCR/ICR), the complete post-2026-27-Budget tax engine (negative-gearing reform,
CGT indexation + 30% minimum tax, land tax, Division 293), multi-property
portfolio modelling with equity recycling, stress testing, Monte Carlo simulation
and buy-vs-rentvest analysis.

**📖 Read `User Guide.pdf` for the full manual.**

## Use it in the browser (hosted)

If a hosted link has been shared with you, just open it — nothing to install.
Note: on the free tier the first load after a quiet period takes ~30-60 seconds
while the server wakes up.

## Run it locally (Windows)

1. Install Python 3.10+ from python.org (tick "Add Python to PATH").
2. Double-click **`Open Dashboard.bat`** — it installs dependencies, starts the
   server and opens your browser at the printed address.

Or from a terminal (any OS):

```bash
pip install -r requirements.txt
python app.py
```

## Host your own copy (free)

1. Fork/clone this repo to your GitHub account.
2. Go to <https://dashboard.render.com> → **New → Blueprint** → connect the repo.
   The included `render.yaml` configures everything (free plan).
3. Render gives you a public URL like `https://au-property-analyser.onrender.com`
   — share it with your testers.

Notes for hosted use (`PUBLIC_MODE=1`, set automatically by `render.yaml`):
- **Privacy:** nothing entered is stored on the server — calculations run per
  request and are discarded. Saved scenarios live in each visitor's own browser
  (localStorage); 🔗 Share links encode all inputs in the URL.
- Visitors see a one-time disclaimer, can download a full multi-page PDF report
  of their inputs and results, and heavy simulations are rate-limited per IP.
- Free instances sleep after ~15 minutes idle; the first request wakes them
  (~30-60s — the page shows a "waking the server" message and retries itself).

## Repayment Modeller

A second calculator on the same app: `/?calc=repayment-model` (embed with `&embed=1`). The old
`/?calc=repayments` route 301s to it. See [REPAYMENT_MODELLER.md](REPAYMENT_MODELLER.md) for
what changed from the old calculator, the maths, URL keys and the Framer embed snippet.

## Tests

```bash
pytest tests -q
```

## Disclaimer

Educational and illustrative purposes only — not financial, taxation, investment
or legal advice. Tax rules reflect legislation as at the version date, including
the 2026-27 Federal Budget property measures. Always consult a registered tax
agent and licensed financial adviser.
