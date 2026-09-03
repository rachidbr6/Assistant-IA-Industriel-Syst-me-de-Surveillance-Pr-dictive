# 🏭 Assistant IA Industriel

Système de surveillance prédictive industrielle combinant IoT, Machine Learning et IA générative.

## 🎯 Fonctionnalités

- **Simulation capteurs IoT** : température, vibrations, pression
- **Détection d'anomalies ML** : Isolation Forest (scikit-learn)
- **Diagnostic IA** : agent LLM qui interprète les alertes en langage naturel
- **API REST** : FastAPI avec endpoint d'analyse temps réel
- **Dashboard web** : interface de surveillance interactive

## 🛠️ Stack technique

| Composant | Technologie |
|-----------|-------------|
| Backend | FastAPI + Python |
| ML | Scikit-learn (Isolation Forest) |
| IA | Groq API / LLM |
| Frontend | HTML/CSS/JavaScript |

## 🚀 Lancer le projet

```bash
pip install -r requirements.txt
uvicorn main:app --reload
```

Ouvrir http://127.0.0.1:8000

## 📁 Structure
├── main.py               # FastAPI backend
├── sensor_simulator.py   # Simulation capteurs IoT
├── anomaly_detector.py   # Détection anomalies ML
├── ai_agent.py           # Agent IA diagnostic
└── templates/
└── index.html        # Dashboard web

## 👤 Auteur

**Rachid Bourjila** — Élève Ingénieur ENSGSI Nancy / Mines Rabat  
Spécialisation : Industrie 4.0 & Systèmes Intelligents