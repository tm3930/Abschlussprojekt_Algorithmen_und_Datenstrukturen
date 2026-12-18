"""Tests des Pflichtkerns.

Start mit pytest:   pytest -p no:cacheprovider tests
Ohne pytest:        python tests/test_core.py
Die Tests brauchen kein pytest-Feature, damit sie auch ohne Installation laufen.
"""
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from simulation import ConfigurationError, PharmaLine                                          # noqa: E402
from state_machine import StationState, StationStateMachine, InvalidTransition  # noqa: E402
from warehouse import Batch, RawMaterialStore                                # noqa: E402

EXAMPLE_DB = os.path.join(os.path.dirname(HERE), "data", "example.json")


FIELDS = ("station_id", "position", "type", "processing_time", "cleaning_time", "buffer_capacity")

# Katalog aller Stationen ohne Position: (station_id, type, processing_time, cleaning_time, buffer_capacity)
CATALOG = [("PRESS", "press", 2, 4, None), ("METAL_DETECTOR", "metal_detector", 1, 0, 2),
           ("BLISTER", "blister", 1, 3, 3), ("CARTONER", "cartoner", 1, 1, 2),
           ("CHECKWEIGHER", "checkweigher", 1, 0, 2), ("LABELER", "labeler", 1, 2, 2),
           ("PALLETIZER", "palletizer", 2, 0, 4)]


def line_catalog(*ids):
    """Katalog mit sieben Stationen; die genannten IDs sind in dieser Reihenfolge
    verbaut, alle anderen haben position None."""
    position = {sid: i for i, sid in enumerate(ids, start=1)}
    return [(sid, position.get(sid), station_type, b, r, k) for sid, station_type, b, r, k in CATALOG]


def make_data(orders, batches, stations=None):
    """Kleine Stammdaten als dict; die Simulation braucht dafür keine Datenbank."""
    if stations is None:
        stations = [("PRESS", 1, "press", 2, 4, None), ("PALLETIZER", 2, "palletizer", 1, 0, 2)]
    return {
        "config": {},
        "products": [{"product_id": "P1", "material_id": "M1"}, {"product_id": "P2", "material_id": "M2"}],
        "stations": [dict(zip(FIELDS, s)) for s in stations],
        "raw_batches": [dict(zip(("batch_no", "material_id", "quantity", "expiry_tick"), b)) for b in batches],
        "orders": [dict(zip(("order_no", "product_id", "quantity", "arrival_tick", "due_tick"), o))
                   for o in orders],
    }


ORDERS = [(1, "P1", 6, 1, 60), (2, "P2", 4, 10, 45), (3, "P1", 3, 12, 80)]
BATCHES = [("C0001", "M1", 40, 300), ("C0002", "M1", 5, 120), ("C0003", "M2", 10, 200), ("C0004", "M2", 5, 8)]
# Entspricht data/example.json: Kontrollwaage vor Kartonierer, zwei Stationen nicht verbaut.
EXAMPLE_LINE = ("PRESS", "BLISTER", "CHECKWEIGHER", "CARTONER", "PALLETIZER")
EXAMPLE = make_data(ORDERS, BATCHES, line_catalog(*EXAMPLE_LINE))


def check_invariants(line, snaps):
    assert line.is_done(), "nicht alle Aufträge wurden fertig"
    for s in snaps:
        for p in s["buffers"].values():
            assert len(p["unit_ids"]) <= p["capacity"]
        in_stations = sum(1 for st in s["stations"] if st["unit_id"] is not None)
        in_buffers = sum(len(p["unit_ids"]) for p in s["buffers"].values())
        accounted = in_stations + in_buffers + s["finished_goods_store"]["count"]
        assert accounted == s["units_started"], "ein Gebinde ist verschwunden"
        assert s["raw_material_withdrawn"] == s["units_started"]
    for a in snaps[-1]["orders"]:
        assert a["status"] == "done" and a["finished"] == a["quantity"] and a["to_start"] == 0


def expect_error(stations, text_part):
    try:
        PharmaLine().load_data(make_data(ORDERS, BATCHES, stations))
    except ConfigurationError as e:
        assert text_part in str(e), f"unerwartete Meldung: {e}"
    else:
        raise AssertionError("ConfigurationError wurde nicht ausgelöst")


def simulate(d, max_ticks=500):
    line = PharmaLine()
    line.load_data(d)
    snaps = []
    while not line.is_done() and line.tick < max_ticks:
        line.step()
        snaps.append(line.snapshot())
    return line, snaps


def state(snap, station_id):
    return next(s["state"] for s in snap["stations"] if s["station_id"] == station_id)


def test_determinism():
    _, a = simulate(EXAMPLE)
    _, b = simulate(EXAMPLE)
    assert a == b


def test_invariants():
    check_invariants(*simulate(EXAMPLE))


def test_master_data_stays_unchanged():
    copy = repr(EXAMPLE)
    simulate(EXAMPLE)
    assert repr(EXAMPLE) == copy


def test_withdrawal_by_expiry_tick_and_lock():
    store = RawMaterialStore([Batch("C3", "M1", 5, 50), Batch("C1", "M1", 1, 20),
                           Batch("C2", "M1", 1, 20), Batch("C0", "M1", 9, 10)])
    # C0 ist in Takt 10 gesperrt (expiry_tick <= tick); bei Gleichstand gewinnt die kleinere Nummer.
    assert [store.withdraw("M1", 10) for _ in range(3)] == ["C1", "C2", "C3"]
    assert store.withdraw("M1", 50) is None        # C3 ist jetzt verfallen
    assert store.withdraw("M9", 1) is None         # unbekanntes Material
    assert store.find("C3").quantity == 4


def test_press_waits_without_raw_material_and_does_not_skip():
    # Auftrag 1 (dringender) hat kein Material, Auftrag 2 schon: die Presse wartet trotzdem.
    line, snaps = simulate(make_data(orders=[(1, "P1", 1, 1, 10), (2, "P2", 1, 1, 20)],
                             batches=[("C1", "M2", 5, 999)]), max_ticks=20)
    assert not line.is_done()
    assert all(state(s, "PRESS") == "WAITING" for s in snaps)


def test_cleaning_on_product_change():
    # Presse: Bearbeitung 2, Reinigung 4. Gebinde 1 (P1) in Takt 1 aufgenommen, in Takt 3
    # abgegeben; im selben Takt Gebinde 2 (P2) aufgenommen -> CLEANING in den Takten 3 bis 6,
    # PROCESSING ab Ende von Takt 7, Abgabe in Takt 9.
    line, snaps = simulate(make_data(orders=[(1, "P1", 1, 1, 10), (2, "P2", 1, 1, 20)],
                             batches=[("C1", "M1", 5, 999), ("C2", "M2", 5, 999)]))
    history = [state(s, "PRESS") for s in snaps[:9]]
    assert history == ["PROCESSING"] * 2 + ["CLEANING"] * 4 + ["PROCESSING"] * 2 + ["WAITING"]
    assert line.kpis()["cleaning_ticks"] == 4


def test_no_cleaning_without_product_change():
    line, _ = simulate(make_data(orders=[(1, "P1", 3, 1, 50)], batches=[("C1", "M1", 5, 999)]))
    assert line.kpis()["cleaning_ticks"] == 0


def test_blocking_when_buffer_full():
    # Langsamer Palettierer (5 Takte) mit Puffer der Größe 1 staut die Presse zurück.
    line, snaps = simulate(make_data(orders=[(1, "P1", 4, 1, 99)], batches=[("C1", "M1", 9, 999)],
                             stations=[("PRESS", 1, "press", 1, 0, None),
                                       ("PALLETIZER", 2, "palletizer", 5, 0, 1)]))
    assert line.is_done()
    assert any(state(s, "PRESS") == "BLOCKED" for s in snaps)
    assert all(len(s["buffers"]["PALLETIZER"]["unit_ids"]) <= 1 for s in snaps)


def test_urgent_order_preempts():
    # Auftrag 2 trifft in Takt 4 ein, hat aber den früheren Liefertermin. Die Presse
    # wählt je Gebinde neu: Gebinde 1 und 2 für Auftrag 1, Gebinde 3 für Auftrag 2,
    # danach weiter mit Auftrag 1. Das kostet zwei Reinigungen zu je 4 Takten.
    line, snaps = simulate(make_data(orders=[(1, "P1", 5, 1, 100), (2, "P2", 1, 4, 20)],
                             batches=[("C1", "M1", 9, 999), ("C2", "M2", 9, 999)]))
    finished = {a["order_no"]: a["finish_tick"] for a in snaps[-1]["orders"]}
    assert finished[2] < finished[1]
    sequence = sorted(line.finished_goods_store.units, key=lambda entry: entry[0].unit_id)
    assert [g.order_no for g, _ in sequence] == [1, 1, 2, 1, 1, 1]
    assert line.kpis()["cleaning_ticks"] == 8


def test_table_order_is_irrelevant():
    # Dieselbe Linie, einmal in Katalogreihenfolge und einmal rückwärts in der Tabelle.
    swapped = dict(EXAMPLE, stations=list(reversed(EXAMPLE["stations"])))
    line_a, a = simulate(EXAMPLE)
    line_b, b = simulate(swapped)
    assert [s.station_id for s in line_b.stations] == list(EXAMPLE_LINE)
    assert a == b


def test_uninstalled_stations_absent_from_line_and_snapshot():
    line, snaps = simulate(EXAMPLE)
    assert [s.station_id for s in line.stations] == list(EXAMPLE_LINE)
    assert [(s["station_id"], s["position"]) for s in snaps[0]["stations"]] == \
        list(zip(EXAMPLE_LINE, range(1, 6)))
    for missing in ("METAL_DETECTOR", "LABELER"):
        assert missing not in snaps[0]["buffers"]
        assert missing not in line.kpis()["utilization"]
    assert list(line.kpis()["utilization"]) == list(EXAMPLE_LINE)
    assert "PRESS" not in snaps[0]["buffers"]          # die Quelle hat keinen Puffer


def test_different_lines_from_same_catalog():
    variants = [
        ("PRESS", "PALLETIZER"),
        ("PRESS", "BLISTER", "CARTONER", "CHECKWEIGHER", "PALLETIZER"),
        ("PRESS", "METAL_DETECTOR", "BLISTER", "CHECKWEIGHER", "CARTONER", "PALLETIZER"),
        ("PRESS", "LABELER", "CARTONER", "BLISTER", "METAL_DETECTOR", "CHECKWEIGHER", "PALLETIZER"),
    ]
    end_ticks = []
    for ids in variants:
        line, snaps = simulate(make_data(ORDERS, BATCHES, line_catalog(*ids)))
        assert [s.station_id for s in line.stations] == list(ids)
        check_invariants(line, snaps)
        end_ticks.append(line.tick)
    assert len(set(end_ticks)) > 1, "die Linienvarianten sollten sich im Verlauf unterscheiden"


def test_error_duplicate_station_id():
    expect_error(line_catalog(*EXAMPLE_LINE) + [("BLISTER", None, "blister", 1, 3, 3)], "mehrfach")


def test_error_unknown_type():
    # Auch bei einer nicht verbauten Station.
    expect_error(line_catalog(*EXAMPLE_LINE) + [("ROBOT", None, "robot", 1, 0, 2)], "unbekannter Typ")


def test_error_duplicate_position():
    k = [("PRESS", 1, "press", 2, 4, None), ("BLISTER", 2, "blister", 1, 3, 3),
         ("CARTONER", 2, "cartoner", 1, 1, 2), ("PALLETIZER", 3, "palletizer", 2, 0, 4)]
    expect_error(k, "doppelt vergeben")


def test_error_position_gap():
    k = [("PRESS", 1, "press", 2, 4, None), ("BLISTER", 2, "blister", 1, 3, 3),
         ("PALLETIZER", 4, "palletizer", 2, 0, 4)]
    expect_error(k, "lückenlos")


def test_error_fewer_than_two_stations():
    expect_error(line_catalog("PRESS"), "mindestens zwei")


def test_error_first_station_not_press():
    expect_error(line_catalog("BLISTER", "PRESS", "PALLETIZER"), "Position 1 muss die Presse sein")


def test_error_last_station_not_palletizer():
    expect_error(line_catalog("PRESS", "PALLETIZER", "BLISTER"), "letzte Position muss der Palettierer sein")


def test_error_press_or_palletizer_mid_line():
    k = [("PRESS", 1, "press", 2, 4, None), ("PRESS_2", 2, "press", 2, 4, 2),
         ("PALLETIZER", 3, "palletizer", 2, 0, 4)]
    expect_error(k, "mitten in der Linie")
    k[1] = ("PALLETIZER_2", 2, "palletizer", 2, 0, 2)
    expect_error(k, "mitten in der Linie")


def test_error_buffer_missing():
    k = [("PRESS", 1, "press", 2, 4, None), ("BLISTER", 2, "blister", 1, 3, None),
         ("PALLETIZER", 3, "palletizer", 2, 0, 4)]
    expect_error(k, "buffer_capacity")


def test_example_file_matches_test_data():
    with open(EXAMPLE_DB, encoding="utf-8") as f:
        stations = list(json.load(f)["stations"].values())
    assert sorted(stations, key=lambda c: c["station_id"]) == \
        sorted(EXAMPLE["stations"], key=lambda c: c["station_id"])


def test_invalid_state_transition():
    fsm = StationStateMachine()
    try:
        fsm.transition(StationState.BLOCKED)       # WAITING -> BLOCKED gibt es nicht
    except InvalidTransition:
        pass
    else:
        raise AssertionError("InvalidTransition wurde nicht ausgelöst")
    assert fsm.state is StationState.WAITING
    fsm.transition(StationState.PROCESSING)
    fsm.transition(StationState.BLOCKED)
    fsm.transition(StationState.WAITING)


def test_loading_from_tinydb_is_read_only():
    try:
        import tinydb  # noqa: F401
    except ImportError:
        print("  (übersprungen: tinydb ist nicht installiert)")
        return
    with open(EXAMPLE_DB, "rb") as f:
        before = hashlib.sha256(f.read()).hexdigest()
    line = PharmaLine()
    line.load(EXAMPLE_DB)
    line.run()
    # Vergleich mit denselben Stammdaten, direkt als JSON gelesen (ohne TinyDB).
    with open(EXAMPLE_DB, encoding="utf-8") as f:
        tables = {name: list(rows.values()) for name, rows in json.load(f).items()}
    tables["config"] = tables["config"][0]
    _, snaps = simulate(tables)
    assert line.snapshot() == snaps[-1], "Laden über TinyDB und direktes Lesen liefern verschiedene Läufe"
    with open(EXAMPLE_DB, "rb") as f:
        assert hashlib.sha256(f.read()).hexdigest() == before


def test_generator_is_reproducible_and_solvable():
    import generate_database as generator
    for size in ("small", "large"):
        for team_number in (1, 4711, 9999):
            data = generator.generate(team_number, size)
            assert generator.to_tinydb_json(data) == generator.to_tinydb_json(generator.generate(team_number, size))
            assert data["config"] == {"team_number": str(team_number), "size": size}
            check_invariants(*simulate(data, max_ticks=100_000))
    assert generator.generate(1, "small") != generator.generate(2, "small")
    assert len(generator.generate(1, "large")["orders"]) > 10 * len(generator.generate(1, "small")["orders"]) - 1


def test_machine_animation_for_every_type_and_state():
    import xml.etree.ElementTree as ET
    from simulation import KNOWN_TYPES
    from ui_animations import machine_img, machine_svg
    for station_type in KNOWN_TYPES + ("robot",):          # unbekannter Typ: neutrale Ersatzgrafik
        for station_state in StationState:
            for color in ("#0072B2", None):
                svg = machine_svg(station_type, station_state.value, color, tick=3, duration=0.5)
                ET.fromstring(svg)                           # wohlgeformtes XML
                # Der Arbeitshub läuft nur im Zustand PROCESSING.
                assert ('class="machine run"' in svg) == (station_state is StationState.PROCESSING)
    assert machine_svg("press", "PROCESSING", None, 1) != machine_svg("press", "PROCESSING", None, 2)
    assert machine_img("press", "WAITING", None).startswith('<img src="data:image/svg+xml;base64,')


def test_source_wait_reason_and_order_overview():
    # Auftrag 2 trifft erst in Takt 10 ein: Dazwischen wartet die Presse und nennt den Grund.
    line = PharmaLine()
    line.load_data(make_data(orders=[(1, "P1", 1, 1, 50), (2, "P1", 1, 10, 60), (3, "P2", 1, 10, 90)],
                             batches=[("C1", "M1", 5, 999)]))
    assert line.material_flow()["source_wait"]["reason"] == "awaiting_order"      # Takt 0
    line.step()
    assert line.material_flow()["source_wait"] is None                            # arbeitet an Auftrag 1
    for _ in range(4):
        line.step()
    assert line.material_flow()["source_wait"] == {
        "reason": "awaiting_order", "order_no": 2, "arrival_tick": 10, "ticks_left": 5}
    overview = {o["order_no"]: o for o in line.order_overview()}
    assert (overview[2]["status"], overview[2]["arrival_tick"], overview[2]["arrives_in"]) == ("pending", 10, 5)
    assert overview[1]["arrives_in"] == 0
    before = line.snapshot()
    line.material_flow(), line.order_overview()
    assert line.snapshot() == before                                              # Abfragen ändern nichts
    for _ in range(20):
        line.step()
    # Auftrag 3 braucht M2, davon gibt es nichts: Die Presse wartet auf Rohstoff.
    assert line.material_flow()["source_wait"] == {"reason": "no_raw_material", "order_no": 3, "material_id": "M2"}


def test_text_view_has_stable_layout_and_changes_nothing():
    from text_view import render
    line = PharmaLine()
    line.load_data(EXAMPLE)
    before = line.snapshot()
    texts = [render(line)]
    assert line.snapshot() == before                       # die Textansicht liest nur
    assert "Auftrag 1 ab Takt 1" not in texts[0] and "trifft in Takt 1 ein" in texts[0]
    for _ in range(20):
        line.step()
        texts.append(render(line))
    # Feste Spalten: Zeilenzahl und Länge der Stationszeilen bleiben über alle Takte gleich.
    assert len({t.count("\n") for t in texts}) == 1
    station_rows = [[row for row in t.split("\n") if row[4:].startswith(EXAMPLE_LINE)] for t in texts]
    assert all(len(rows) == len(EXAMPLE_LINE) for rows in station_rows)
    assert len({tuple(len(row) for row in rows) for rows in station_rows}) == 1
    assert "TAKT 20" in texts[-1] and "bearbeiten" in texts[-1]


if __name__ == "__main__":
    failures = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, test in tests:
        try:
            test()
            print(f"PASSED  {name}")
        except Exception as e:  # noqa: BLE001
            failures += 1
            print(f"FAILED  {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failures} bestanden, {failures} fehlgeschlagen")
    sys.exit(1 if failures else 0)
