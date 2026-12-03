@echo off
rem Drag a PDF or EPUB onto this file to convert it. Extra options can be added after the file name.
if "%~1"=="" (
  echo Drag a PDF or EPUB file onto book2epub.bat, or run:  book2epub.bat "C:\path\book.pdf"
  pause
  exit /b 1
)
python -I "%~dp0book2epub.py" %*
pause
