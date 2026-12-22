# Verification commands

Run backend commands from backend in a Python 3.13 virtual environment.

```sh
python -m pip install -r requirements-dev.txt
python -m pip check
python -m pytest -q --tb=short -rs
python -m ruff check relay tests evaluate.py ui_fixture.py
python -m mypy --ignore-missing-imports relay
python evaluate.py --repeat 20
```

Run frontend commands from frontend with the same Python on PATH, or set PYTHON to its absolute path. Install Chrome first.

```sh
npm ci
npm run build
npm test
```

The browser suite starts a temporary loopback API with a controlled worker, demo model and temporary SQLite database. It tests actual React controls, SSE updates, downloads, mobile width and uncaught browser errors. The migration round trip uses a disposable database. Never downgrade a populated database to run a test.

The sandbox isolation test requires RELAY_TEST_SANDBOX=1 plus RELAY_SANDBOX_DOCKER and RELAY_SANDBOX_IMAGE on a disposable Linux host. See OPERATIONS.md. Provider tests and S3 Stubber contracts do not establish live availability. The benchmark excludes tasks marked for manual review.
