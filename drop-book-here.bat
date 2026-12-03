@echo off
rem Windows: drag a PDF or EPUB onto this file. Writes the .epub next to it and keeps the window open.
if "%~1"=="" (
  echo Drag a PDF or EPUB file onto drop-book-here.bat
  pause
  exit /b 1
)
"%~dp0tools\venv\Scripts\python.exe" -I "%~dp0rebinder.py" "%~1"
pause
