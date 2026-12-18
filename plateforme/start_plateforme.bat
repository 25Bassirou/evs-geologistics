@echo off
cd /d "%~dp0"
echo Demarrage de la plateforme EVS GeoLogistics sur http://127.0.0.1:5050 ...
start "" http://127.0.0.1:5050
python app.py
pause
