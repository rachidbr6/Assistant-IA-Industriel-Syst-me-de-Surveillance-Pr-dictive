from fastapi import FastAPI
from fastapi.responses import HTMLResponse
import random

from sensor_simulator import generate_sensor_data
from anomaly_detector import train_model, detect_anomaly
from ai_agent import get_diagnostic

app = FastAPI(title="Assistant IA Industriel")

print("⚙️ Entraînement du modèle ML...")
model = train_model()
print("✅ Modèle prêt !")

@app.get("/", response_class=HTMLResponse)
async def home():
    with open("templates/index.html", "r", encoding="utf-8") as f:
        content = f.read()
    return HTMLResponse(content=content, status_code=200)

@app.get("/analyze")
async def analyze(force_anomaly: bool = False):
    anomaly = force_anomaly or random.random() < 0.3
    sensor_data = generate_sensor_data(n_samples=1, anomaly=anomaly)[0]
    anomaly_result = detect_anomaly(model, sensor_data)
    diagnostic = get_diagnostic(sensor_data, anomaly_result)
    return {
        "sensor_data": sensor_data,
        "anomaly_result": anomaly_result,
        "diagnostic": diagnostic
    }

@app.get("/health")
async def health():
    return {"status": "ok", "model": "trained"}