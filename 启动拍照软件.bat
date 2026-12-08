@echo off
setlocal
cd /d "%~dp0"
title USB Camera Photo v1.0
python camera_app.py
if errorlevel 1 (
  echo.
  echo ------------------------------------------------
  echo  The program exited with an error.
  echo  Please screenshot the text above and send it.
  echo ------------------------------------------------
  pause
)
endlocal
