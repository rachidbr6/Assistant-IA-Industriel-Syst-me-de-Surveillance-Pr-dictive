"""Plant catalogue: equipment, sensors, alarm limits, fault modes and maintenance knowledge.

The plant is a fictional machining shop: a cooling-water pump, an air compressor, a part
conveyor and a fume-extraction fan. Alarm limits follow common practice (ISO 10816 vibration
zones, insulation class temperatures); values are illustrative.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Sensor:
    key: str
    label: str
    unit: str
    scale: tuple[float, float]          # display range of the analog indicator
    low: float | None = None            # low alarm limit
    high: float | None = None           # high alarm limit
    decimals: int = 1


@dataclass(frozen=True)
class FaultMode:
    key: str
    label: str
    description: str
    signature: dict[str, float]         # expected deviation per channel (+ up, − down; 2 = strong)
    actions: tuple[str, ...]
    parts: tuple[str, ...]
    duration_h: float
    skill: str


@dataclass(frozen=True)
class Asset:
    id: str
    name: str
    kind: str
    area: str
    sensors: tuple[Sensor, ...]
    faults: tuple[str, ...]
    fluctuation: tuple[str, ...] = ("vib",)   # sensors whose short-term variability is monitored
    rated: dict[str, str] = field(default_factory=dict)

    def sensor(self, key: str) -> Sensor:
        return next(s for s in self.sensors if s.key == key)

    @property
    def channels(self) -> list[str]:
        """Explanation channels: one per sensor + one per monitored fluctuation."""
        return [s.key for s in self.sensors] + [f"{k}_fluct" for k in self.fluctuation]


ASSETS: tuple[Asset, ...] = (
    Asset(
        id="P-101", name="Pompe de refroidissement", kind="pump", area="Circuit d'eau glacée des centres d'usinage",
        sensors=(
            Sensor("temp", "Température palier", "°C", (20, 100), high=85),
            Sensor("vib", "Vibration palier", "mm/s", (0, 12), high=7.1, decimals=2),
            Sensor("pressure", "Pression refoulement", "bar", (0, 8), low=4.2, decimals=2),
            Sensor("flow", "Débit", "m³/h", (0, 180), low=75),
            Sensor("current", "Courant moteur", "A", (0, 60), high=52),
        ),
        faults=("bearing_wear", "misalignment", "cavitation"),
        fluctuation=("vib", "pressure"),
        rated={"Moteur": "22 kW, 1 480 tr/min", "Point nominal": "130 m³/h à 5,5 bar"},
    ),
    Asset(
        id="C-201", name="Compresseur d'air à vis", kind="compressor", area="Réseau d'air comprimé 7 bar",
        sensors=(
            Sensor("temp", "Température refoulement", "°C", (40, 120), high=105),
            Sensor("vib", "Vibration", "mm/s", (0, 12), high=7.1, decimals=2),
            Sensor("pressure", "Pression réseau", "bar", (4, 9), low=6.2, decimals=2),
            Sensor("current", "Courant moteur", "A", (0, 130), high=110),
        ),
        faults=("overheating", "air_leak", "bearing_wear"),
        rated={"Moteur": "45 kW", "Débit": "7,4 m³/min à 7 bar"},
    ),
    Asset(
        id="M-301", name="Convoyeur à bande", kind="conveyor", area="Transfert des pièces vers le contrôle qualité",
        sensors=(
            Sensor("temp", "Température bobinage", "°C", (20, 140), high=120),
            Sensor("vib", "Vibration réducteur", "mm/s", (0, 8), high=4.5, decimals=2),
            Sensor("current", "Courant moteur", "A", (0, 30), high=22),
            Sensor("speed", "Vitesse bande", "m/min", (0, 40), low=28),
        ),
        faults=("overload", "belt_slip", "bearing_wear"),
        fluctuation=("vib", "speed"),
        rated={"Moteur": "7,5 kW sur variateur", "Consigne": "32 m/min"},
    ),
    Asset(
        id="V-401", name="Ventilateur d'extraction", kind="fan", area="Captage des fumées et brouillards d'huile",
        sensors=(
            Sensor("temp", "Température palier", "°C", (20, 100), high=80),
            Sensor("vib", "Vibration palier", "mm/s", (0, 12), high=7.1, decimals=2),
            Sensor("current", "Courant moteur", "A", (0, 35), high=27),
            Sensor("airflow", "Débit d'air", "m³/h", (0, 26000), low=15000, decimals=0),
        ),
        faults=("imbalance", "filter_clogging", "bearing_wear"),
        rated={"Moteur": "15 kW", "Débit nominal": "21 000 m³/h"},
    ),
)

ASSET_BY_ID = {a.id: a for a in ASSETS}


FAULTS: dict[str, FaultMode] = {f.key: f for f in (
    FaultMode(
        "bearing_wear", "Usure de roulement",
        "Écaillage progressif des pistes : des chocs intermittents apparaissent, la vibration monte, puis l'échauffement suit.",
        {"vib": 2.0, "vib_fluct": 1.8, "temp": 0.9, "current": 0.2},
        ("Confirmer par analyse vibratoire (spectre d'enveloppe, fréquences de défaut BPFO/BPFI)",
         "Contrôler l'état et la quantité de graisse ; regraisser si le roulement n'est pas encore bruyant",
         "Planifier le remplacement du roulement côté accouplement à l'arrêt le plus proche",
         "Après intervention : relevé vibratoire de référence et surveillance renforcée 48 h"),
        ("Roulement à billes (référence plaque)", "Graisse haute température", "Joint à lèvre"),
        3.5, "Mécanicien + technicien vibration",
    ),
    FaultMode(
        "misalignment", "Désalignement de l'accouplement",
        "Défaut d'alignement moteur/pompe : vibration élevée et stable, courant et échauffement en légère hausse.",
        {"vib": 1.8, "temp": 0.8, "current": 1.0},
        ("Mesurer l'alignement au laser (décalage et angularité)",
         "Vérifier le serrage des pieds et l'absence de pied boiteux",
         "Réaligner selon les tolérances constructeur puis contrôler l'usure de l'élément élastique"),
        ("Élément élastique d'accouplement", "Cales calibrées"),
        2.0, "Mécanicien",
    ),
    FaultMode(
        "cavitation", "Cavitation",
        "Pression d'aspiration insuffisante : chute et instabilité de pression et de débit, bruit hydraulique.",
        {"pressure": -1.8, "flow": -1.6, "pressure_fluct": 2.0, "vib": 1.0, "vib_fluct": 1.4, "current": -0.9},
        ("Vérifier le niveau de la bâche et l'ouverture des vannes d'aspiration",
         "Nettoyer le filtre d'aspiration",
         "Réduire le débit demandé jusqu'à retour de la pression nominale",
         "Inspecter la roue au prochain arrêt (érosion par cavitation)"),
        ("Tamis de filtre d'aspiration",),
        1.5, "Opérateur + mécanicien",
    ),
    FaultMode(
        "overheating", "Défaut de refroidissement",
        "Échange thermique dégradé (radiateur encrassé, ventilateur ou thermostat d'huile) : la température de refoulement dérive.",
        {"temp": 2.0, "current": 0.6},
        ("Contrôler le niveau d'huile et l'état du filtre à huile",
         "Nettoyer le radiateur d'huile et vérifier le ventilateur de refroidissement",
         "Vérifier la vanne thermostatique",
         "Réduire la charge ou basculer sur le compresseur de secours si la température dépasse 100 °C"),
        ("Filtre à huile", "Huile compresseur"),
        2.5, "Technicien maintenance",
    ),
    FaultMode(
        "air_leak", "Fuite sur le réseau d'air",
        "Fuite en aval : la pression réseau baisse et le compresseur reste en charge plus longtemps (courant moyen en hausse).",
        {"pressure": -1.6, "current": 2.0},
        ("Lancer une campagne de détection de fuites (ultrasons) sur le réseau",
         "Vérifier purgeurs, raccords rapides et flexibles des centres d'usinage",
         "Isoler la zone fuyarde pour confirmer"),
        ("Raccords et joints", "Flexible pneumatique"),
        2.0, "Technicien maintenance",
    ),
    FaultMode(
        "overload", "Surcharge du convoyeur",
        "Effort résistant anormal (bande coincée, rouleau grippé, surcharge produit) : courant et échauffement du bobinage montent.",
        {"current": 2.0, "temp": 1.8, "speed": -0.4},
        ("Inspecter le convoyeur : corps étrangers, rouleaux grippés, tension de bande",
         "Vérifier la charge transportée par rapport à la capacité nominale",
         "Contrôler le réducteur (niveau d'huile, échauffement)"),
        ("Rouleaux porteurs",),
        1.5, "Mécanicien",
    ),
    FaultMode(
        "belt_slip", "Patinage de la bande",
        "Perte d'adhérence entre tambour et bande : la vitesse bande chute et devient instable alors que le moteur décharge.",
        {"speed": -2.0, "speed_fluct": 1.6, "current": -1.0, "vib": 0.7},
        ("Contrôler et ajuster la tension de la bande",
         "Nettoyer le tambour moteur et vérifier son revêtement",
         "Vérifier l'usure et l'allongement de la bande"),
        ("Revêtement de tambour",),
        1.5, "Mécanicien",
    ),
    FaultMode(
        "imbalance", "Balourd de la roue",
        "Encrassement ou érosion de la roue : vibration à la fréquence de rotation, élevée et stable.",
        {"vib": 2.0, "temp": 0.4, "current": 0.3},
        ("Nettoyer la roue (dépôts d'huile et de poussières)",
         "Contrôler l'équilibrage sur site et rééquilibrer si nécessaire",
         "Vérifier le serrage de la roue sur l'arbre"),
        ("Masselottes d'équilibrage",),
        3.0, "Mécanicien + technicien vibration",
    ),
    FaultMode(
        "filter_clogging", "Colmatage des filtres",
        "Perte de charge croissante : le débit d'air baisse et le moteur décharge (moins d'air déplacé).",
        {"airflow": -2.0, "current": -1.4, "temp": 0.3},
        ("Contrôler la perte de charge des filtres",
         "Remplacer les médias filtrants colmatés",
         "Vérifier l'ouverture des registres"),
        ("Médias filtrants",),
        1.0, "Opérateur maintenance",
    ),
)}
