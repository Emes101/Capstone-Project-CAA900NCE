"""Tests for "Update inventory" after a YOLO shelf scan: update existing products, create new ones."""

import sys
from pathlib import Path

import mongomock
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import app as app_module  # noqa: E402
import shelf_scan  # noqa: E402
import stock_count  # noqa: E402
from inventory import Inventory, StockError  # noqa: E402
from mongo_inventory import MongoInventory  # noqa: E402


@pytest.fixture(params=["memory", "mongo"])
def inv(request):
    if request.param == "memory":
        return Inventory.from_file()
    inventory = MongoInventory(mongomock.MongoClient()["stockwise"]["products"])
    inventory.seed_if_empty()
    return inventory


# ---------- Rules ----------

def test_existing_product_gets_the_counted_stock(inv):
    result = stock_count.apply_scan(inv, [{"label": "mouse", "count": "7"}])
    assert inv.get("CP-4001")["stock"] == 7
    assert result["updated"] == ["Wireless mouse: 12 → 7"]


def test_unknown_object_becomes_a_new_product(inv):
    result = stock_count.apply_scan(inv, [{"label": "cup", "count": "4", "price": "8.50"}])
    cup = inv.get("YO-CUP")
    assert cup["name"] == "Cup" and cup["stock"] == 4 and cup["price"] == 8.5
    assert cup["category"] == "Scanned items" and cup["reorder_level"] == 2
    assert result["created"] == ["Cup (4 in stock, $8.50)"]
    assert cup in inv.search("scanned")


def test_second_scan_updates_the_product_it_created(inv):
    stock_count.apply_scan(inv, [{"label": "cell phone", "count": "3", "price": "199"}])
    result = stock_count.apply_scan(inv, [{"label": "cell phone", "count": "5"}])  # no price needed now
    assert inv.get("YO-CELL-PHONE")["stock"] == 5
    assert result["updated"] == ["Cell phone: 3 → 5"] and not result["created"]


def test_product_with_the_same_name_is_updated_not_duplicated(inv):
    inv.add_product({"sku": "OS-9000", "name": "Scissors", "category": "Office supplies",
                     "price": 4.99, "stock": 10, "reorder_level": 3, "supplier": "Paperline"})
    stock_count.apply_scan(inv, [{"label": "scissors", "count": "6"}])
    assert inv.get("OS-9000")["stock"] == 6
    with pytest.raises(StockError):
        inv.get("YO-SCISSORS")


def test_new_product_needs_a_price(inv):
    result = stock_count.apply_scan(inv, [{"label": "cup", "count": "4", "price": ""}])
    assert result["skipped"] == ["cup: add a price to create it"]
    with pytest.raises(StockError):
        inv.get("YO-CUP")


@pytest.mark.parametrize("row", [
    {"label": "mouse", "count": "-1"},
    {"label": "mouse", "count": "lots"},
    {"label": "mouse", "count": "10001"},
    {"label": "cup", "count": "1", "price": "free"},
    {"label": "cup", "count": "1", "price": "0"},
    {"label": "rocket ship", "count": "1", "price": "5"},     # not a YOLO label
    {"label": {"$ne": None}, "count": "1", "price": "5"},     # injection attempt
])
def test_bad_rows_change_nothing(inv, row):
    before = {p["sku"]: p["stock"] for p in inv.all()}
    result = stock_count.apply_scan(inv, [row])
    assert result["skipped"] and not result["updated"] and not result["created"]
    assert {p["sku"]: p["stock"] for p in inv.all()} == before


def test_low_stock_alert_runs_when_a_count_is_low(inv):
    seen = []
    stock_count.apply_scan(inv, [{"label": "mouse", "count": "1"}],
                           on_stock_change=lambda product, before: seen.append((product["sku"], before)))
    assert seen == [("CP-4001", 12)]


def test_duplicate_sku_is_refused(inv):
    with pytest.raises(StockError):
        inv.add_product({"sku": "CP-4001", "name": "Copy", "category": "x", "price": 1,
                         "stock": 1, "reorder_level": 1, "supplier": "x"})


def test_rows_from_form_only_takes_ticked_rows():
    form = {"items": "3",
            "item-0-label": "mouse", "item-0-count": "2", "item-0-apply": "on",
            "item-1-label": "cup", "item-1-count": "1",
            "item-2-label": "tv", "item-2-count": "1", "item-2-price": "300", "item-2-apply": "on"}
    assert stock_count.rows_from_form(form) == [
        {"label": "mouse", "count": "2", "price": ""},
        {"label": "tv", "count": "1", "price": "300"},
    ]
    assert stock_count.rows_from_form({"items": "lots"}) == []


def test_scan_rows_link_to_products_and_tick_sensible_rows():
    products = [{"sku": "CP-4001", "name": "Wireless mouse", "stock": 12},
                {"sku": "YO-CUP", "name": "Cup", "stock": 2}]
    rows = {r["object"]: r for r in shelf_scan.compare({"mouse": 3, "cup": 1, "person": 1}, products)}
    assert rows["mouse"]["sku"] == "CP-4001" and rows["mouse"]["tick"] is True
    assert rows["cup"]["sku"] == "YO-CUP"            # created by an earlier scan
    assert rows["person"]["sku"] is None and rows["person"]["tick"] is False
    assert rows["keyboard"]["tick"] is False         # not in the photo: never set to 0 by default


# ---------- Page ----------

@pytest.fixture
def owner_client(monkeypatch):
    monkeypatch.setattr(app_module, "inventory", Inventory.from_file())
    client = app_module.app.test_client()
    with client.session_transaction() as s:
        s["user"] = {"email": "owner@stockwise.test", "name": "Michael", "role": "owner"}
    return client


def test_update_inventory_button(owner_client):
    form = {"items": "2",
            "item-0-label": "mouse", "item-0-count": "9", "item-0-apply": "on",
            "item-1-label": "cup", "item-1-count": "4", "item-1-price": "8.50", "item-1-apply": "on"}
    response = owner_client.post("/owner/shelf-scan/apply", data=form, follow_redirects=True)
    assert b"Stock updated: Wireless mouse: 12 \xe2\x86\x92 9" in response.data
    assert b"New products added: Cup" in response.data
    assert app_module.inventory.get("CP-4001")["stock"] == 9
    assert b"img/products/scanned.svg" in response.data  # new product gets the generic picture


def test_nothing_ticked(owner_client):
    response = owner_client.post("/owner/shelf-scan/apply", data={"items": "1", "item-0-label": "mouse",
                                                                 "item-0-count": "1"}, follow_redirects=True)
    assert b"Nothing was ticked" in response.data
    assert app_module.inventory.get("CP-4001")["stock"] == 12


def test_customers_cannot_update_inventory(owner_client):
    with owner_client.session_transaction() as s:
        s["user"] = {"email": "ana@example.com", "name": "Ana", "role": "customer"}
    response = owner_client.post("/owner/shelf-scan/apply",
                                 data={"items": "1", "item-0-label": "mouse", "item-0-count": "0", "item-0-apply": "on"})
    assert response.status_code == 403
    assert app_module.inventory.get("CP-4001")["stock"] == 12


def test_scan_page_shows_the_update_button(owner_client):
    photo = (Path(__file__).parent / "data" / "coco_000000000643.jpg").read_bytes()
    from io import BytesIO
    page = owner_client.post("/owner/shelf-scan", data={"photo": (BytesIO(photo), "shelf.jpg")},
                             content_type="multipart/form-data").data
    assert b"Update inventory" in page and b'name="item-0-label"' in page
