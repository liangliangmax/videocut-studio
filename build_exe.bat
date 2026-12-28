@echo off
rem 在 Windows 上把 VideoCut Studio 打成 exe（需要装好 Python 3.11+）
rem 外部依赖全部从项目自带的 deps\ 读取（ffmpeg.exe / ffprobe.exe / libmpv-2.dll 及同目录 dll），
rem 离线也能直接编译。产物在 dist\VideoCutStudio\，整个目录拷走就能在别的 Windows 机器上用
cd /d "%~dp0"
if not exist "deps\ffmpeg.exe" (
  echo [错误] 缺少 deps\ffmpeg.exe，请先把打包依赖放进 deps\ 目录
  pause
  exit /b 1
)
(py -3.13 tools\build_windows_exe.py %*) || (py -3.12 tools\build_windows_exe.py %*) || (py -3.11 tools\build_windows_exe.py %*) || (python tools\build_windows_exe.py %*)
echo.
pause
