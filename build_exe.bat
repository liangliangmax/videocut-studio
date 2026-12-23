@echo off
rem 在 Windows 上把 VideoCut Studio 打成 exe（需要装好 Python 3.11+）
rem 目标机器不用预装 ffmpeg：默认加 --download，构建前自动拉一份进 vendor\windows\
rem 产物在 dist\VideoCutStudio\，整个目录拷走就能在别的 Windows 机器上用
rem 已经装好 ffmpeg 或想离线构建，就别带下载：build_exe.bat --no-download
cd /d "%~dp0"
set EXTRA=%*
echo %EXTRA%|findstr /i "no-download" >nul && set EXTRA=
(py -3.13 tools\build_windows_exe.py %EXTRA% --download) || (py -3.12 tools\build_windows_exe.py %EXTRA% --download) || (py -3.11 tools\build_windows_exe.py %EXTRA% --download) || (python tools\build_windows_exe.py %EXTRA% --download)
echo.
pause
