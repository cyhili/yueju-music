@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动「乐聚 · 在线音乐聚合播放器」...
python server.py
if errorlevel 1 (
  echo.
  echo 启动失败：请确认已安装 Python 3.8+ 并已加入 PATH
  pause
)
