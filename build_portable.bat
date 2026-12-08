@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   Build portable version (onedir, no console)
echo ============================================
echo.

echo [1/4] Install build dependencies ...
py -3.11 -m pip install --upgrade pyinstaller pefile opencv-python numpy
if errorlevel 1 (
  echo [FAILED] pip install failed. Check your network / proxy.
  pause
  exit /b 1
)

echo [2/4] Build (about 1 minute) ...
set "PYTHONPATH="
py -3.11 -m PyInstaller --noconfirm --onedir --console --collect-all cv2 ^
  --name app_build --distpath build_out --workpath build_work --specpath build_work camera_app.py
if errorlevel 1 (
  echo [FAILED] PyInstaller build failed.
  pause
  exit /b 1
)

echo [3/4] Patch PE subsystem to windowed ...
py -3.11 _tools\patch_subsystem.py "build_out\app_build\app_build.exe"
if errorlevel 1 (
  echo [FAILED] subsystem patch failed.
  pause
  exit /b 1
)

echo [4/4] Move to dist_portable ...
py -3.11 _tools\rename_portable.py
if errorlevel 1 (
  echo [FAILED] move step failed.
  pause
  exit /b 1
)

rmdir /S /Q build_work 2>nul
rmdir /S /Q build_out 2>nul
echo.
echo Done. Portable folder: dist_portable
echo Next: python verify.py
pause
