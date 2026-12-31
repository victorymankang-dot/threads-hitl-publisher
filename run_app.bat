@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
echo 데모 화면을 엽니다. 브라우저가 열리지 않으면 http://localhost:8501 로 들어가세요.
echo 끝내려면 이 창을 닫으세요.
".venv\Scripts\python.exe" -m streamlit run app.py
pause
