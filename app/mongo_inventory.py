"""Inventory stored in MongoDB (Azure Cosmos DB for MongoDB).

It has the same methods as the in-memory Inventory in inventory.py, so the
web pages do not change. app.py uses this class when the MONGODB_URI setting
exists (on Azure), and the in-memory class otherwise (on a laptop).
"""

import json
import logging

from pymongo import ReturnDocument
from pymongo.errors import BulkWriteError, DuplicateKeyError, PyMongoError

from inventory import (DATA_FILE, RESERVED, STATUS_LABELS, Inventory,
                       StockError, check_can_pay, check_new_status, check_sku, new_reservation,
                       now_iso, reservation_view)


log = logging.getLogger("stockwise.inventory")


class MongoInventory:
    status = staticmethod(Inventory.status)
    _check_quantity = staticmethod(Inventory._check_quantity)
    _check_reserve_quantity = classmethod(Inventory._check_reserve_quantity.__func__)
    _check_count = staticmethod(Inventory._check_count)

    def __init__(self, collection):
        self.products = collection

    @classmethod
    def connect(cls, uri, database="stockwise", seed_file=DATA_FILE):
        from pymongo import MongoClient  # imported here so laptops without MongoDB still work
        client = MongoClient(uri, serverSelectionTimeoutMS=10000)
        inventory = cls(client[database]["products"])
        inventory.seed_if_empty(seed_file)
        inventory.ensure_indexes()
        return inventory

    def ensure_indexes(self):
        """Indexes that make reservation lookups fast. Safe to run every start."""
        for field in ("reservations.id", "reservations.customer_email"):
            try:
                self.products.create_index(field)
            except PyMongoError as error:
                # The app still works without them, just a little slower.
                log.info("Index on %s not created: %s", field, type(error).__name__)

    def seed_if_empty(self, seed_file=DATA_FILE):
        """Load the sample products the first time the database is used."""
        if self.products.count_documents({}, limit=1):
            return
        try:
            # One document per product. Cosmos DB only allows a unique index on an
            # empty collection, so it is created here, before the first insert.
            self.products.create_index("sku", unique=True)
        except PyMongoError as error:
            # Index already exists, or the service refused it; the app still works.
            log.info("SKU index not created: %s", type(error).__name__)
        with open(seed_file, encoding="utf-8") as f:
            products = json.load(f)
        try:
            self.products.insert_many(products, ordered=False)
        except BulkWriteError:
            # Another app instance seeded at the same moment; the unique sku index keeps one copy.
            log.info("Sample products were already being loaded by another instance.")

    @staticmethod
    def _clean(doc):
        if doc is not None:
            doc.pop("_id", None)
        return doc

    def all(self):
        return [self._clean(d) for d in self.products.find({}).sort("name", 1)]

    def get(self, sku):
        product = self._clean(self.products.find_one({"sku": check_sku(sku)}))
        if product is None:
            raise StockError(f"Unknown product: {sku}")
        return product

    def search(self, text):
        text = (text or "").strip().lower()
        items = self.all()
        if not text:
            return items
        return [p for p in items if text in p["name"].lower() or text in p["category"].lower()]

    def low_stock(self):
        items = [p for p in self.all() if self.status(p) != "in"]
        return sorted(items, key=lambda p: p["stock"])

    def public_view(self, product):
        return {
            "sku": product["sku"],
            "name": product["name"],
            "category": product["category"],
            "price": product["price"],
            "stock": product["stock"],
            "status": STATUS_LABELS[self.status(product)],
        }

    def record_sale(self, sku, quantity):
        """One atomic update: it only succeeds if enough stock is left,
        so two sales of the last item can never both succeed."""
        sku = check_sku(sku)
        quantity = self._check_quantity(quantity)
        updated = self.products.find_one_and_update(
            {"sku": sku, "stock": {"$gte": quantity}},
            {"$inc": {"stock": -quantity}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            product = self.get(sku)  # raises StockError if the product does not exist
            raise StockError(
                f"Only {product['stock']} of {product['name']} left; cannot sell {quantity}."
            )
        return self._clean(updated)

    def restock(self, sku, quantity):
        sku = check_sku(sku)
        quantity = self._check_quantity(quantity)
        updated = self.products.find_one_and_update(
            {"sku": sku},
            {"$inc": {"stock": quantity}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise StockError(f"Unknown product: {sku}")
        return self._clean(updated)

    def set_stock(self, sku, count):
        sku = check_sku(sku)
        count = self._check_count(count)
        updated = self.products.find_one_and_update(
            {"sku": sku}, {"$set": {"stock": count}}, return_document=ReturnDocument.AFTER)
        if updated is None:
            raise StockError(f"Unknown product: {sku}")
        return self._clean(updated)

    def add_product(self, product):
        doc = dict(product)  # insert_one adds _id to the dict it is given
        sku = check_sku(doc.get("sku"))
        if self.products.find_one({"sku": sku}, {"_id": 1}):
            raise StockError(f"A product with SKU {sku} already exists.")
        try:
            self.products.insert_one(doc)
        except DuplicateKeyError as error:
            raise StockError(f"A product with SKU {sku} already exists.") from error
        return self._clean(doc)

    # ---------- Reservations ----------
    # Each reservation is stored in its product document, so one atomic update
    # both takes the units out of stock and saves the reservation.

    def reserve(self, sku, quantity, customer_email, customer_name):
        sku = check_sku(sku)
        quantity = self._check_reserve_quantity(quantity)
        reservation = new_reservation(quantity, customer_email, customer_name)
        updated = self.products.find_one_and_update(
            {"sku": sku, "stock": {"$gte": quantity}},
            {"$inc": {"stock": -quantity}, "$push": {"reservations": reservation}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            product = self.get(sku)  # raises StockError if the product does not exist
            raise StockError(
                f"Only {product['stock']} of {product['name']} left; cannot reserve {quantity}."
            )
        product = self._clean(updated)
        return product, reservation_view(product, reservation)

    def reservations(self, customer_email=None, status=None):
        query = {"reservations.customer_email": customer_email} if customer_email else {"reservations": {"$exists": True, "$ne": []}}
        views = []
        for doc in self.products.find(query, {"_id": 0}):
            for r in doc.get("reservations", []):
                if (customer_email is None or r["customer_email"] == customer_email) and \
                        (status is None or r["status"] == status):
                    views.append(reservation_view(doc, r))
        return sorted(views, key=lambda v: v["created_at"], reverse=True)

    def _find(self, reservation_id):
        """(product, reservation) for an ID, or (None, None)."""
        if not isinstance(reservation_id, str):
            return None, None
        doc = self.products.find_one({"reservations.id": reservation_id}, {"_id": 0})
        reservation = next((r for r in (doc or {}).get("reservations", []) if r["id"] == reservation_id), None)
        return doc, reservation

    def reservation(self, reservation_id, customer_email=None):
        doc, reservation = self._find(reservation_id)
        if reservation is None or (customer_email is not None and reservation["customer_email"] != customer_email):
            raise StockError("Reservation not found.")
        return reservation_view(doc, reservation)

    def mark_deposit_paid(self, reservation_id, customer_email, payment_id, amount_cents):
        doc, reservation = self._find(reservation_id)
        if reservation is None:
            raise StockError("Reservation not found.")
        check_can_pay(reservation, customer_email)
        # One atomic update, only while the reservation is waiting and unpaid.
        updated = self.products.find_one_and_update(
            {"sku": doc["sku"], "reservations": {"$elemMatch": {
                "id": reservation_id, "status": RESERVED, "deposit_paid": {"$ne": True}}}},
            {"$set": {"reservations.$.deposit_paid": True,
                      "reservations.$.deposit_cents": int(amount_cents),
                      "reservations.$.payment_id": str(payment_id),
                      "reservations.$.updated_at": now_iso()}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise StockError("This reservation was just changed. Please refresh the page.")
        product = self._clean(updated)
        return reservation_view(product, next(r for r in product["reservations"] if r["id"] == reservation_id))

    def set_reservation_status(self, reservation_id, new_status, customer_email=None):
        if not isinstance(reservation_id, str):
            raise StockError("Reservation not found.")
        doc = self.products.find_one({"reservations.id": reservation_id}, {"_id": 0})
        reservation = next((r for r in (doc or {}).get("reservations", []) if r["id"] == reservation_id), None)
        if reservation is None:
            raise StockError("Reservation not found.")
        give_back = check_new_status(reservation, new_status, customer_email)
        update = {"$set": {"reservations.$.status": new_status, "reservations.$.updated_at": now_iso()}}
        if give_back:
            update["$inc"] = {"stock": give_back}
        # Only succeeds if the reservation is still "reserved", so a reservation
        # can never be cancelled twice (which would add the units back twice).
        updated = self.products.find_one_and_update(
            {"sku": doc["sku"], "reservations": {"$elemMatch": {"id": reservation_id, "status": RESERVED}}},
            update,
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise StockError("This reservation was just changed. Please refresh the page.")
        product = self._clean(updated)
        changed = next(r for r in product["reservations"] if r["id"] == reservation_id)
        return product, reservation_view(product, changed)
