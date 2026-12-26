@echo off
rem Builds AutoHighlights.dll against the BakkesMod SDK and installs it into BakkesMod.
rem Requires Visual Studio with the "Desktop development with C++" workload.
setlocal

set "BAKKESMOD=%APPDATA%\bakkesmod\bakkesmod"
set "SDK=%BAKKESMOD%\bakkesmodsdk"
set "OUT=%~dp0build"
set "COMMANDS=autohighlights_load,autohighlights_view,autohighlights_director,autohighlights_speed,autohighlights_seek,autohighlights_seek_time,autohighlights_release,autohighlights_exit"
set "WHITELIST=%BAKKESMOD%\data\rcon_commands.cfg"

if not exist "%SDK%\lib\pluginsdk.lib" (
  echo BakkesMod SDK not found at %SDK%
  exit /b 1
)

for /f "usebackq tokens=*" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSDIR=%%i"
if not defined VSDIR (
  echo No Visual Studio with the "Desktop development with C++" workload found.
  exit /b 1
)
call "%VSDIR%\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1

if not exist "%OUT%" mkdir "%OUT%"
cl /nologo /LD /MD /O2 /EHsc /std:c++20 /W3 /DNDEBUG ^
  /I "%SDK%\include" "%~dp0AutoHighlights.cpp" ^
  /Fo"%OUT%\\" /Fe"%OUT%\AutoHighlights.dll" ^
  /link "%SDK%\lib\pluginsdk.lib" || exit /b 1

copy /Y "%OUT%\AutoHighlights.dll" "%BAKKESMOD%\plugins\" >nul || (
  echo Could not copy the DLL. If the game is running, run "plugin unload autohighlights" in the BakkesMod console first.
  exit /b 1
)

powershell -NoProfile -Command "$lines = @(Get-Content '%WHITELIST%'); foreach ($c in '%COMMANDS%'.Split(',')) { if ($lines -notcontains $c) { $lines += $c } }; Set-Content '%WHITELIST%' $lines -Encoding ascii" || exit /b 1

echo Installed AutoHighlights.dll and allowed %COMMANDS% over rcon.
