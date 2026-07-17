from pathlib import Path

import pytest

from app.inventory import InventoryData, answer_inventory, build_inventory_report, inventory_coverage


INVENTORY_CSV = """inventory_id,snapshot_date,product,category,destination,supplier,market,status,capacity_units,booked_units,committed_units,available_units,released_units,expired_units,cancelled_units,unit_cost,selling_price,revenue,commitment_cost,release_deadline
I1,2026-01-01,A,Hotel,Nile,S1,UK,Open,100,80,90,15,3,2,1,10,20,1600,900,2026-01-05
I2,2026-01-02,B,Transport,Cairo,S2,UAE,Overbooked,50,55,50,0,0,0,2,10,20,1100,500,2026-01-20
I3,2026-02-01,A,Hotel,Nile,S1,UK,Release soon,100,40,80,50,5,5,3,10,20,800,800,2026-02-07
I4,2026-02-02,C,Excursion,Red Sea,S2,France,Open,50,25,40,20,3,2,1,10,20,500,400,2026-02-20
"""


@pytest.fixture
def inventory_dataset(tmp_path: Path):
    path = tmp_path / "inventory.csv"
    path.write_text(INVENTORY_CSV)
    dataset = InventoryData(str(path), path.name)
    yield dataset
    dataset.close()


def test_inventory_mapping_report_and_coverage(inventory_dataset: InventoryData):
    assert inventory_dataset.mapping["inventory_id"] == "inventory_id"
    assert inventory_dataset.status_values() == ["Open", "Overbooked", "Release soon"]

    report = build_inventory_report(inventory_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "inventory"
    assert cards["records"] == 4
    assert cards["products"] == 3
    assert cards["capacity"] == 300
    assert cards["booked"] == 200
    assert cards["available"] == 85
    assert cards["utilization"] == pytest.approx(100 * 200 / 300)
    assert cards["expired_rate"] == 3
    assert cards["overbooked"] == 5
    assert cards["release_risk"] == 65
    assert cards["commitment_cost"] == 2600
    assert cards["revenue"] == 4000
    assert cards["margin_contribution"] == 1400
    assert report["trend"]["result"]["rows"] == [
        ["2026-01", 150, 135, 15], ["2026-02", 150, 65, 70]
    ]

    coverage = inventory_coverage(inventory_dataset)
    assert coverage["mode"] == "inventory"
    assert coverage["ready"] == coverage["total"]


def test_inventory_verified_question_families(inventory_dataset: InventoryData):
    utilization = answer_inventory(inventory_dataset, "What is capacity utilization by product?")
    assert utilization.interpretation["metric"] == "utilization"
    assert utilization.result.rows[0] == ["B", 110.0]

    lowest = answer_inventory(inventory_dataset, "Which product has the lowest utilization?")
    assert lowest.result.rows[0] == ["C", 50.0]

    available = answer_inventory(inventory_dataset, "What available units remain by product?")
    assert available.result.rows[0] == ["A", 65]

    release = answer_inventory(inventory_dataset, "Which units are due for release within 7 days by product?")
    assert release.result.rows[0] == ["A", 65]

    contribution = answer_inventory(inventory_dataset, "What is margin contribution by product?")
    assert contribution.interpretation["metric"] == "margin_contribution"

    unsupported = answer_inventory(inventory_dataset, "Predict demand for next summer")
    assert unsupported.interpretation["supported"] is False


def test_inventory_rejects_invalid_or_duplicate_mapping(inventory_dataset: InventoryData):
    with pytest.raises(ValueError, match="Unknown inventory fields"):
        inventory_dataset.set_mapping({"mystery": "inventory_id"})
    with pytest.raises(ValueError, match="only be mapped once"):
        inventory_dataset.set_mapping({"inventory_id": "inventory_id", "product": "inventory_id"})
