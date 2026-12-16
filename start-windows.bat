@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo.
echo   Syndicate Messenger
echo   ------------------
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo   Python не найден.
  echo   Скачай с https://python.org/downloads и при установке
  echo   поставь галочку "Add python.exe to PATH". Потом запусти снова.
  echo.
  pause
  exit /b 1
)

echo   Ставлю нужные библиотеки (один раз, потом быстро)...
python -m pip install -q -r requirements.txt

echo.
echo   На компьютере:  http://localhost:8000
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4"') do (
  for /f "tokens=1" %%b in ("%%a") do echo   С телефона в той же Wi-Fi:  http://%%b:8000
)
echo.
echo   Остановить сервер - закрой это окно или нажми Ctrl+C.
echo.

python server.py
pause
