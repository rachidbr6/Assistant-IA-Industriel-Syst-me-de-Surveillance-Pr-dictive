# Assistant IA industriel : surveillance prédictive

Supervision d'un atelier d'utilités (pompe, compresseur, convoyeur, ventilateur) qui repère une dérive
**bien avant l'alarme de seuil classique**, en donne la cause probable et prépare l'ordre de travail.

![Vue d'ensemble de l'atelier](docs/screenshots/vue-ensemble.png)

Chaque mesure est comparée à la valeur que l'équipement *devrait* avoir à son point de fonctionnement
(charge, inertie thermique). Quand le motif des écarts devient anormal :

1. une **alarme** est levée selon les règles de gestion d'alarmes ISA-18.2 (temporisation, hystérésis, acquittement) ;
2. un **diagnostic** compare ce motif aux signatures de défaillance de la machine (type AMDEC) et classe les causes ;
3. un **ordre de travail** reprend les actions, les pièces, la durée et les intervenants ; le clôturer remet l'équipement en service.

L'usine est simulée (modèle physique simplifié, défauts progressifs), ce qui permet de **mesurer** la chaîne
complète sur des centaines de pannes.

## Résultats

Banc d'essai `scripts/benchmark.py` : pour chacun des 12 modes de défaillance, 20 pannes simulées
(75 min de marche saine, puis un défaut qui atteint sa sévérité maximale en 80 min), et 14 jours de
marche saine par équipement pour compter les fausses alarmes. Les réglages ont été choisis sur d'autres
graines aléatoires que celles du banc publié.

| Indicateur | Résultat |
|---|---|
| Pannes détectées | **239 / 240** (99,6 %) |
| Avance sur l'alarme de seuil classique | **47 min** (médiane) |
| Sévérité du défaut à la détection | de 6 à 24 % selon le défaut (médiane) |
| Bonne cause classée en tête | **94,6 %** dès l'alarme, 97,9 % dix minutes après |
| Fausses alarmes en marche normale | **1 en 56 jours-équipement** |

<details>
<summary>Détail par équipement et par défaut</summary>

| Équipement | Défaut | Détectés | Délai médian | Sévérité à la détection | Avance sur le seuil | Diagnostic à l'alarme | à +10 min |
|---|---|---:|---:|---:|---:|---:|---:|
| P-101 | Usure de roulement | 20/20 | 32 min | 24 % | 35 min | 95 % | 100 % |
|  | Désalignement de l'accouplement | 20/20 | 21 min | 12 % | 61 min | 95 % | 95 % |
|  | Cavitation | 20/20 | 14 min | 7 % | 57 min | 90 % | 100 % |
| C-201 | Défaut de refroidissement | 19/20 | 26 min | 17 % | 50 min | 100 % | 100 % |
|  | Fuite sur le réseau d'air | 20/20 | 24 min | 16 % | 47 min | 95 % | 95 % |
|  | Usure de roulement | 20/20 | 26 min | 17 % | 43 min | 95 % | 100 % |
| M-301 | Surcharge du convoyeur | 20/20 | 14 min | 6 % | 72 min | 100 % | 100 % |
|  | Patinage de la bande | 20/20 | 17 min | 9 % | 44 min | 100 % | 100 % |
|  | Usure de roulement | 20/20 | 30 min | 22 % | 40 min | 100 % | 100 % |
| V-401 | Balourd de la roue | 20/20 | 23 min | 14 % | 43 min | 85 % | 95 % |
|  | Colmatage des filtres | 20/20 | 15 min | 7 % | 56 min | 100 % | 100 % |
|  | Usure de roulement | 20/20 | 24 min | 15 % | 46 min | 80 % | 90 % |

Durées en temps usine simulé. Rapport complet : [`reports/benchmark.json`](reports/benchmark.json).
</details>

**À lire avec ces chiffres.** Les données sont simulées et le simulateur repose sur les mêmes connaissances
physiques que les signatures du moteur de diagnostic : le taux de bon diagnostic mesure la cohérence de la
chaîne, pas une précision garantie sur une machine réelle. Sur site, les modèles seraient appris sur
l'historique sain de chaque équipement et les signatures validées avec la maintenance.

## Les écrans

| | |
|---|---|
| ![Équipement](docs/screenshots/equipement.png) | ![Incident traité](docs/screenshots/incident-traite.png) |
| **Équipement** : chaque tendance avec son comportement normal prédit (bande ±3σ), le seuil classique et les alarmes. Ici, les chocs d'un roulement qui s'abîme, détectés avant que la vibration n'atteigne le seuil. | **Incident traité** : colmatage des filtres du ventilateur, alarme IA 51 min avant l'alarme de seuil, ordre de travail, intervention, retour à la normale. |
| ![Diagnostic](docs/screenshots/diagnostic.png) | ![Ordres de travail](docs/screenshots/ordres-de-travail.png) |
| **Diagnostic** : causes classées, indices relevés, urgence et fenêtre d'intervention, actions et pièces. | **Ordres de travail** : créés en un clic depuis un diagnostic, suivis jusqu'à la clôture. |
| ![Alarmes](docs/screenshots/alarmes.png) | ![Modèle et performances](docs/screenshots/modele-performances.png) |
| **Journal d'alarmes** : priorités, acquittement, alarmes actives ou terminées. | **Modèle et performances** : méthode, résultats du banc d'essai, qualité des modèles par équipement. |

L'interface suit les principes d'IHM haute performance (ISA-101) : fond neutre, couleur réservée aux
situations anormales, priorité d'alarme portée aussi par une forme (carré, triangle, losange) et un texte,
vue tableau pour chaque graphique.

## Comment ça marche

```mermaid
flowchart LR
  SIM["Simulateur d'usine<br/>4 équipements, 12 modes de défaillance"] -->|un relevé toutes les 30 s| NORM["Comportement normal<br/>régression par capteur"]
  NORM -->|écarts en σ et fluctuations| IF["Isolation Forest<br/>seuil calé sur la marche saine"]
  IF --> ALM["Logique d'alarme<br/>ISA-18.2"]
  NORM --> HEALTH["Indice de santé<br/>temps avant niveau critique"]
  ALM -->|alarme| DIAG["Diagnostic<br/>moteur expert ou agent LLM"]
  HEALTH --> DIAG
  DIAG --> WO["Ordre de travail"]
  WO --> API["FastAPI : REST et WebSocket"]
  API --> HMI["IHM de supervision"]
```

- **Comportement normal** : pour chaque capteur, une régression sur la charge instantanée et la charge filtrée
  (inertie thermique), apprise sur 60 h de marche saine, donne la valeur attendue et la dispersion normale σ.
  Chaque écart s'exprime en σ, c'est ce qui rend les alarmes explicables.
- **Détection** : une Isolation Forest note le motif des écarts instantanés, lissés et des fluctuations
  rapides (calculées sur les variations d'un relevé à l'autre, pour ne pas confondre une tendance avec une
  instabilité). Le seuil laisse passer 0,5 % des relevés sains ; l'alarme exige 5 relevés consécutifs au-dessus
  (2 min 30) et ne retombe qu'après 6 min sous 80 % du seuil.
- **Indice de santé** : écarts au-delà de 1,5σ, compressés et combinés, lissés ; la tendance des 24 dernières
  minutes donne le temps restant avant le niveau critique, avec un indice de confiance.
- **Diagnostic** : similarité entre le motif observé et la signature de chaque mode de défaillance de la machine.
  Le moteur expert fonctionne hors ligne. Avec une clé Groq, un agent LLM (sortie JSON contrainte) rédige le
  diagnostic à partir du même contexte et du classement du moteur expert ; en cas d'échec, le diagnostic expert
  reste affiché avec la raison.
- **Urgence** : critique si un seuil classique est franchi, si la santé passe sous 35 % ou si le niveau
  critique est prévu dans moins de 4 h (avec une confiance suffisante) ; élevée, modérée ou faible ensuite.

## Lancer le projet

Python 3.11 ou plus récent.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows : .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

Ouvrir http://127.0.0.1:8000. Au premier démarrage, les quatre modèles sont entraînés (une quinzaine de
secondes) puis mis en cache dans `models/`. L'application rejoue les huit dernières heures d'un poste :
un colmatage de filtres traité par un ordre de travail, et une usure de roulement en cours sur la pompe.
Le **banc de simulation** de chaque équipement permet d'injecter un défaut et de suivre sa détection.

Avec Docker :

```bash
docker build -t assistant-ia-industriel .
docker run -p 8000:8000 assistant-ia-industriel
```

Configuration (variables d'environnement ou fichier `.env`, voir [`.env.example`](.env.example)) :

| Variable | Rôle | Défaut |
|---|---|---|
| `GROQ_API_KEY` | active l'agent LLM ; sans clé, le moteur expert produit tous les diagnostics | vide |
| `GROQ_MODEL` | modèle utilisé par l'agent | `llama-3.3-70b-versatile` |
| `SIM_SPEED` | relevés par seconde (1 relevé = 30 s de temps usine) | `1` |
| `AUTO_FAULTS` | injecte de temps en temps un défaut sur un équipement sain | `1` |
| `SCENARIO` | rejoue le poste avec incident au démarrage | `1` |
| `SIM_SEED` | graine de la simulation | `2026` |
| `ASSISTANT_DB` | fichier SQLite (sinon en mémoire) | en mémoire |

Tests et banc d'essai :

```bash
pip install -r requirements-dev.txt
pytest                                  # 59 tests, environ 1 min
python scripts/benchmark.py             # environ 2 min, écrit reports/benchmark.json
```

## API

Documentation interactive sur `/docs`.

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/api/plant` | état de l'atelier, alarmes en cours |
| GET | `/api/assets/{id}` | capteurs, modes de défaillance, état détaillé |
| GET | `/api/assets/{id}/history?minutes=240` | mesures, valeurs attendues, indice d'anomalie, santé |
| POST | `/api/assets/{id}/diagnose` | diagnostic à la demande |
| POST | `/api/assets/{id}/inject` | banc de simulation : injecter un défaut `{fault, ramp_minutes}` |
| POST | `/api/assets/{id}/repair` | banc de simulation : réparer |
| GET | `/api/alarms?active=true` | journal d'alarmes |
| POST | `/api/alarms/{id}/ack`, `/api/alarms/ack-all` | acquittement |
| GET | `/api/diagnoses`, `/api/diagnoses/{id}` | diagnostics |
| GET, POST | `/api/work-orders` | ordres de travail, création depuis un diagnostic `{diagnosis_id}` |
| PATCH | `/api/work-orders/{id}` | changement de statut `{status}` |
| GET | `/api/model` | modèles et résultats du banc d'essai |
| GET, PUT | `/api/settings` | vitesse, défauts aléatoires, agent LLM |
| WS | `/ws` | flux temps réel |

## Structure

```
app/
  assets.py      équipements, capteurs, seuils et table des modes de défaillance (signatures, actions, pièces)
  simulator.py   simulateur physique simplifié, injection de défauts progressifs
  detection.py   comportement normal, Isolation Forest, indice de santé, logique d'alarme, cache des modèles
  diagnosis.py   moteur expert et agent LLM
  engine.py      boucle temps réel, alarmes, diagnostics automatiques, ordres de travail
  store.py       persistance SQLite (alarmes, diagnostics, ordres de travail)
  main.py        API FastAPI et WebSocket
static/          IHM de supervision (HTML, CSS, JavaScript sans framework)
scripts/benchmark.py
tests/
```

## Limites et suites possibles

- Les capteurs sont simulés. Le raccordement à des données réelles passerait par OPC UA ou MQTT à la place
  du simulateur, avec un apprentissage sur l'historique sain de chaque équipement.
- Un modèle par équipement, appris une fois : il faudrait le réapprendre après une modification de la machine
  ou de son régime, et suivre sa dérive.
- L'agent LLM n'est pas évalué par le banc d'essai (réponses non déterministes, clé nécessaire).

## Historique

La version 1 (tag [`v1`](https://github.com/rachidbr6/Assistant-IA-Industriel-Syst-me-de-Surveillance-Pr-dictive/tree/v1)) générait des relevés aléatoires indépendants, classés par une
Isolation Forest sur trois valeurs brutes, avec un texte de diagnostic rédigé par le LLM. La version 2 reprend
l'idée avec des machines qui ont une dynamique, une détection qui compare chaque mesure à son comportement
attendu, un diagnostic hors ligne, la gestion des alarmes et des ordres de travail, des tests et un banc
d'essai chiffré. Le rapport du projet initial est dans
[`Rapport_projet_assistant_ai_industiel.pdf`](Rapport_projet_assistant_ai_industiel.pdf).

## Auteur

**Rachid Bourjila**, élève ingénieur ENSGSI Nancy / Mines Rabat, spécialisation Industrie 4.0 et systèmes intelligents.
