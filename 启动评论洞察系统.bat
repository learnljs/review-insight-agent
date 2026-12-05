@echo off
title Review Insight Launcher
setlocal
set "PORT=8765"
cd /d "%~dp0"

echo ==========================================
echo  Review Insight - Local Launcher
echo ==========================================

if not exist "scripts\app_server.py" (
  echo [ERROR] scripts\app_server.py not found. Put this bat file in the repository root.
  pause
  exit /b 1
)
if not exist "outputs\large\query\metrics.db" (
  echo [ERROR] metrics.db not found: outputs\large\query\metrics.db
  pause
  exit /b 1
)
if not exist "outputs\large\query\review_index.db" (
  echo [ERROR] review_index.db not found: outputs\large\query\review_index.db
  pause
  exit /b 1
)

set "PY="
rem 依次尝试常见位置：当前激活的解释器 → conda 环境 review-insight → PATH 里的 python
if defined CONDA_PREFIX if exist "%CONDA_PREFIX%\python.exe" set "PY=%CONDA_PREFIX%\python.exe"
if not defined PY if exist "%USERPROFILE%\anaconda3\envs\review-insight\python.exe" set "PY=%USERPROFILE%\anaconda3\envs\review-insight\python.exe"
if not defined PY if exist "%USERPROFILE%\Anaconda3\envs\review-insight\python.exe" set "PY=%USERPROFILE%\Anaconda3\envs\review-insight\python.exe"
if not defined PY if exist "%USERPROFILE%\miniconda3\envs\review-insight\python.exe" set "PY=%USERPROFILE%\miniconda3\envs\review-insight\python.exe"
if not defined PY if exist "%USERPROFILE%\Miniconda3\envs\review-insight\python.exe" set "PY=%USERPROFILE%\Miniconda3\envs\review-insight\python.exe"

if not defined PY (
  where conda >nul 2>&1
  if not errorlevel 1 (
    for /f "usebackq tokens=1,* delims= " %%A in (`conda env list 2^>nul`) do (
      if /I "%%A"=="review-insight" if exist "%%B\python.exe" set "PY=%%B\python.exe"
    )
  )
)

if not defined PY (
  where python >nul 2>&1
  if not errorlevel 1 set "PY=python"
)

if not defined PY (
  echo [ERROR] No usable Python found. Install the review-insight environment first.
  pause
  exit /b 1
)

"%PY%" -c "import jieba" >nul 2>&1
if errorlevel 1 (
  echo [ERROR] jieba is missing. Run: pip install jieba
  pause
  exit /b 1
)

netstat -ano | findstr /C:":%PORT% " >nul
if not errorlevel 1 (
  echo Port %PORT% is already in use. Opening the existing page.
  start "" "http://127.0.0.1:%PORT%"
  pause
  exit /b 0
)

echo Starting local server on port %PORT% ...
start "ReviewInsight Server" /MIN "%PY%" scripts\app_server.py --port %PORT%
timeout /t 3 >nul
start "" "http://127.0.0.1:%PORT%"

echo.
echo Done.
echo Page: http://127.0.0.1:%PORT%
echo The page uses live data by default. Questions also call the local server.
echo Close the "ReviewInsight Server" window to stop the service.
echo.
pause
endlocal
