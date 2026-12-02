@echo off
REM AP Workbench - one command start on Windows.
setlocal

where python >nul 2>&1
if errorlevel 1 (
  echo Python was not found on PATH. Install Python 3.10 or newer and try again.
  exit /b 1
)

if not exist ".venv\" (
  echo Creating a virtual environment...
  python -m venv .venv
)
call .venv\Scripts\activate.bat

echo Installing dependencies ^(first run takes a few minutes^)...
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

if not exist "samples\inv-01-brightpath.pdf" (
  echo Generating the test invoice corpus...
  python tools\generate_invoices.py
)

echo.
echo AP Workbench is starting on http://127.0.0.1:8000
echo Press Ctrl+C to stop.
echo.
python app.py
