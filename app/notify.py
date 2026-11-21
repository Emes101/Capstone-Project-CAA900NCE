"""Low-stock alert for the owner.

When a sale or a reservation brings a product down to its reorder level (or to
zero), the app writes one "LOW_STOCK" warning to its log. On Azure, the log goes
to Application Insights, and an Azure Monitor alert rule (in infra/main.bicep)
emails the owner within about 10 minutes, through the same action group as our
server-error alert. No extra email service or password is needed.
"""

import logging

log = logging.getLogger("stockwise.lowstock")

# The alert rule in infra/main.bicep searches the log for this exact text.
LOG_MARKER = "LOW_STOCK"


def crossed_low_stock(product, stock_before):
    """True when this change took the product to its reorder level or to zero."""
    level, after = product["reorder_level"], product["stock"]
    reached_level = stock_before > level >= after
    ran_out = stock_before > 0 and after <= 0
    return reached_level or ran_out


def message_for(product):
    if product["stock"] <= 0:
        return f"Out of stock: {product['name']}"
    return f"Low stock: {product['name']} ({product['stock']} left)"


class LowStockNotifier:
    def __init__(self, emit=None):
        # emit(product, text) is replaced in tests; by default it writes to the log.
        self._emit = emit or self._log

    @staticmethod
    def _log(product, text):
        log.warning(
            LOG_MARKER + " " + text,  # the alert rule searches for this text
            extra={
                "low_stock_product": product["name"],
                "low_stock_sku": product["sku"],
                "stock_left": product["stock"],
                "reorder_level": product["reorder_level"],
            },
        )

    def stock_changed(self, product, stock_before):
        """Call after any change that lowers stock. Returns True if an alert was raised."""
        if not crossed_low_stock(product, stock_before):
            return False
        self._emit(product, message_for(product))
        return True
