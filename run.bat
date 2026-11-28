@echo off
setlocal
cd /d "%~dp0"
if /i "%~1"=="web" goto webargs
if /i "%~1"=="patch" goto patch
if /i "%~1"=="setup" goto setup
if /i "%~1"=="doctor" goto doctor
if /i "%~1"=="update" goto update

:menu
echo.
echo Hooks
echo.
echo   1  Web interface ^(opens http://127.0.0.1:8765/ in your browser^)
echo   2  Token economizer patch ^(Claude or Codex^)
echo   3  Set up this device ^(create .venv, install the hooks in Claude and Codex^)
echo   4  Health check ^(is everything in place?^)
echo   R  Review router labels ^(web interface, opens on the Review page^)
echo   U  Update ^(git pull^)
echo   Q  Quit
echo.
choice /c 1234RUQ /n /m "What do you want to do? "
if errorlevel 7 exit /b 0
rem after a pull this file may have changed: start a fresh copy (the whole block is already read, so this is safe)
if errorlevel 6 (
  call "%~f0" update || ( pause & goto menu )
  pause
  call "%~f0"
  exit /b 0
)
rem each option runs in its own call, then the menu comes back
if errorlevel 5 ( call "%~f0" web --page review & goto menu )
if errorlevel 4 ( call "%~f0" doctor & pause & goto menu )
if errorlevel 3 ( call "%~f0" setup & pause & goto menu )
if errorlevel 2 ( call "%~f0" patch & goto menu )
call "%~f0" web
goto menu

rem run.bat web [--port N] [--page NAME] passes the options on to the web page.
:webargs
set "WEBARGS="
:webloop
shift
if "%~1"=="" goto web
set "WEBARGS=%WEBARGS% %~1"
goto webloop

:web
call :ensure || exit /b 1
".venv\Scripts\python.exe" -m core.py.tools.web%WEBARGS%
exit /b %errorlevel%

rem .venv is not in git: create it on first run (needs the py launcher or python on PATH).
:ensure
if exist ".venv\Scripts\python.exe" exit /b 0
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python 3.10+ not found. Install it from python.org, then run this again.
  exit /b 1
)
echo Creating .venv ...
%PY% -m venv .venv
if errorlevel 1 (
  echo Could not create .venv.
  exit /b 1
)
exit /b 0

:setup
call :ensure || exit /b 1
echo.
echo Checks this device and offers to install the hooks of this folder in Claude and Codex.
echo Other hooks in those files stay as they are. Codex asks you to trust them with /hooks.
".venv\Scripts\python.exe" -m core.py.tools.doctor --fix
exit /b %errorlevel%

:doctor
call :ensure || exit /b 1
".venv\Scripts\python.exe" -m core.py.tools.doctor
exit /b %errorlevel%

:update
where git >nul 2>nul || ( echo git not found on PATH. & exit /b 1 )
git pull --ff-only
exit /b %errorlevel%

:patch
call :ensure || exit /b 1
cd /d "%~dp0hooks\token_economizer_patch"

:p_stage1
cls
echo.
echo ===== TokenEconomizerPatch =====
echo  1  Claude
echo  2  Codex
echo  Q  Quit
echo.
choice /c 12Q /n /m "Choose: "
if errorlevel 3 exit /b 0
if errorlevel 2 ( set HOST=codex & goto p_stage2 )
set HOST=claude

:p_stage2
cls
echo.
echo ===== %HOST% =====
echo  1  Status
echo  2  Update  (update from marketplace + apply patch)
echo  3  Rebuild (uninstall, reinstall from marketplace + apply patch)
echo  4  Turn ON
echo  5  Turn OFF
echo  6  Run tests
echo  I  Install the %HOST% CLI ^(when it is missing^)
echo  B  Back
echo.
choice /c 123456BI /n /m "Choose: "
if errorlevel 8 ( call :te install-cli & goto p_again )
if errorlevel 7 goto p_stage1
rem the venv path is expanded in :te, not inside these blocks: a ) in the folder name would end a block early
if errorlevel 6 ( call :te tests & goto p_again )
if errorlevel 5 ( call :te off & goto p_again )
if errorlevel 4 ( call :te on & goto p_again )
if errorlevel 3 ( call :te rebuild & goto p_again )
if errorlevel 2 ( call :te update & goto p_again )
call :te status

:p_again
pause
goto p_stage2

:te
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Cannot find the .venv of this folder. Run option 3 on the main menu ^(Set up this device^) first.
  exit /b 1
)
if "%~1"=="tests" (
  "%~dp0.venv\Scripts\python.exe" -m pip install -q pytest
  "%~dp0.venv\Scripts\python.exe" -m pytest test_te_patch.py -q
  exit /b
)
"%~dp0.venv\Scripts\python.exe" te_patch.py %~1 %HOST%
exit /b
