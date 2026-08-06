@echo off
REM Thin wrapper: prefetch BabelDOC assets via p0_babeldoc_verify scripts.
setlocal
set ROOT=%~dp0..
if defined BABELDOC_PYTHON (
  set PY=%BABELDOC_PYTHON%
) else if exist "%ROOT%\p0_babeldoc_verify\.venv\Scripts\python.exe" (
  set PY=%ROOT%\p0_babeldoc_verify\.venv\Scripts\python.exe
) else (
  echo Set BABELDOC_PYTHON or create p0_babeldoc_verify\.venv
  exit /b 1
)
echo Using: %PY%
"%PY%" "%ROOT%\p0_babeldoc_verify\prefetch_assets.py" %*
if exist "%ROOT%\p0_babeldoc_verify\download_modelscope_assets.py" (
  "%PY%" "%ROOT%\p0_babeldoc_verify\download_modelscope_assets.py"
)
echo Prefetch done. For production set BABELDOC_REQUIRE_REAL_TIKTOKEN=1
