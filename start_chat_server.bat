@echo off
cd /d D:\chat-astro-api
"D:\chat-astro-api\venv\Scripts\python.exe" -m uvicorn main:app --host 127.0.0.1 --port 8001 --reload
