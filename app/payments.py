"""Online deposit for reservations, with Stripe in TEST MODE only.

How it works:
  1. A customer reserves an item. The app asks Stripe for a Checkout page for
     the deposit (20% of the reservation, at least $1.00) and sends the
     customer there.
  2. The customer pays on Stripe's own page with a test card
     (4242 4242 4242 4242). Card details never reach our app or database.
  3. Stripe sends the customer back to us. The app asks Stripe directly
     whether that Checkout page was paid, for this reservation and amount,
     and only then marks the deposit as paid.
  4. If a paid reservation is cancelled, the app refunds the deposit.
  The rest of the price is paid in the store at pickup.

The key comes from the STRIPE_SECRET_KEY setting (Key Vault on Azure). Only
test keys (sk_test_... or rk_test_...) are accepted, so real money can never
move. Without a key, online payment is off and customers pay at pickup.
"""

import logging
import os
from decimal import ROUND_HALF_UP, Decimal

log = logging.getLogger("stockwise.payments")

CURRENCY = "cad"
DEPOSIT_RATE = Decimal("0.20")   # 20% of the reservation
MINIMUM_DEPOSIT_CENTS = 100      # $1.00 (Stripe's minimum for CAD is $0.50)
TEST_KEY_PREFIXES = ("sk_test_", "rk_test_")
TEST_CARD = "4242 4242 4242 4242"


class PaymentError(Exception):
    """Stripe could not create, confirm or refund a payment."""


def deposit_cents(price, quantity):
    """Deposit in cents: 20% of price x quantity, rounded, at least $1.00."""
    total = Decimal(str(price)) * int(quantity) * 100
    return max(MINIMUM_DEPOSIT_CENTS, int((total * DEPOSIT_RATE).to_integral_value(ROUND_HALF_UP)))


def is_test_key(key):
    return isinstance(key, str) and key.startswith(TEST_KEY_PREFIXES)


class StripePayments:
    """Talks to Stripe. Tests replace it with a fake that has the same methods."""

    def __init__(self, secret_key):
        if not is_test_key(secret_key):
            raise ValueError("Only Stripe test keys (sk_test_...) are allowed.")
        import stripe  # imported here so the app runs without it when payment is off
        self._stripe = stripe
        self._key = secret_key

    def create_checkout(self, reservation, success_url, cancel_url):
        """Create a Stripe Checkout page for the deposit. Returns its web address."""
        amount = deposit_cents(reservation["price"], reservation["quantity"])
        try:
            checkout = self._stripe.checkout.Session.create(
                api_key=self._key,
                mode="payment",
                line_items=[{
                    "quantity": 1,
                    "price_data": {
                        "currency": CURRENCY,
                        "unit_amount": amount,
                        "product_data": {
                            "name": f"Deposit: {reservation['quantity']} x {reservation['product_name']}",
                            "description": "20% deposit. Pay the rest when you pick it up at the store.",
                        },
                    },
                }],
                client_reference_id=reservation["id"],
                customer_email=reservation["customer_email"],
                metadata={"reservation_id": reservation["id"], "sku": reservation["sku"]},
                success_url=success_url,
                cancel_url=cancel_url,
            )
        except self._stripe.StripeError as error:
            log.warning("Stripe checkout not created: %s", type(error).__name__)
            raise PaymentError("Online payment is not available right now.") from error
        return checkout.url

    def confirm(self, session_id, reservation):
        """Ask Stripe whether this Checkout page was paid for this reservation.
        Returns the payment ID if it was, or None."""
        if not isinstance(session_id, str) or not session_id.startswith("cs_"):
            return None
        try:
            checkout = self._stripe.checkout.Session.retrieve(session_id, api_key=self._key)
        except self._stripe.StripeError as error:
            log.warning("Stripe checkout not found: %s", type(error).__name__)
            return None
        expected = deposit_cents(reservation["price"], reservation["quantity"])
        if (checkout.payment_status == "paid"
                and checkout.client_reference_id == reservation["id"]
                and checkout.amount_total == expected
                and checkout.currency == CURRENCY):
            return checkout.payment_intent
        return None

    def refund(self, payment_id):
        """Refund a paid deposit in full."""
        try:
            self._stripe.Refund.create(api_key=self._key, payment_intent=payment_id)
        except self._stripe.StripeError as error:
            log.warning("Stripe refund failed: %s", type(error).__name__)
            raise PaymentError("The deposit could not be refunded automatically.") from error


def payments_from_env():
    """StripePayments when a Stripe TEST key is set, otherwise None (payment off)."""
    key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    if not key:
        return None
    if not is_test_key(key):
        log.error("STRIPE_SECRET_KEY is not a test key. Online payment is off; only test mode is allowed.")
        return None
    return StripePayments(key)
