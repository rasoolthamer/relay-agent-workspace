"""Optional local CPython/WASI backend. Run with the Relay venv interpreter."""
import hashlib
import io
import sys
import zipfile
from pathlib import Path
from subprocess import run

import httpx

URL = "https://github.com/brettcannon/cpython-wasi-build/releases/download/v3.15.2/python-3.15.2-wasi_sdk-33.zip"
SHA256 = "b8a63559c56760bbdc310dedb74fd69d10bcbafae26b705bea0ad353ad256888"


def main():
    target = Path(__file__).resolve().parents[3] / "work" / "wasi-python"
    if target.exists():
        sys.exit("WASI directory already exists. Refusing to overwrite it.")
    data = httpx.get(URL, follow_redirects=True, timeout=120).raise_for_status().content
    if hashlib.sha256(data).hexdigest() != SHA256:
        sys.exit("Unexpected archive digest.")
    run([sys.executable, "-m", "pip", "install", "wasmtime==51.0.0"], check=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        target.mkdir(parents=True, exist_ok=False)
        archive.extractall(target)


if __name__ == "__main__":
    main()
