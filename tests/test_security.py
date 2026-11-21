"""Security tests: CSRF tokens, safe redirects after sign-in, and NoSQL injection.
Run from the repository root with: pytest"""

import re

import mongomock
import pytest

import app as app_module
from accounts import MongoAccounts
from inventory import Inventory, StockError
from mongo_inventory import MongoInventory


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app_module, "inventory", Inventory.from_file())
    with app_module.app.test_client() as client:
        yield client


@pytest.fixture
def csrf_on(monkeypatch):
    monkeypatch.setitem(app_module.app.config, "CSRF_CHECK", True)


def token_from(page):
    return re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()


# ---------- CSRF ----------

def test_form_without_token_is_refused(client, csrf_on):
    response = client.post("/signup", data={"name": "Ann", "email": "ann-csrf@example.com", "password": "ann-pass-123"})
    assert response.status_code == 400
    assert b"This form has expired" in response.data


def test_form_with_wrong_token_is_refused(client, csrf_on):
    client.get("/signup")
    response = client.post("/signup", data={"name": "Ann", "email": "ann-csrf2@example.com",
                                            "password": "ann-pass-123", "csrf_token": "wrong"})
    assert response.status_code == 400


def test_form_with_token_works_end_to_end(client, csrf_on):
    token = token_from(client.get("/signup").data)
    response = client.post("/signup", data={"name": "Ann", "email": "ann-csrf3@example.com",
                                            "password": "ann-pass-123", "csrf_token": token})
    assert response.status_code == 302
    token = token_from(client.get("/shop").data)  # a new token after sign-in
    response = client.post("/shop/reserve", data={"sku": "EL-1001", "quantity": 1, "csrf_token": token})
    assert response.headers["Location"].endswith("/reservations")


def test_every_form_carries_a_token(client):
    client.post("/owner/login", data={"email": "owner@stockwise.test", "password": "owner-pass-123"})
    for page in ("/owner", "/owner/shelf-scan"):
        html = client.get(page).data
        assert html.count(b'method="post"') == html.count(b'name="csrf_token"')


def test_json_api_needs_json(client, csrf_on):
    response = client.post("/api/reservations", data={"sku": "EL-1001"})
    assert response.status_code == 415


# ---------- Redirects after sign-in ----------

@pytest.mark.parametrize("target", ["https://evil.example.com/", "//evil.example.com", "/\\evil.example.com", "javascript:alert(1)"])
def test_sign_in_never_redirects_to_another_site(client, target):
    client.post("/signup", data={"name": "Cy", "email": f"cy-{abs(hash(target))}@example.com", "password": "cy-pass-123"})
    client.post("/logout")
    response = client.post("/login", data={"email": f"cy-{abs(hash(target))}@example.com",
                                           "password": "cy-pass-123", "next": target})
    assert response.headers["Location"] == "/shop"


# ---------- NoSQL injection ----------

def test_api_refuses_query_objects(client):
    client.post("/signup", data={"name": "Di", "email": "di@example.com", "password": "di-pass-123"})
    for bad in ({"sku": {"$ne": None}}, {"sku": "EL-1001", "quantity": {"$gt": 0}}, ["EL-1001"], {"sku": "EL-1001", "quantity": True}):
        assert client.post("/api/reservations", json=bad).status_code == 400
    assert app_module.inventory.reservations() == []


def test_database_layer_refuses_query_objects():
    inventory = MongoInventory(mongomock.MongoClient()["stockwise"]["products"])
    inventory.seed_if_empty()
    with pytest.raises(StockError):
        inventory.reserve({"$ne": None}, 1, "x@example.com", "X")
    with pytest.raises(StockError):
        inventory.record_sale({"$gt": ""}, 1)
    accounts = MongoAccounts(mongomock.MongoClient()["stockwise"]["users"])
    accounts.ensure_owner("owner@example.com", "owner-secret-123")
    assert accounts.authenticate({"$ne": None}, {"$ne": None}) is None


def test_owner_api_rejects_unknown_status(client):
    client.post("/owner/login", data={"email": "owner@stockwise.test", "password": "owner-pass-123"})
    assert client.get("/api/owner/reservations?status=$where").status_code == 400
