# SpendSense

**Your money, in perspective.** SpendSense is a local-first expense analyzer for importing bank CSVs, categorizing purchases, tracking budgets, and spotting spending patterns.

## Run the app

Requirements: Node.js 20+ and Python 3.11+.

```powershell
npm install
npm run dev
```

Open the URL printed by Vite (normally `http://localhost:5173`). The dashboard ships with an illustrative June 2025 transaction set so you can explore it immediately. All browser data lives in `localStorage` on the device. Importing a CSV, setting budgets, creating categorization rules, asking questions, and exporting a CSV work without the API.

### Run the API

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn backend.app:app --reload
```

The API defaults to local SQLite at `./spendsense.db`. Set `DATABASE_URL` to a PostgreSQL SQLAlchemy URL to use PostgreSQL instead. Swagger docs are at `http://localhost:8000/docs`.

## Features

- CSV import with common bank header aliases, merchant-based category suggestions, local storage, and CSV export.
- Editable monthly category budgets, spending dashboard, category breakdown, month-end run-rate forecast, and anomaly alerts.
- Merchant categorization rules and a local question assistant for spending summaries.
- FastAPI service for persistent transactions, CSV parsing, forecasts, unusual-transaction detection, and categorization. The classifier uses a scikit-learn TF-IDF/logistic-regression model when enough labeled examples are supplied, with transparent keyword rules as a fallback.
- PostgreSQL-ready persistence behind `DATABASE_URL`; SQLite keeps the demo easy to run locally.

## CSV format

The importer recognizes date, merchant/description/payee/narration, and amount/debit/value columns. Category, location, and method are optional. Amounts are treated as absolute spend values (debits and credits are both imported as positive amounts). Export writes `date,merchant,category,location,amount,method`.

## Privacy notes

The demo UI stores data in the current browser profile and does not send transactions to the API. The API is a separate, opt-in development service and listens on localhost by default when run with Uvicorn. Use only trusted local environments for real financial data; production deployment needs authentication, authorization, encryption, backups, and a defined retention policy.
