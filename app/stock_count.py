"""Update the inventory from a shelf scan (owner only).

After a YOLO shelf scan, the owner ticks the rows to apply and can correct the
counts. For each ticked row:
  - the product exists  -> its stock is set to the counted number;
  - it does not exist   -> a new product is created with that stock, in the
                           "Scanned items" category, with the price the owner
                           typed (a new product needs a price).
A product "exists" if our label list maps it to a SKU, if an earlier scan
created it, or if a product has the same name (see shelf_scan.find_product).
"""

from decimal import Decimal, InvalidOperation

from inventory import StockError
from shelf_scan import LABELS, find_product, scanned_sku

MAX_COUNT = 10_000
MAX_PRICE = Decimal("100000")
NEW_CATEGORY = "Scanned items"
NEW_REORDER_LEVEL = 2
NEW_SUPPLIER = "To be confirmed"
MAX_ROWS = 100
NICE_NAMES = {"tv": "TV", "cell phone": "Cell phone"}


def read_count(value):
    try:
        count = int(str(value).strip())
    except (TypeError, ValueError) as error:
        raise StockError("Counts must be whole numbers.") from error
    if not 0 <= count <= MAX_COUNT:
        raise StockError(f"Counts must be between 0 and {MAX_COUNT}.")
    return count


def read_price(value):
    """Price in dollars (2 decimals), or None if the owner left it empty."""
    text = str(value or "").strip().lstrip("$")
    if not text:
        return None
    try:
        price = Decimal(text).quantize(Decimal("0.01"))
    except InvalidOperation as error:
        raise StockError("Prices must be numbers, e.g. 12.99.") from error
    if not Decimal("0.01") <= price <= MAX_PRICE:
        raise StockError("Prices must be between $0.01 and $100,000.")
    return price


def new_product(label, count, price):
    return {
        "sku": scanned_sku(label),
        "name": NICE_NAMES.get(label, label[:1].upper() + label[1:]),
        "category": NEW_CATEGORY,
        "price": float(price),
        "stock": count,
        "reorder_level": NEW_REORDER_LEVEL,
        "supplier": NEW_SUPPLIER,
    }


def rows_from_form(form):
    """The ticked rows of the scan form: [{"label", "count", "price"}]."""
    try:
        total = min(int(form.get("items", 0)), MAX_ROWS)
    except (TypeError, ValueError):
        total = 0
    rows = []
    for i in range(total):
        if form.get(f"item-{i}-apply") != "on":
            continue
        rows.append({"label": form.get(f"item-{i}-label", ""),
                     "count": form.get(f"item-{i}-count", ""),
                     "price": form.get(f"item-{i}-price", "")})
    return rows


def apply_scan(inventory, rows, on_stock_change=None):
    """Apply the ticked rows. Returns {"updated", "created", "skipped"}: lists of messages.
    on_stock_change(product, stock_before) is called after each stock update."""
    result = {"updated": [], "created": [], "skipped": []}
    for row in rows:
        label = row.get("label")
        if label not in LABELS:  # only names the model really knows
            result["skipped"].append(f"{label!r}: not a scanned object")
            continue
        try:
            count = read_count(row.get("count"))
            product = find_product(label, inventory.all())
            if product is not None:
                before = product["stock"]
                updated = inventory.set_stock(product["sku"], count)
                if on_stock_change:
                    on_stock_change(updated, before)
                result["updated"].append(f"{updated['name']}: {before} → {count}")
                continue
            price = read_price(row.get("price"))
            if price is None:
                result["skipped"].append(f"{label}: add a price to create it")
                continue
            created = inventory.add_product(new_product(label, count, price))
            result["created"].append(f"{created['name']} ({count} in stock, ${created['price']:.2f})")
        except StockError as error:
            result["skipped"].append(f"{label}: {error}")
    return result
