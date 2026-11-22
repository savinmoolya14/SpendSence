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

Account profiles, salted password hashes, and hashed sessions are stored in PostgreSQL. Expense data remains local in the browser and is stored under an account-specific key. The old shared local dataset is assigned once to the first account signed in on that browser.


## Production deployment

SpendSense can be deployed as a static, local-first web app. The deployment runs a frontend, FastAPI account service, and PostgreSQL. Account profiles, password hashes, and hashed session tokens are stored in PostgreSQL; finance content remains in each signed-in user's browser profile.

Requirements: Docker Engine with the Compose plugin.

Copy .env.example to .env, set POSTGRES_PASSWORD to a long random secret, then run:
    docker compose up --build -d

Open http://localhost:8080. To change the host port, set SPENDSENSE_PORT before starting Compose. Check container status with docker compose ps; stop it with docker compose down.

The login service requires the API and PostgreSQL services from Compose; static-only hosting does not provide account login. Use HTTPS at the hosting provider or reverse proxy for any public deployment.

A changed scheme, hostname, or port creates a different browser storage origin. Users should export a SpendSense JSON backup before moving the app to a new origin and restore it after opening the new deployment.

Passwords use salted PBKDF2-HMAC-SHA256 hashes. Sessions use HttpOnly, SameSite=Strict cookies with hashed tokens stored in the database. Finance records remain browser-local and are partitioned by account. Serve public deployments behind HTTPS and set COOKIE_SECURE=true. Password reset, email verification, MFA, and database schema migrations are not implemented; plan those before broad public use.
