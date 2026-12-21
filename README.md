# Tomato-live

Order dispatch and live tracking backend built with FastAPI.

## Live URL
https://tomato-live-9nmz.onrender.com

API Docs: https://tomato-live-9nmz.onrender.com/docs

## Features
- JWT authentication with admin, restaurant, customer and rider roles
- Restaurant and menu management
- Order placement with live total calculation
- Automatic rider assignment to the nearest available rider
- Live rider location tracking
- Order status updates

## Tech Stack
- Python
- FastAPI
- PyJWT
- Pydantic

## Run Locally
```bash
pip install -r requirements.txt
uvicorn main:app --reload
