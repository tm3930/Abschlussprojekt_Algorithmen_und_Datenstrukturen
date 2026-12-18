"""Generator für Team-Datenbanken des Abschlussprojekts.

Erzeugt aus einer Teamnummer (der „Zufallszahl“) reproduzierbar eine
TinyDB-Datei mit Stammdaten, in zwei Größen:

    python generate_database.py 4711                  # kleine Datenbank
    python generate_database.py 4711 --size large     # Großdatenbank
    python generate_database.py                       # Teamnummer wird gewürfelt
    python generate_database.py 4711 --out data/x.json --no-verify

Reproduzierbarkeit: Dieselbe Teamnummer und dieselbe Größe ergeben eine
byte-identische Datei. Der Zufallsgenerator wird mit einem String gesät
(`random.Random("4711-small")`); das ist anders als `hash()` unabhängig von
`PYTHONHASHSEED`, vom Betriebssystem und vom Programmlauf.

Lösbarkeit: Je Material gibt es eine Reservecharge, die den gesamten Bedarf
deckt und erst nach dem spätesten denkbaren Ende des Laufs verfällt. Damit
werden alle Aufträge fertig, egal wie die übrigen Chargen verfallen. Nach dem
Erzeugen wird das zusätzlich mit der Referenzimplementierung nachgerechnet.

Aufwand: O(S + P + B log B + O log O) Zeit für S Stationen, P Produkte,
B Chargen und O Aufträge (die Logarithmen stammen vom Sortieren), O(S + P + B + O)
Platz. Die Prüfung mit der Referenz kostet zusätzlich einen Simulationslauf.
"""
import argparse
import json
import os
import random
import sys
from dataclasses import dataclass

HERE = os.path.dirname(os.path.abspath(__file__))

# Katalog: (station_id, type). Presse und Palettierer sind immer verbaut.
PRESS = ("PRESS", "press")
PALLETIZER = ("PALLETIZER", "palletizer")
OPTIONAL_STATIONS = [("METAL_DETECTOR", "metal_detector"), ("BLISTER", "blister"),
                     ("CHECKWEIGHER", "checkweigher"), ("CARTONER", "cartoner"),
                     ("LABELER", "labeler")]
TABLE_ORDER = [PRESS, OPTIONAL_STATIONS[0], OPTIONAL_STATIONS[1], OPTIONAL_STATIONS[3],
               OPTIONAL_STATIONS[2], OPTIONAL_STATIONS[4], PALLETIZER]

PRODUCT_NAMES = ["Ibuprofen 400", "Paracetamol 500", "Metformin 850", "Amoxicillin 500",
                 "Omeprazole 20", "Loratadine 10", "Cetirizine 10", "Diclofenac 50",
                 "Naproxen 250", "Simvastatin 40"]


@dataclass(frozen=True)
class SizeProfile:
    """Wertebereiche einer Größenvariante; alle Bereiche sind einschließlich."""
    installed_optional: tuple[int, int]     # Anzahl verbauter Stationen zwischen Presse und Palettierer
    products: tuple[int, int]
    materials: tuple[int, int]
    orders: tuple[int, int]
    order_quantity: tuple[int, int]
    extra_batches: tuple[int, int]          # zusätzliche Chargen je Material neben der Reserve
    extra_batch_quantity: tuple[int, int]


PROFILES = {
    "small": SizeProfile(installed_optional=(2, 3), products=(2, 2), materials=(2, 2),
                         orders=(3, 4), order_quantity=(2, 6),
                         extra_batches=(1, 1), extra_batch_quantity=(3, 6)),
    "large": SizeProfile(installed_optional=(3, 5), products=(6, 8), materials=(4, 5),
                         orders=(40, 60), order_quantity=(5, 25),
                         extra_batches=(3, 5), extra_batch_quantity=(5, 40)),
}


def generate(team_number: int, size: str = "small") -> dict:
    """Liefert die Stammdaten als dict mit den Schlüsseln config, products,
    stations, raw_batches und orders (dieselbe Form wie `load_master_data`)."""
    if size not in PROFILES:
        raise ValueError(f"unbekannte Größe '{size}', erlaubt: {sorted(PROFILES)}")
    profile = PROFILES[size]
    rng = random.Random(f"{team_number}-{size}")

    stations = _make_stations(rng, profile)
    products = _make_products(rng, profile)
    press_time = next(s["processing_time"] for s in stations if s["type"] == "press")
    orders = _make_orders(rng, profile, products, press_time)
    batches = _make_batches(rng, profile, products, orders, stations, press_time)
    return {"config": {"team_number": str(team_number), "size": size},
            "products": products, "stations": stations, "raw_batches": batches, "orders": orders}


def _make_stations(rng: random.Random, profile: SizeProfile) -> list[dict]:
    count = rng.randint(*profile.installed_optional)
    chosen = rng.sample(OPTIONAL_STATIONS, count)       # Auswahl und Reihenfolge der Linie
    position = {PRESS[0]: 1, PALLETIZER[0]: count + 2}
    position.update({station_id: i for i, (station_id, _) in enumerate(chosen, start=2)})

    stations = []
    for station_id, station_type in TABLE_ORDER:        # die Tabellenreihenfolge ist bewusst nicht die Linie
        if station_type == "press":
            processing, cleaning, capacity = rng.randint(1, 3), rng.randint(2, 5), None
        elif station_type == "palletizer":
            processing, cleaning, capacity = rng.randint(1, 3), 0, rng.randint(2, 5)
        else:
            processing, cleaning, capacity = rng.randint(1, 2), rng.randint(0, 3), rng.randint(2, 4)
        stations.append({"station_id": station_id, "position": position.get(station_id),
                         "type": station_type, "processing_time": processing,
                         "cleaning_time": cleaning, "buffer_capacity": capacity})
    return stations


def _make_products(rng: random.Random, profile: SizeProfile) -> list[dict]:
    product_count = rng.randint(*profile.products)
    material_count = min(rng.randint(*profile.materials), product_count)
    names = rng.sample(PRODUCT_NAMES, product_count)
    # Jedes Material wird von mindestens einem Produkt gebraucht; die übrigen
    # Produkte teilen sich Materialien (mehrere Produkte je Rohstoff).
    materials = [f"M{i}" for i in range(1, material_count + 1)]
    assigned = materials + [rng.choice(materials) for _ in range(product_count - material_count)]
    rng.shuffle(assigned)
    return [{"product_id": f"P{i}", "name": name, "material_id": material}
            for i, (name, material) in enumerate(zip(names, assigned), start=1)]


def _make_orders(rng: random.Random, profile: SizeProfile, products: list[dict],
                 press_time: int) -> list[dict]:
    count = rng.randint(*profile.orders)
    quantities = [rng.randint(*profile.order_quantity) for _ in range(count)]
    # Grobe Laufzeit, wenn die Presse ohne Pause arbeitet; daran orientieren
    # sich Eingangs- und Liefertakte, damit Aufträge sich überlappen.
    load = sum(quantities) * press_time
    arrivals = sorted([1] + [rng.randint(1, max(2, load * 2 // 3)) for _ in range(count - 1)])

    orders = []
    for number, (arrival, quantity) in enumerate(zip(arrivals, quantities), start=1):
        # Spielraum bis zum Liefertakt: mindestens die eigene Fertigungszeit plus Durchlauf,
        # höchstens etwa die anderthalbfache Gesamtlast. So gibt es pünktliche und verspätete Aufträge.
        shortest = quantity * press_time + 15
        slack = rng.randint(shortest, max(shortest + 1, load * 3 // 2 + 20))
        orders.append({"order_no": number, "product_id": rng.choice(products)["product_id"],
                       "quantity": quantity, "arrival_tick": arrival, "due_tick": arrival + slack})
    if count >= 5:
        # Gleichstand beim Liefertakt erzwingen: hier entscheidet die kleinere order_no.
        a, b = rng.sample(range(count), 2)
        orders[b]["due_tick"] = max(orders[a]["due_tick"], orders[b]["arrival_tick"] + 1)
    return orders


def _make_batches(rng: random.Random, profile: SizeProfile, products: list[dict],
                  orders: list[dict], stations: list[dict], press_time: int) -> list[dict]:
    material_of = {p["product_id"]: p["material_id"] for p in products}     # O(1) im Mittel je Zugriff
    demand: dict[str, int] = {}
    first_arrival: dict[str, int] = {}
    for o in orders:
        material = material_of[o["product_id"]]
        demand[material] = demand.get(material, 0) + o["quantity"]
        first_arrival[material] = min(first_arrival.get(material, o["arrival_tick"]), o["arrival_tick"])

    # Obere Schranke für das Ende des Laufs: Selbst wenn jedes Gebinde die Linie
    # allein durchläuft und jede Station jedes Mal reinigt, ist danach alles fertig.
    installed = [s for s in stations if s["position"] is not None]
    per_unit = sum(s["processing_time"] + s["cleaning_time"] for s in installed)
    total_units = sum(o["quantity"] for o in orders)
    horizon = max(o["arrival_tick"] for o in orders) + total_units * per_unit + 100
    load = total_units * press_time

    drafts = []     # (material_id, quantity, expiry_tick)
    for material in sorted({p["material_id"] for p in products}):
        needed = demand.get(material, 0)
        # Reservecharge: deckt den ganzen Bedarf und verfällt erst nach der Schranke.
        drafts.append((material, needed + rng.randint(5, 20), horizon + rng.randint(0, 200)))
        expiries = []
        for _ in range(rng.randint(*profile.extra_batches)):
            expiry = rng.randint(5, max(6, load))
            expiries.append(expiry)
            drafts.append((material, rng.randint(*profile.extra_batch_quantity), expiry))
        if len(expiries) >= 2:
            # Gleichstand beim Verfallstakt: hier entscheidet die kleinere batch_no.
            drafts.append((material, rng.randint(*profile.extra_batch_quantity), expiries[0]))
        if first_arrival.get(material, 0) > 3:
            # Charge, die verfällt, bevor der erste passende Auftrag eintrifft: wird nie verwendet.
            drafts.append((material, rng.randint(*profile.extra_batch_quantity),
                           rng.randint(2, first_arrival[material] - 1)))

    rng.shuffle(drafts)     # die Chargennummer sagt nichts über Material oder Verfall
    return [{"batch_no": f"C{i:04d}", "material_id": material, "quantity": quantity, "expiry_tick": expiry}
            for i, (material, quantity, expiry) in enumerate(drafts, start=1)]


# ------------------------------------------------------------------ Ausgabe
def to_tinydb_json(data: dict) -> str:
    """Formatiert die Stammdaten wie eine TinyDB-Datei: je Tabelle ein Objekt
    mit fortlaufenden Dokument-IDs ab "1", eine Zeile je Dokument."""
    tables = {"config": [data["config"]], "products": data["products"], "stations": data["stations"],
              "raw_batches": data["raw_batches"], "orders": data["orders"]}
    blocks = []
    for name, rows in tables.items():
        lines = [f'    "{doc_id}": {json.dumps(row, ensure_ascii=False)}'
                 for doc_id, row in enumerate(rows, start=1)]
        blocks.append(f'  "{name}": {{\n' + ",\n".join(lines) + "\n  }")
    return "{\n" + ",\n".join(blocks) + "\n}\n"


def write_database(data: dict, path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(to_tinydb_json(data))


def verify(data: dict, max_ticks: int = 1_000_000) -> dict:
    """Rechnet die Daten mit der Referenzimplementierung durch und liefert die
    Kennzahlen. Löst einen Fehler aus, wenn nicht alle Aufträge fertig werden."""
    from simulation import PharmaLine     # nur hier, damit der Generator sonst eigenständig bleibt
    line = PharmaLine()
    line.load_data(data)
    line.run(max_ticks=max_ticks)
    if not line.is_done():
        raise RuntimeError(f"nicht alle Aufträge wurden bis Takt {max_ticks} fertig")
    return line.kpis()


def default_path(team_number: int, size: str) -> str:
    return os.path.join(HERE, "data", f"team_{team_number}_{size}.json")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Erzeugt reproduzierbar eine Team-Datenbank.")
    parser.add_argument("team_number", type=int, nargs="?",
                        help="Zufallszahl des Teams; ohne Angabe wird eine gewürfelt")
    parser.add_argument("--size", choices=sorted(PROFILES), default="small",
                        help="small: wenige Aufträge und Chargen; large: Großdatenbank")
    parser.add_argument("--out", help="Zieldatei; Standard: data/team_<nummer>_<größe>.json")
    parser.add_argument("--no-verify", action="store_true",
                        help="nicht mit der Referenzimplementierung nachrechnen")
    args = parser.parse_args(argv)

    team_number = args.team_number
    if team_number is None:
        team_number = random.SystemRandom().randint(1000, 9999)

    data = generate(team_number, args.size)
    kpis = None if args.no_verify else verify(data)     # erst prüfen, dann schreiben
    path = args.out or default_path(team_number, args.size)
    write_database(data, path)

    installed = sorted((s for s in data["stations"] if s["position"] is not None), key=lambda s: s["position"])
    print(f"Teamnummer {team_number}, Größe {args.size}: {path}")
    print(f"  Linie:     {' -> '.join(s['station_id'] for s in installed)}")
    print(f"  Produkte:  {len(data['products'])}, Chargen: {len(data['raw_batches'])}, "
          f"Aufträge: {len(data['orders'])}, Gebinde: {sum(o['quantity'] for o in data['orders'])}")
    if kpis is not None:
        print(f"  Referenz:  fertig nach Takt {kpis['tick']}, Verspätung {kpis['tardiness_total']}, "
              f"Reinigungstakte {kpis['cleaning_ticks']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
