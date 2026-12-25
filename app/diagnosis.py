"""Diagnosis: offline expert engine (always available) and optional LLM agent (Groq).

The expert engine compares the observed deviation pattern with the *signature* of each fault
mode of the machine (an FMEA-style table in ``assets.py``) and ranks the probable causes. The LLM
agent receives the same context plus the expert ranking and must answer in the same JSON schema;
if it is not configured or fails, the expert diagnosis is returned with the reason.
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime

import numpy as np

from .assets import FAULTS, Asset

URGENCY = ("Faible", "Modérée", "Élevée", "Critique")
WINDOWS = {
    "Critique": "Arrêt contrôlé dès que possible (moins de 4 h)",
    "Élevée": "Intervention sous 24 h",
    "Modérée": "Au prochain arrêt planifié (moins de 7 jours)",
    "Faible": "Surveillance, pas d'intervention immédiate",
}
EXPERT_ENGINE = "Moteur expert (signatures de défaillance)"
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")


def fr(value: float, decimals: int = 1) -> str:
    """French number formatting (decimal comma, thin space for thousands)."""
    text = f"{value:,.{decimals}f}".replace(",", "\u202f").replace(".", ",")
    return text


def duration_text(hours: float) -> str:
    """Remaining time in words: minutes below one hour."""
    if hours < 1:
        return f"{max(1, round(hours * 60))} min"
    return f"{fr(hours, 1)} h"


def channel_label(asset: Asset, channel: str) -> str:
    if channel.endswith("_fluct"):
        return f"Fluctuation ({asset.sensor(channel[:-6]).label.lower()})"
    return asset.sensor(channel).label


DEAD_ZONE = 1.0         # σ below which a deviation is not evidence
FLUCT_DEAD_ZONE = 2.0   # fluctuations are peak-held for 10 min: a healthy machine reaches 1–3 σ by chance


def compress(channel: str, z: float) -> float:
    """σ deviation → bounded evidence (dead zone, logarithmic beyond). Fluctuations are one-sided."""
    if channel.endswith("_fluct"):
        return math.log1p(max(z - FLUCT_DEAD_ZONE, 0.0))
    return math.copysign(math.log1p(max(abs(z) - DEAD_ZONE, 0.0)), z)


def rank_faults(asset: Asset, z: dict[str, float]) -> list[tuple[str, float]]:
    channels = asset.channels
    v = np.array([compress(c, z.get(c, 0.0)) for c in channels])
    norm_v = float(np.linalg.norm(v))
    ranking = []
    for key in asset.faults:
        sig = np.array([FAULTS[key].signature.get(c, 0.0) for c in channels])
        cos = float(v @ sig / (norm_v * np.linalg.norm(sig))) if norm_v > 0 else 0.0
        ranking.append((key, cos))
    return sorted(ranking, key=lambda kv: -kv[1])


def urgency_for(health: float, limit_alarm: bool, rul_hours: float | None, rul_confidence: str | None = None) -> str:
    if rul_confidence == "faible":      # an unreliable trend does not escalate on its own
        rul_hours = None
    if limit_alarm or health < 35 or (rul_hours is not None and rul_hours < 4):
        return "Critique"
    if health < 60 or (rul_hours is not None and rul_hours < 24):
        return "Élevée"
    if health < 85:
        return "Modérée"
    return "Faible"


def evidence_lines(asset: Asset, fault_key: str | None, snapshot: dict) -> list[str]:
    z, values, expected = snapshot["z"], snapshot["values"], snapshot["expected"]
    sig = FAULTS[fault_key].signature if fault_key else {}
    scored = []
    for c, zc in z.items():
        weight = abs(compress(c, zc))
        if weight <= 0:
            continue
        agrees = not sig or (sig.get(c, 0.0) * zc > 0)
        scored.append((weight * (1.0 if agrees else 0.4), c, zc))
    lines = []
    for _, c, zc in sorted(scored, reverse=True)[:4]:
        if c.endswith("_fluct"):
            lines.append(f"{channel_label(asset, c)} : {fr(zc, 1)} σ au-dessus de la normale")
        else:
            s = asset.sensor(c)
            lines.append(f"{s.label} : {fr(values[c], s.decimals)} {s.unit} pour {fr(expected[c], s.decimals)} attendus "
                         f"({'+' if zc > 0 else '−'}{fr(abs(zc), 1)} σ)")
    return lines


def _rul_sentence(rul_hours: float | None, confidence: str | None) -> str:
    if rul_hours is None:
        return ""
    if rul_hours <= 0:
        return "Le niveau critique de l'indice de santé est atteint. "
    return (f"À ce rythme, le niveau critique de l'indice de santé serait atteint dans environ "
            f"{duration_text(rul_hours)} (confiance {confidence}). ")


def expert_diagnosis(asset: Asset, snapshot: dict) -> dict:
    """snapshot: values, expected, z, health, rul_hours, rul_confidence, limit_alarms (list of sensor keys)."""
    ranking = rank_faults(asset, snapshot["z"])
    positive = [(k, c) for k, c in ranking if c > 0]
    best_key, best_cos = (positive[0] if positive else (None, 0.0))
    weights = np.array([math.exp(c / 0.12) for _, c in positive]) if positive else np.array([])
    causes = []
    if best_cos >= 0.55:
        for (key, cos), w in zip(positive[:3], weights[:3] / weights.sum()):
            causes.append({"fault": key, "label": FAULTS[key].label, "confidence": round(float(w), 3),
                           "similarity": round(cos, 3), "description": FAULTS[key].description,
                           "evidence": evidence_lines(asset, key, snapshot)[:3]})
    health = float(snapshot["health"])
    limit_alarm = bool(snapshot.get("limit_alarms"))
    urgency = urgency_for(health, limit_alarm, snapshot.get("rul_hours"), snapshot.get("rul_confidence"))
    top = causes[0] if causes else None
    first_sign = evidence_lines(asset, top["fault"] if top else None, snapshot)
    if top:
        fault = FAULTS[top["fault"]]
        state = f"{fault.label} probable sur {asset.id}"
        summary = (f"{fault.description} Les mesures correspondent à cette signature "
                   f"(similarité {fr(top['similarity'] * 100, 0)} %). "
                   + _rul_sentence(snapshot.get("rul_hours"), snapshot.get("rul_confidence"))
                   + f"Fenêtre conseillée : {WINDOWS[urgency].lower()}.")
        actions = list(fault.actions)
        parts, duration, skill = list(fault.parts), fault.duration_h, fault.skill
    else:
        state = f"Comportement anormal non caractérisé sur {asset.id}"
        summary = ("L'écart au comportement normal ne correspond à aucune signature connue de cette machine. "
                   "Une inspection sur place est nécessaire pour qualifier le phénomène.")
        actions = ["Ronde d'inspection : bruit, odeur, fuites, échauffement au toucher",
                   "Vérifier les capteurs concernés (dérive, câblage) avant toute intervention lourde",
                   "Relever un spectre vibratoire pour archivage"]
        parts, duration, skill = [], 1.0, "Technicien maintenance"
    if urgency == "Critique":
        actions.insert(0, "Prévenir le chef d'équipe et préparer un arrêt contrôlé de la machine")
    return {
        "source": "expert", "engine": EXPERT_ENGINE, "asset_id": asset.id,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "state": state, "urgency": urgency, "window": WINDOWS[urgency], "summary": summary,
        "causes": causes, "evidence": first_sign, "actions": actions, "parts": parts,
        "duration_h": duration, "skill": skill,
        "health": round(health, 1), "rul_hours": snapshot.get("rul_hours"),
    }


# ----------------------------------------------------------------------------------------------
# LLM agent
# ----------------------------------------------------------------------------------------------
SYSTEM_PROMPT = (
    "Tu es un ingénieur fiabilité expert en maintenance industrielle (pompes, compresseurs, convoyeurs, "
    "ventilateurs). Tu analyses les données d'un système de surveillance prédictive et tu rédiges un "
    "diagnostic exploitable par une équipe de maintenance. Réponds uniquement en JSON valide, en français."
)


def llm_available() -> bool:
    return bool(os.getenv("GROQ_API_KEY"))


def build_prompt(asset: Asset, snapshot: dict, expert: dict) -> str:
    readings = []
    for s in asset.sensors:
        readings.append({"capteur": s.label, "unite": s.unit, "mesure": round(snapshot["values"][s.key], 3),
                         "attendu": round(snapshot["expected"][s.key], 3), "ecart_sigma": round(snapshot["z"][s.key], 2),
                         "limite_basse": s.low, "limite_haute": s.high})
    context = {
        "machine": {"id": asset.id, "nom": asset.name, "zone": asset.area, "caracteristiques": asset.rated},
        "mesures": readings,
        "fluctuations_sigma": {k: round(v, 2) for k, v in snapshot["z"].items() if k.endswith("_fluct")},
        "indice_sante": round(snapshot["health"], 1),
        "temps_restant_estime_h": snapshot.get("rul_hours"),
        "alarmes_limites": snapshot.get("limit_alarms", []),
        "modes_de_defaillance_connus": {k: FAULTS[k].label for k in asset.faults},
        "classement_moteur_expert": [{"defaut": c["label"], "confiance": c["confidence"]} for c in expert["causes"]],
    }
    schema = {
        "etat": "phrase courte", "urgence": "Faible | Modérée | Élevée | Critique", "resume": "3 à 4 phrases",
        "causes": [{"defaut": "nom", "confiance": "0 à 1", "indices": ["mesure qui le justifie"]}],
        "actions": ["action concrète, dans l'ordre"], "pieces": ["pièce ou consommable"], "duree_h": "nombre",
    }
    return ("Contexte de surveillance :\n" + json.dumps(context, ensure_ascii=False, indent=1)
            + "\n\nProduis le diagnostic au format JSON suivant :\n" + json.dumps(schema, ensure_ascii=False)
            + "\nAppuie-toi sur les écarts en σ ; ne cite que des faits présents dans le contexte.")


def llm_diagnosis(asset: Asset, snapshot: dict, expert: dict | None = None, timeout: float = 25.0) -> dict:
    expert = expert or expert_diagnosis(asset, snapshot)
    if not llm_available():
        return {**expert, "fallback": "Aucune clé GROQ_API_KEY configurée : diagnostic du moteur expert."}
    try:
        from groq import Groq

        client = Groq(api_key=os.environ["GROQ_API_KEY"], timeout=timeout)
        response = client.chat.completions.create(
            model=GROQ_MODEL, temperature=0.2, max_tokens=900, response_format={"type": "json_object"},
            messages=[{"role": "system", "content": SYSTEM_PROMPT},
                      {"role": "user", "content": build_prompt(asset, snapshot, expert)}],
        )
        data = json.loads(response.choices[0].message.content)
        urgency = data.get("urgence") if data.get("urgence") in URGENCY else expert["urgency"]
        causes = []
        for c in data.get("causes", [])[:3]:
            label = str(c.get("defaut", "")).strip()
            key = next((k for k in asset.faults if FAULTS[k].label.lower() == label.lower()), None)
            confidence = min(max(float(c.get("confiance", 0) or 0), 0.0), 1.0)
            causes.append({"fault": key, "label": label, "confidence": round(confidence, 3),
                           "evidence": [str(x) for x in c.get("indices", [])][:3]})
        return {
            **expert, "source": "llm", "engine": f"Agent LLM Groq ({GROQ_MODEL})",
            "state": str(data.get("etat") or expert["state"]), "urgency": urgency, "window": WINDOWS[urgency],
            "summary": str(data.get("resume") or expert["summary"]), "causes": causes or expert["causes"],
            "actions": [str(a) for a in data.get("actions", [])] or expert["actions"],
            "parts": [str(p) for p in data.get("pieces", [])] or expert["parts"],
            "duration_h": float(data.get("duree_h") or expert["duration_h"]),
            "expert_ranking": [c["label"] for c in expert["causes"]],
        }
    except Exception as exc:  # network, quota, invalid JSON… the expert diagnosis stays usable
        return {**expert, "fallback": f"Agent LLM indisponible ({type(exc).__name__}) : diagnostic du moteur expert."}
