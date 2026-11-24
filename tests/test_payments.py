"""Tests for the online deposit (Stripe test mode).
No test talks to Stripe: a fake with the same methods stands in for it."""

import sys
from pathlib import Path
from types import SimpleNamespace

import mongomock
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import app as app_module  # noqa: E402
import payments  # noqa: E402
from inventory import CANCELLED, Inventory, StockError  # noqa: E402
from mongo_inventory import MongoInventory  # noqa: E402
from payments import PaymentError, StripePayments, deposit_cents  # noqa: E402

ANA = "ana@example.com"


class FakePayments:
    """Behaves like StripePayments without calling Stripe."""

    def __init__(self, paid=True, fail_checkout=False, fail_refund=False):
        self.paid, self.fail_checkout, self.fail_refund = paid, fail_checkout, fail_refund
        self.checkouts, self.refunds = [], []

    def create_checkout(self, reservation, success_url, cancel_url):
        if self.fail_checkout:
            raise PaymentError("Online payment is not available right now.")
        self.checkouts.append((reservation, success_url, cancel_url))
        return "https://checkout.stripe.com/c/pay/cs_test_fake"

    def confirm(self, session_id, reservation):
        return "pi_test_123" if self.paid and session_id == "cs_test_ok" else None

    def refund(self, payment_id):
        if self.fail_refund:
            raise PaymentError("The deposit could not be refunded automatically.")
        self.refunds.append(payment_id)


@pytest.fixture
def shop(monkeypatch):
    """A fresh in-memory store, payment on (fake Stripe), and a signed-in customer."""
    monkeypatch.setattr(app_module, "inventory", Inventory.from_file())
    fake = FakePayments()
    monkeypatch.setattr(app_module, "payments", fake)
    client = app_module.app.test_client()
    with client.session_transaction() as s:
        s["user"] = {"email": ANA, "name": "Ana", "role": "customer"}
    return client, fake


def reserve(client, sku="EL-1001", quantity=2):
    return client.post("/shop/reserve", data={"sku": sku, "quantity": quantity})


def only_reservation():
    return app_module.inventory.reservations(customer_email=ANA)[0]


# ---------- Deposit amount ----------

@pytest.mark.parametrize("price, quantity, cents", [
    (34.99, 2, 1400),   # 20% of $69.98 = $14.00 (rounded)
    (24.99, 1, 500),    # 20% of $24.99 = $5.00
    (6.99, 1, 140),     # $1.40
    (2.00, 1, 100),     # 20% would be $0.40, so the $1.00 minimum applies
])
def test_deposit_is_twenty_percent_with_a_minimum(price, quantity, cents):
    assert deposit_cents(price, quantity) == cents


# ---------- Only test keys ----------

def test_payment_is_off_without_a_key(monkeypatch):
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    assert payments.payments_from_env() is None


def test_live_keys_are_refused(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_123")
    assert payments.payments_from_env() is None
    with pytest.raises(ValueError):
        StripePayments("sk_live_123")


def test_test_key_turns_payment_on(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    assert isinstance(payments.payments_from_env(), StripePayments)


# ---------- What we send to Stripe and check from Stripe ----------

class FakeStripeModule:
    """Stands in for the stripe library inside StripePayments."""
    StripeError = type("StripeError", (Exception,), {})

    def __init__(self, session):
        self.created, self.refunded = {}, {}
        outer = self

        class Session:
            @staticmethod
            def create(**params):
                outer.created = params
                return SimpleNamespace(url="https://checkout.stripe.com/c/pay/cs_test_1")

            @staticmethod
            def retrieve(session_id, api_key):
                return session

        class Refund:
            @staticmethod
            def create(**params):
                outer.refunded = params

        self.checkout = SimpleNamespace(Session=Session)
        self.Refund = Refund


RESERVATION = {"id": "abc123", "sku": "EL-1001", "product_name": "USB-C charger, 30 W",
               "price": 34.99, "quantity": 2, "customer_email": ANA}


def stripe_with(session):
    gateway = StripePayments("sk_test_123")
    gateway._stripe = FakeStripeModule(session)
    return gateway


def test_checkout_asks_for_the_deposit_in_cad():
    gateway = stripe_with(None)
    url = gateway.create_checkout(RESERVATION, "https://site/ok?session_id={CHECKOUT_SESSION_ID}", "https://site/back")
    sent = gateway._stripe.created
    assert url.startswith("https://checkout.stripe.com/")
    assert sent["api_key"] == "sk_test_123" and sent["mode"] == "payment"
    assert sent["line_items"][0]["price_data"]["unit_amount"] == 1400
    assert sent["line_items"][0]["price_data"]["currency"] == "cad"
    assert sent["client_reference_id"] == "abc123"


def paid_session(**changes):
    values = {"payment_status": "paid", "client_reference_id": "abc123", "amount_total": 1400,
              "currency": "cad", "payment_intent": "pi_test_9"}
    values.update(changes)
    return SimpleNamespace(**values)


def test_confirm_accepts_a_paid_session_for_this_reservation():
    assert stripe_with(paid_session()).confirm("cs_test_1", RESERVATION) == "pi_test_9"


@pytest.mark.parametrize("changes", [
    {"payment_status": "unpaid"},
    {"client_reference_id": "another-reservation"},
    {"amount_total": 100},
    {"currency": "usd"},
])
def test_confirm_rejects_anything_else(changes):
    assert stripe_with(paid_session(**changes)).confirm("cs_test_1", RESERVATION) is None


def test_confirm_rejects_a_made_up_session_id():
    assert stripe_with(paid_session()).confirm("not-a-session", RESERVATION) is None


def test_refund_is_for_the_payment():
    gateway = stripe_with(None)
    gateway.refund("pi_test_9")
    assert gateway._stripe.refunded == {"api_key": "sk_test_123", "payment_intent": "pi_test_9"}


# ---------- Pages ----------

def test_reserving_sends_the_customer_to_stripe(shop):
    client, fake = shop
    response = reserve(client)
    assert response.status_code == 303
    assert response.headers["Location"].startswith("https://checkout.stripe.com/")
    reservation, success_url, _ = fake.checkouts[0]
    assert reservation["quantity"] == 2
    assert success_url.endswith(f"/reservations/{reservation['id']}/paid?session_id={{CHECKOUT_SESSION_ID}}")
    assert only_reservation()["deposit_paid"] is False  # not paid until Stripe confirms


def test_returning_from_stripe_marks_the_deposit_paid(shop):
    client, _ = shop
    reserve(client)
    rid = only_reservation()["id"]
    response = client.get(f"/reservations/{rid}/paid?session_id=cs_test_ok", follow_redirects=True)
    assert b"Deposit of $14.00 paid" in response.data
    r = only_reservation()
    assert r["deposit_paid"] is True and r["deposit_cents"] == 1400 and r["payment_id"] == "pi_test_123"


def test_a_fake_return_does_not_mark_it_paid(shop):
    client, _ = shop
    reserve(client)
    rid = only_reservation()["id"]
    response = client.get(f"/reservations/{rid}/paid?session_id=cs_test_forged", follow_redirects=True)
    assert b"could not confirm the payment" in response.data
    assert only_reservation()["deposit_paid"] is False


def test_customer_cannot_pay_for_someone_else(shop):
    client, _ = shop
    _, other = app_module.inventory.reserve("EL-1001", 1, "ben@example.com", "Ben")
    client.get(f"/reservations/{other['id']}/paid?session_id=cs_test_ok")
    assert app_module.inventory.reservation(other["id"])["deposit_paid"] is False
    response = client.post(f"/reservations/{other['id']}/pay")
    assert response.headers["Location"].endswith("/reservations")


def test_pay_later_button_opens_stripe(shop):
    client, fake = shop
    fake.fail_checkout = True
    reserve(client)  # Stripe is down: the reservation is still saved
    assert only_reservation()["status"] == "reserved"
    fake.fail_checkout = False
    response = client.post(f"/reservations/{only_reservation()['id']}/pay")
    assert response.status_code == 303 and "checkout.stripe.com" in response.headers["Location"]


def test_cancelling_a_paid_reservation_refunds_the_deposit(shop):
    client, fake = shop
    reserve(client)
    rid = only_reservation()["id"]
    client.get(f"/reservations/{rid}/paid?session_id=cs_test_ok")
    response = client.post(f"/reservations/{rid}/cancel", follow_redirects=True)
    assert fake.refunds == ["pi_test_123"]
    assert b"deposit was refunded" in response.data


def test_cancelling_an_unpaid_reservation_refunds_nothing(shop):
    client, fake = shop
    reserve(client)
    client.post(f"/reservations/{only_reservation()['id']}/cancel")
    assert fake.refunds == []


def test_owner_cancel_refunds_and_dashboard_shows_deposit(shop):
    client, fake = shop
    reserve(client)
    rid = only_reservation()["id"]
    client.get(f"/reservations/{rid}/paid?session_id=cs_test_ok")
    with client.session_transaction() as s:
        s["user"] = {"email": "owner@stockwise.test", "name": "Michael", "role": "owner"}
    page = client.get("/owner").data
    assert b"Paid $14.00" in page and b"Online deposits: <b>on" in page
    response = client.post(f"/owner/reservations/{rid}/cancel", follow_redirects=True)
    assert fake.refunds == ["pi_test_123"] and b"deposit was refunded" in response.data


def test_failed_refund_tells_the_owner(shop):
    client, fake = shop
    reserve(client)
    rid = only_reservation()["id"]
    client.get(f"/reservations/{rid}/paid?session_id=cs_test_ok")
    fake.fail_refund = True
    response = client.post(f"/reservations/{rid}/cancel", follow_redirects=True)
    assert b"refund it in the Stripe dashboard" in response.data
    assert only_reservation()["status"] == CANCELLED


def test_without_stripe_reserving_works_as_before(shop, monkeypatch):
    client, _ = shop
    monkeypatch.setattr(app_module, "payments", None)
    response = reserve(client)
    assert response.headers["Location"].endswith("/reservations")
    page = client.get("/reservations").data
    assert b"Pay when you pick them up" in page and b"Pay deposit" not in page


def test_health_shows_payment_mode(shop):
    client, _ = shop
    assert client.get("/api/health").get_json()["payments"] == "stripe-test"


# ---------- Storage rules (memory and MongoDB) ----------

@pytest.fixture(params=["memory", "mongo"])
def inv(request):
    if request.param == "memory":
        return Inventory.from_file()
    inventory = MongoInventory(mongomock.MongoClient()["stockwise"]["products"])
    inventory.seed_if_empty()
    return inventory


def test_deposit_is_saved_once(inv):
    _, r = inv.reserve("EL-1001", 1, ANA, "Ana")
    paid = inv.mark_deposit_paid(r["id"], ANA, "pi_1", 700)
    assert paid["deposit_paid"] and inv.reservation(r["id"], ANA)["deposit_cents"] == 700
    with pytest.raises(StockError):
        inv.mark_deposit_paid(r["id"], ANA, "pi_2", 700)


def test_only_the_owner_of_the_reservation_can_pay(inv):
    _, r = inv.reserve("EL-1001", 1, ANA, "Ana")
    with pytest.raises(StockError):
        inv.mark_deposit_paid(r["id"], "ben@example.com", "pi_1", 700)
    with pytest.raises(StockError):
        inv.reservation(r["id"], "ben@example.com")


def test_cancelled_reservation_cannot_be_paid(inv):
    _, r = inv.reserve("EL-1001", 1, ANA, "Ana")
    inv.set_reservation_status(r["id"], CANCELLED, customer_email=ANA)
    with pytest.raises(StockError):
        inv.mark_deposit_paid(r["id"], ANA, "pi_1", 700)


def test_cancel_returns_the_payment_details_for_the_refund(inv):
    _, r = inv.reserve("EL-1001", 1, ANA, "Ana")
    inv.mark_deposit_paid(r["id"], ANA, "pi_1", 700)
    _, cancelled = inv.set_reservation_status(r["id"], CANCELLED)
    assert cancelled["deposit_paid"] and cancelled["payment_id"] == "pi_1"
