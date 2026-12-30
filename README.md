# Supplier quotation comparison (MVP)
Streamlit screen -> FastAPI (`api.py`) -> PostgreSQL. Originals are kept in `data/files`.

## Run
Needs Python 3.11+, a running PostgreSQL instance (via `DATABASE_URL`), and Tesseract for scans.

    python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
    pip install -r requirements.txt
    export DATABASE_URL="postgresql+psycopg://quotes:quotes@127.0.0.1:5432/quotes"
    cp .env.example .env                                  # then edit it
    uvicorn api:app                                       # terminal 1, API docs at /docs
    streamlit run app.py                                  # terminal 2

Tests: `python -m pytest -q` (SQLite by default; set DATABASE_URL to test on a throwaway PostgreSQL).

## Manual checklist
- Load sample, enter your name, "Save and verify" all three (tick Imported on B only,
  Specification on all), Evaluate: A 91.5, C 86.4, B 73.6, Provisional.
- Restart both processes and reopen the same number: data is still there.
- Upload one PDF and one Excel file and compare values with the originals.
- Generate a report, approve it, then change a value: it shows OUT OF DATE.

## Not built from the design
React UI (Streamlit instead), sign-in and roles, job queue (extraction runs inside the request),
object storage (local folder), separate tables per field/line (JSONB instead), schema migrations,
PDF export, malware scan, sandboxed parsing, retention schedule, custom criteria.

## Limitations
PDF tables and scans can be misread, so review every value. Citation checks only confirm the ID exists.
One quoted line per required item. Names are typed, not authenticated: run on your own computer only.

## Startup, providers and stale processes
Start the API first and check http://127.0.0.1:8000/health, then start Streamlit. `.env` is read at API
startup, so restart the API after editing it. Variables already set in your shell override `.env`.

If port 8000 is taken by an old process:

    # macOS / Linux
    lsof -nP -iTCP:8000 -sTCP:LISTEN     # note the PID
    kill <PID>
    # Windows PowerShell
    netstat -ano | findstr :8000         # last column is the PID
    taskkill /PID <PID> /F

Extracted document text is sent to the chosen provider (Gemini or Groq).
Scanned pages need the Tesseract program installed. Only English OCR is used, so scanned Arabic will be poor.
CSV export has one row per line item. `derived_price_per_piece` is calculated; all other prices are as quoted.
Total checks do not cover every tax arrangement, so treat a warning as a prompt to review.
