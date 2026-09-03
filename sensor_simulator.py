import numpy as np
import pandas as pd
from datetime import datetime

def generate_sensor_data(n_samples=1, anomaly=False):
    data = []
    for _ in range(n_samples):
        if anomaly:
            temperature = np.random.uniform(85, 120)
            vibration = np.random.uniform(8, 15)
            pressure = np.random.uniform(0.5, 1.5)
        else:
            temperature = np.random.uniform(60, 80)
            vibration = np.random.uniform(1, 4)
            pressure = np.random.uniform(4, 6)

        data.append({
            "timestamp": datetime.now().isoformat(),
            "temperature": round(temperature, 2),
            "vibration": round(vibration, 2),
            "pressure": round(pressure, 2)
        })
    return data