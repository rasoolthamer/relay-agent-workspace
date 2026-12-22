# Relay setup on a new Windows computer

## Docker (recommended)

1. Install Docker Desktop.
2. Copy `.env.example` to `.env`.
3. Put your own model and Composio keys in `.env`; never reuse another person's `.env`.
4. From this folder run:

```powershell
docker compose up --build
```

Open `http://localhost:8000`.

## Local Python run

Install Python 3.13, then run these commands from the `backend` folder:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m alembic upgrade head
```

Start the API in one PowerShell window:

```powershell
.\.venv\Scripts\python.exe -m uvicorn relay.api:app --host 127.0.0.1 --port 18776
```

Start the worker in a second PowerShell window:

```powershell
.\.venv\Scripts\python.exe -m relay.worker
```

Open `http://127.0.0.1:18776`.

## Model configuration

For a demo with no provider key, keep:

```env
RELAY_MODEL_MODE=demo
```

For a live compatible model, set `RELAY_MODEL_MODE=compatible`, `RELAY_MODEL_API_KEY`, `RELAY_MODEL_BASE_URL`, and `RELAY_MODEL` in `.env`. Use a separate key for each person.

## Internet search

The live `web.search` tool requires compatible mode and a working model route. Example request:

```text
ابحث في الإنترنت عن آخر أخبار العراق، واستخدم web.search، ثم أرفق روابط المصادر.
```

The included `Run-Local.ps1` expects the original sibling `work` directory. On a new computer, use the Docker or direct Python commands above.
