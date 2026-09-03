import numpy as np
from sklearn.ensemble import IsolationForest
from sensor_simulator import generate_sensor_data

def train_model():
    normal_data = generate_sensor_data(n_samples=300, anomaly=False)
    X = [[d["temperature"], d["vibration"], d["pressure"]] for d in normal_data]
    model = IsolationForest(contamination=0.05, random_state=42)
    model.fit(X)
    return model

def detect_anomaly(model, sensor_data):
    X = [[sensor_data["temperature"], sensor_data["vibration"], sensor_data["pressure"]]]
    score = model.decision_function(X)[0]
    prediction = model.predict(X)[0]
    return {
        "is_anomaly": bool(prediction == -1),
        "anomaly_score": round(float(score), 4),
        "sensor_data": sensor_data
    }