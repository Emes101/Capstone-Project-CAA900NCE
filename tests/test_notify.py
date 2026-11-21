"""Tests for the low-stock alert. The alert is a LOW_STOCK log line that Azure
Monitor turns into an email; here a fake records it instead.
Run from the repository root with: pytest"""

import logging

import pytest

import app as app_module
from inventory import Inventory
from notify import LOG_MARKER, LowStockNotifier, crossed_low_stock, message_for


def product(stock, level=5):
    return {"sku": "EL-1002", "name": "Power bank", "stock": stock, "reorder_level": level}


@pytest.mark.parametrize("before,after,expected", [
    (8, 6, False),   # still above the reorder level
    (6, 5, True),    # reached the reorder level
    (9, 2, True),    # jumped below it
    (5, 4, False),   # was already low: no second alert
    (3, 0, True),    # ran out
    (0, 0, False),   # nothing changed
])
def test_when_an_alert_is_due(before, after, expected):
    assert crossed_low_stock(product(after), before) is expected


def test_message_text():
    assert message_for(product(2)) == "Low stock: Power bank (2 left)"
    assert message_for(product(0)) == "Out of stock: Power bank"


def test_alert_is_written_to_the_log_for_azure_monitor(caplog):
    caplog.set_level(logging.WARNING, logger="stockwise.lowstock")
    assert LowStockNotifier().stock_changed(product(5), 7) is True
    record = caplog.records[-1]
    assert record.getMessage() == f"{LOG_MARKER} Low stock: Power bank (5 left)"
    assert record.low_stock_product == "Power bank" and record.stock_left == 5


def test_no_alert_when_already_low(caplog):
    caplog.set_level(logging.WARNING, logger="stockwise.lowstock")
    assert LowStockNotifier().stock_changed(product(4), 5) is False
    assert not caplog.records


def fake_notifier(monkeypatch):
    sent = []
    monkeypatch.setattr(app_module, "inventory", Inventory.from_file())
    monkeypatch.setattr(app_module, "notifier", LowStockNotifier(emit=lambda p, text: sent.append(text)))
    return sent


def test_sale_on_the_dashboard_triggers_the_alert(monkeypatch):
    sent = fake_notifier(monkeypatch)
    with app_module.app.test_client() as client:
        client.post("/owner/login", data={"email": "owner@stockwise.test", "password": "owner-pass-123"})
        client.post("/owner/sale", data={"sku": "EL-1001", "quantity": 12})  # 18 -> 6, reorder level 6
        client.post("/owner/sale", data={"sku": "EL-1001", "quantity": 1})   # already low: no second alert
    assert sent == ["Low stock: USB-C charger, 30 W (6 left)"]


def test_reservation_triggers_the_alert(monkeypatch):
    sent = fake_notifier(monkeypatch)
    with app_module.app.test_client() as client:
        client.post("/signup", data={"name": "Dee", "email": "dee-notify@example.com", "password": "dee-pass-123"})
        client.post("/shop/reserve", data={"sku": "CP-4003", "quantity": 2})  # webcam 6 -> 4, level 4
    assert sent == ["Low stock: HD webcam, 1080p (4 left)"]


def test_dashboard_shows_alert_status(monkeypatch):
    fake_notifier(monkeypatch)
    with app_module.app.test_client() as client:
        client.post("/owner/login", data={"email": "owner@stockwise.test", "password": "owner-pass-123"})
        monkeypatch.setattr(app_module, "LOW_STOCK_EMAILS_ON", True)
        assert b"Low-stock email alerts: <b>on" in client.get("/owner").data
