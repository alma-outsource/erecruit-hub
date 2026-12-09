# One-time setup (run from the erecruit-hub folder in PowerShell).
$ErrorActionPreference = "Stop"
if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install -q -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "Created .env - fill it in." }
Push-Location frontend
npm install
npm run build
Pop-Location
Write-Host "Done. Start the app with:  .\.venv\Scripts\python.exe run.py serve   then open http://127.0.0.1:8765"
