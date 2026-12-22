@echo off
setlocal
cd /d "%~dp0"

where docker >nul 2>nul
if errorlevel 1 (
  echo Docker Desktop is required. Install it from https://www.docker.com/products/docker-desktop/
  pause
  exit /b 1
)

if not exist ".env" (
  copy /Y ".env.example" ".env" >nul
  echo Created .env from .env.example.
  echo Add your model keys to .env if you want live models.
)

echo Starting Relay...
docker compose up --build
pause
