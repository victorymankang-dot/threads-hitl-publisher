@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
echo 먼저 세 건씩만 돌려 봅니다.
".venv\Scripts\python.exe" evaluate.py --limit 3 --runs 1
if errorlevel 1 goto end
echo.
echo 이제 평가셋 둘을 두 번씩 돌리고 REPORT.md의 결과표를 채웁니다. 멈추려면 이 창을 닫으세요.
pause
".venv\Scripts\python.exe" evaluate.py --runs 2
:end
pause
