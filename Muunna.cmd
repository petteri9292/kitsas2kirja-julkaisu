@echo off
setlocal
pushd "%~dp0"
python -B "Muunna.pyw"
if errorlevel 1 pause
popd
