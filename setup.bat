@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

set "PY=python"
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 12))"
if errorlevel 1 goto nopython

if exist ".venv\Scripts\python.exe" goto install
echo [1/4] 가상환경을 만듭니다.
%PY% -m venv .venv
if errorlevel 1 goto failed

:install
echo [2/4] 필요한 라이브러리를 설치합니다. 몇 분 걸릴 수 있습니다.
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
if errorlevel 1 goto failed

echo [3/4] 시험을 돌립니다. API 키와 요금이 필요 없습니다.
".venv\Scripts\python.exe" -m pytest -q
if errorlevel 1 goto failed

echo [4/4] .env를 확인합니다.
if not exist ".env" copy ".env.example" ".env" >nul
findstr /r /c:"^OPENAI_API_KEY=." ".env" >nul
if not errorlevel 1 goto done
echo 메모장이 열리면 OPENAI_API_KEY= 바로 뒤에 키를 붙여 넣고 저장한 뒤 닫아 주세요.
notepad ".env"
findstr /r /c:"^OPENAI_API_KEY=." ".env" >nul
if errorlevel 1 goto nokey

:done
echo.
echo 준비가 끝났습니다.
echo   run_app.bat   승인 화면을 엽니다
echo   run_eval.bat  멈춤 기준을 검증합니다. API 요금이 나옵니다
goto end

:nopython
echo Python 3.12 이상을 찾지 못했습니다. https://www.python.org 에서 설치한 뒤 다시 실행해 주세요.
goto end

:nokey
echo 키가 비어 있습니다. 지금은 run_app.bat이 연습 모드로 열립니다. 키를 넣으면 실제 모델을 씁니다.
goto end

:failed
echo 문제가 생겼습니다. 이 창의 내용을 복사해 보내 주세요.

:end
pause
