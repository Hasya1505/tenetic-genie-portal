# Tenetic Comscore Multi-Agent Intelligence Web Portal

Ask audience-data questions in plain English. Six Databricks Genie Agents
answer from the governed Platinum layer (`workspace.tenetic_platinum`),
with executive summaries, tables, charts, CSV export and visible SQL.

## How to run (simple steps)

1. Install Python 3.10 or newer.
2. Open a terminal inside this `web_app` folder.
3. Install packages:
   ```
   pip install -r requirements.txt
   ```
4. Copy `.env.example` and rename the copy to `.env`.
5. Open `.env` and fill in:
   - `DATABRICKS_HOST` — your workspace URL, e.g. `https://dbc-xxxx.cloud.databricks.com`
   - `DATABRICKS_TOKEN` — Databricks → Settings → Developer → Access tokens → Generate new token
   - `SPACE_ID_EXECUTIVE` … `SPACE_ID_ORCHESTRATOR` — Databricks → Genie → open each
     Space → copy the Space ID from the URL/settings into the matching line.
6. Start the app:
   ```
   python app.py
   ```
7. Open in your browser: http://127.0.0.1:5000

## Pages

| Page | Agent | Platinum table |
|---|---|---|
| `/agent/executive` | Executive & Leadership | `plat_executive_kpis` |
| `/agent/platform` | Product & Platform Strategy | `plat_platform_performance` |
| `/agent/regional` | Regional Marketing & Growth | `plat_regional_audience` |
| `/agent/category` | Media & Category Intelligence | `plat_category_benchmarks` |
| `/agent/engagement` | Engagement & Content Analytics | `plat_content_engagement` |
| `/agent/orchestrator` | Tenetic Unified Orchestrator | Subagents 1–5 (Agent Mode) |

## Production note

Use gunicorn instead of the dev server:
```
gunicorn -w 2 -b 0.0.0.0:5000 app:app
```
Note: the in-memory rate limiter is per-process; with multiple workers each
worker counts separately. For strict limits use a shared store (e.g. Redis).

## Security notes

- `.env` holds secrets and is gitignored — never commit or share it.
- The token is used only by the Flask backend; it is never sent to the browser.
- Built-in protections: 500-character question limit, 20 requests/minute per IP,
  XSS-safe rendering, security headers, friendly error messages (no stack traces).
- Agents are read-only. Unique visitors must never be summed across platforms
  or months, and reach % must be averaged — metric rules are preserved in agent configuration.

## Troubleshooting

- **"Databricks is not configured"** → `.env` missing/empty values; restart after editing.
- **401/403** → token expired or no Genie permission; generate a fresh token.
- **Slow first answer (10–45s)** → Serverless SQL Warehouse cold start; normal.
- **429** → rate limit (portal or Databricks); wait a minute.

## UI v4 (current)
Compact horizontal navigation (Home + 6 agents) on every page — no sidebar.
Home is a simple launchpad: welcome heading and six agent cards.
Each agent page has a plain-English "What This Agent Helps You Do" section,
five guided-question categories with an optional-detail question builder, and
a link to continue broader questions in the Unified Orchestrator (your last
question is carried over into its input box).
Answers are shown as: direct answer, key findings, KPI highlights,
visualization, detailed table with CSV export, and expandable SQL.
Charts are chosen from the data shape (line, bar, grouped/stacked bar,
doughnut, heatmap, scatter, or table only) with a consistent colour palette.
Backend `app.py` is unchanged: same routes, Genie Space IDs from `.env`,
conversation handling, polling, rate limiting and security headers.
