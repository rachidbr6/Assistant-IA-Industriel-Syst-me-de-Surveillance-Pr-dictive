import os
from groq import Groq
from dotenv import load_dotenv

load_dotenv()

client = Groq(api_key=os.getenv("GROQ_API_KEY"))

def get_diagnostic(sensor_data: dict, anomaly_result: dict) -> str:
    prompt = f"""
Tu es un expert en maintenance industrielle.
Voici les données capteurs d'une machine :

- Température : {sensor_data['temperature']} °C
- Vibration : {sensor_data['vibration']} mm/s
- Pression : {sensor_data['pressure']} bar
- Timestamp : {sensor_data['timestamp']}

Résultat détection ML :
- Anomalie détectée : {'OUI' if anomaly_result['is_anomaly'] else 'NON'}
- Score d'anomalie : {anomaly_result['anomaly_score']}

{"ALERTE : Une anomalie a été détectée !" if anomaly_result['is_anomaly'] else "Fonctionnement normal."}

Donne un diagnostic structuré avec :
1. État de la machine
2. Cause probable (si anomalie)
3. Action recommandée
4. Niveau d'urgence (Normal / Attention / Critique)

Réponds en français, de façon concise et professionnelle.
"""
    response = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[
            {"role": "system", "content": "Tu es un assistant IA spécialisé en maintenance industrielle et diagnostic machine."},
            {"role": "user", "content": prompt}
        ],
        temperature=0.3,
        max_tokens=500
    )
    return response.choices[0].message.content