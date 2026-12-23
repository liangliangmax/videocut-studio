@echo off
rem 启动 VideoCut Studio（Windows，需先用 py -3.11 -m venv .venv 建好环境并 pip install -e .）
cd /d "%~dp0"
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe -m vcs.ui.app %*
) else (
  echo 找不到 .venv，请先在该目录执行：
  echo   py -3.11 -m venv .venv ^&^& .venv\Scripts\pip install -e .
)
