@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title RoleRadar

echo.
echo  RoleRadar
echo  ---------

rem ------------------------------------------------------------
rem  0. Make sure this file sits inside the full RoleRadar folder
rem ------------------------------------------------------------
if exist "pyproject.toml" if exist "job_agent\api.py" if exist "job_agent\main.py" if exist "job_agent\ui\index.html" goto folder_ok
echo.
echo  This file is not inside the complete RoleRadar folder.
echo  It must sit next to pyproject.toml, with the job_agent folder beside it
echo  (job_agent\api.py, job_agent\main.py and job_agent\ui must all exist).
echo  Folder checked: %CD%
goto fail

:folder_ok

rem ------------------------------------------------------------
rem  Ask whether to open a public link (Cloudflare tunnel)
rem ------------------------------------------------------------
set "USE_TUNNEL=1"
echo.
echo  A Cloudflare tunnel gives RoleRadar a public link, reachable over the internet.
echo  Without it, RoleRadar only works on this computer.
echo.
choice /c YN /n /m " Do you want a Cloudflare tunnel? [Y/N] "
if errorlevel 2 set "USE_TUNNEL="

rem ------------------------------------------------------------
rem  1. Python 3.11 or newer
rem ------------------------------------------------------------
set "PY="
python -c "import sys; sys.exit(0 if sys.version_info[:2] >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto have_python
py -3 -c "import sys; sys.exit(0 if sys.version_info[:2] >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto have_python
echo.
echo  Python 3.11 or newer was not found.
echo  Install it from https://www.python.org/downloads/
echo  and tick "Add python.exe to PATH" in the installer.
echo  Then double-click this file again.
goto fail

:have_python

rem ------------------------------------------------------------
rem  2. A private Python environment, made on the first run
rem ------------------------------------------------------------
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import sys" >nul 2>nul
  if errorlevel 1 rmdir /s /q ".venv"
)
if exist ".venv\Scripts\python.exe" goto venv_ready
echo.
echo  First run: creating a private Python environment...
%PY% -m venv .venv
if errorlevel 1 goto fail_venv

:venv_ready
set "VPY=%CD%\.venv\Scripts\python.exe"

rem ------------------------------------------------------------
rem  3. RoleRadar and its libraries, installed on the first run
rem     (to reinstall, delete the .venv folder)
rem ------------------------------------------------------------
"%VPY%" -c "import uvicorn, fastapi, httpx, lxml, bs4, pydantic_settings" >nul 2>nul
if not errorlevel 1 goto deps_ready
echo.
echo  Installing RoleRadar and its libraries.
echo  This takes about a minute and needs an internet connection...
"%VPY%" -m pip install --disable-pip-version-check -q -e .
if errorlevel 1 goto fail_pip

:deps_ready

rem ------------------------------------------------------------
rem  4. The API key (the password for the web page and the API)
rem     Used in this order:
rem       a) the AGENT_API_KEYS environment variable
rem       b) AGENT_API_KEYS in the .env file (unless it is still "change-me")
rem       c) the key saved by an earlier run in .venv\roleradar-key.txt
rem       d) a new random key, which is saved there
rem ------------------------------------------------------------
set "KEYLIST="
set "KEYSRC="
set "KEYFROMDOTENV="

if defined AGENT_API_KEYS (
  set "KEYLIST=%AGENT_API_KEYS%"
  set "KEYSRC=the AGENT_API_KEYS environment variable"
  goto key_found
)

if exist ".env" for /f "usebackq tokens=1,* delims==" %%a in (`findstr /b /c:"AGENT_API_KEYS=" ".env"`) do set "KEYLIST=%%b"
if /i "%KEYLIST%"=="change-me" set "KEYLIST="
if defined KEYLIST (
  set "KEYSRC=your .env file"
  set "KEYFROMDOTENV=1"
  goto key_found
)

if exist ".venv\roleradar-key.txt" set /p KEYLIST=<".venv\roleradar-key.txt"
if defined KEYLIST (
  set "KEYSRC=the key saved on your first run (.venv\roleradar-key.txt)"
  goto key_found
)

for /f %%k in ('.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(24))"') do set "KEYLIST=%%k"
if not defined KEYLIST goto fail
>".venv\roleradar-key.txt" echo %KEYLIST%
set "KEYSRC=a new key, saved in .venv\roleradar-key.txt"

:key_found
rem the page is going to be public, so the example key is not accepted
set "KEYCHECK=,%KEYLIST%,"
if not "%KEYCHECK:,change-me,=%"=="%KEYCHECK%" goto fail_key
rem keys in .env are read by the app itself; the others are handed to it here
if not defined KEYFROMDOTENV set "AGENT_API_KEYS=%KEYLIST%"
for /f "delims=," %%k in ("%KEYLIST%") do set "SHOWKEY=%%k"
<nul set /p="%SHOWKEY%"| clip 2>nul

rem ------------------------------------------------------------
rem  5. A free port, starting at 8000
rem ------------------------------------------------------------
set /a PORT=8000
:find_port
netstat -ano | findstr /r /c:":%PORT% .*LISTENING" >nul
if errorlevel 1 goto port_ok
set /a PORT+=1
if %PORT% LEQ 8020 goto find_port
echo.
echo  Ports 8000 to 8020 are all in use. Close other programs and try again.
goto fail

:port_ok

rem ------------------------------------------------------------
rem  6. cloudflared (the tunnel program), downloaded on the first run
rem ------------------------------------------------------------
if not defined USE_TUNNEL goto go
set "CF="
for /f "delims=" %%p in ('where cloudflared 2^>nul') do if not defined CF set "CF=%%p"
if defined CF goto have_cf
set "CF=%CD%\.venv\cloudflared.exe"
if exist "%CF%" goto have_cf
echo.
echo  Downloading cloudflared from GitHub (first run only)...
curl.exe -fL --retry 2 -o "%CF%.part" "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
if errorlevel 1 goto fail_cf
move /y "%CF%.part" "%CF%" >nul
if errorlevel 1 goto fail_cf

:have_cf
set "CFLOG=%CD%\.venv\cloudflared.log"
if exist "%CFLOG%" del /q "%CFLOG%"
if exist "%USERPROFILE%\.cloudflared\config.yml" goto warn_cfconfig
if exist "%USERPROFILE%\.cloudflared\config.yaml" goto warn_cfconfig
goto go

:warn_cfconfig
echo.
echo  WARNING: a config file exists in %USERPROFILE%\.cloudflared
echo  Quick tunnels do not work with it. If no public link appears,
echo  rename that file and run this again.

:go
rem ------------------------------------------------------------
rem  7. Go
rem ------------------------------------------------------------
echo.
echo  ------------------------------------------------------------
echo   RoleRadar is starting.
echo.
echo   Local:     http://localhost:%PORT%/
if defined USE_TUNNEL echo   Public:    the trycloudflare.com link appears below in a moment
if not defined USE_TUNNEL echo   Public:    off, this computer only
echo   API key:   %SHOWKEY%
echo              (already copied to your clipboard, so just paste it in the page)
echo   Key from:  %KEYSRC%
echo.
echo   Your browser opens by itself in a moment.
echo   Leave this window open while you use RoleRadar.
echo   Close it, or press Ctrl+C, to stop.
if defined USE_TUNNEL echo   Stopping also closes the public link.
if defined USE_TUNNEL echo   Anyone with the public link AND the API key can use your app.
echo  ------------------------------------------------------------
echo.

if defined USE_TUNNEL goto start_with_tunnel

rem No tunnel: just wait for the server in the background, then open the browser.
start "" /b powershell -NoProfile -Command "for($i=0;$i -lt 60;$i++){try{Invoke-WebRequest -UseBasicParsing ('http://127.0.0.1:'+$env:PORT+'/healthz') -TimeoutSec 1 | Out-Null;break}catch{Start-Sleep -Milliseconds 500}}; Start-Process ('http://localhost:'+$env:PORT+'/')"
goto run_server

:start_with_tunnel
rem In the background: wait for the server, open the browser, start the tunnel,
rem print the public link, and close the tunnel when the server stops.
rem (start /b keeps it in this window, so closing the window stops everything)
start "" /b powershell -NoProfile -Command "$ok=$false; for($i=0;$i -lt 60;$i++){try{Invoke-WebRequest -UseBasicParsing ('http://127.0.0.1:'+$env:PORT+'/healthz') -TimeoutSec 1 | Out-Null;$ok=$true;break}catch{Start-Sleep -Milliseconds 500}}; Start-Process ('http://localhost:'+$env:PORT+'/'); if(-not $ok){Write-Host ' The server did not answer, so no tunnel was opened.';exit}; $c=Start-Process -FilePath $env:CF -ArgumentList 'tunnel','--no-autoupdate','--url',('http://127.0.0.1:'+$env:PORT) -NoNewWindow -RedirectStandardError $env:CFLOG -PassThru; $u=$null;$n=0; while(-not $c.HasExited){Start-Sleep -Seconds 1;$n++;if(-not (Get-NetTCPConnection -LocalPort $env:PORT -State Listen -ErrorAction SilentlyContinue)){Stop-Process -Id $c.Id -Force;exit};if(-not $u){$m=Select-String -Path $env:CFLOG -Pattern 'https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com' -ErrorAction SilentlyContinue | Select-Object -First 1;if($m){$u=$m.Matches[0].Value;Write-Host '';Write-Host (' PUBLIC LINK:  '+$u) -ForegroundColor Green;Write-Host ' It can take a few seconds before it opens. It changes on every run.';Write-Host ''}elseif($n -eq 45){Write-Host (' No public link yet. See '+$env:CFLOG)}}}; Write-Host (' The tunnel stopped. See '+$env:CFLOG)"

:run_server
"%VPY%" -m uvicorn job_agent.main:create_app --factory --host 127.0.0.1 --port %PORT%

echo.
echo  RoleRadar has stopped.
echo  If it stopped by itself, the messages above say why.
pause
exit /b 0

:fail_venv
echo.
echo  Could not create the Python environment.
goto fail

:fail_key
echo.
echo  "change-me" is not a safe API key for a public link.
echo  Set a long random value in AGENT_API_KEYS, or remove it.
goto fail

:fail_cf
echo.
echo  Could not download cloudflared. Check your internet connection, or
echo  install it with:  winget install --id Cloudflare.cloudflared
goto fail

:fail_pip
echo.
echo  The installation failed. Check your internet connection and try again.
echo  The messages above say what went wrong.
goto fail

:fail
echo.
pause
exit /b 1
