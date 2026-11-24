"""StockWise Solutions web app (Flask).

One app serves both views and a small API:
  /                public landing page: what the store offers; sign up or sign in
  /signup          customers create an account (always a customer account)
  /login           customer sign-in
  /shop            signed-in customers search products, see units in stock and reserve
  /reservations    a customer's reservations (pay the deposit, or cancel while waiting for pickup)
  /owner/login     owner sign-in (not linked from the public pages)
  /owner           owner dashboard: stock, low-stock list, reservations, sales, restocks
  /owner/shelf-scan  owner uploads a shelf photo; YOLO counts the products in it,
                     and one button updates (or creates) those products' stock
  /logout          sign out
  /api/...         JSON endpoints

Sign-in: accounts are stored in the database with a salted password hash. After
sign-in, Flask gives the browser a signed session cookie (the token). Every owner
page and owner API checks that token for the "owner" role.

Stock, reservations and accounts are saved in Azure Cosmos DB for MongoDB when
MONGODB_URI is set (on Azure), and kept in memory otherwise (on a laptop).
Online deposit: with a Stripe TEST key, a reservation sends the customer to
Stripe's own payment page for a 20% deposit (payments.py). Without a key,
customers pay at pickup.

When a sale or reservation makes an item low, the app logs a LOW_STOCK alert and
Azure Monitor emails the owner (notify.py and infra/main.bicep).

Security: every form carries a CSRF token; redirects after sign-in only go to a
fixed list of our own pages; API input is type-checked before it reaches the
database; no password is written in the code.
"""

import hmac
import logging
import os
import secrets
from datetime import timedelta
from functools import wraps
from urllib.parse import urlsplit

# Application Insights: on Azure the connection string is an app setting, so
# requests, errors and logs are sent to Azure Monitor. On a laptop it is not set.
if os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING"):
    from azure.monitor.opentelemetry import configure_azure_monitor
    configure_azure_monitor(enable_live_metrics=True)

from flask import (Flask, abort, flash, jsonify, redirect, render_template,  # noqa: E402
                   request, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix  # noqa: E402

from accounts import OWNER, AccountError, MemoryAccounts, MongoAccounts  # noqa: E402
from inventory import (CANCELLED, MAX_RESERVE_QUANTITY, PICKED_UP,  # noqa: E402
                       RESERVED, STATUS_LABELS, Inventory, StockError)
from notify import LowStockNotifier  # noqa: E402
from payments import TEST_CARD, PaymentError, deposit_cents, payments_from_env  # noqa: E402

import shelf_scan  # noqa: E402
import stock_count  # noqa: E402

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("stockwise")

ON_AZURE = bool(os.environ.get("WEBSITE_SITE_NAME"))  # set by App Service

# The pipeline writes the commit ID into version.txt before deploying.
_VERSION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "version.txt")
APP_VERSION = open(_VERSION_FILE, encoding="utf-8").read().strip() if os.path.exists(_VERSION_FILE) else "dev"

app = Flask(__name__)

# The secret key signs the session cookie, so nobody can change it (for example,
# to give themselves the owner role). On Azure it comes from Key Vault.
app.secret_key = os.environ.get("FLASK_SECRET_KEY") or os.urandom(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,     # page scripts cannot read the cookie
    SESSION_COOKIE_SAMESITE="Lax",    # other sites cannot send forms with it
    SESSION_COOKIE_SECURE=ON_AZURE,   # HTTPS only on Azure
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    MAX_CONTENT_LENGTH=10 * 1024 * 1024,  # uploads (shelf photos) up to 10 MB
    CSRF_CHECK=True,                      # tests may switch this off
)
if ON_AZURE:
    # Azure's front end handles HTTPS and forwards the request to us. This lets
    # the app build correct https:// addresses (for the Stripe return pages).
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

# ---------- Storage ----------

MONGODB_URI = os.environ.get("MONGODB_URI")
if MONGODB_URI:
    from pymongo import MongoClient

    from mongo_inventory import MongoInventory
    _db = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=10000)[os.environ.get("MONGODB_DB", "stockwise")]
    inventory = MongoInventory(_db["products"])
    inventory.seed_if_empty()
    inventory.ensure_indexes()
    accounts = MongoAccounts(_db["users"])
else:
    inventory = Inventory.from_file()
    accounts = MemoryAccounts()

# The owner account comes from the OWNER_EMAIL and OWNER_PASSWORD settings. On
# Azure they come from Key Vault. On a laptop, set them before starting the app.
if not accounts.ensure_owner(os.environ.get("OWNER_EMAIL"), os.environ.get("OWNER_PASSWORD")):
    log.warning("No owner account: set OWNER_EMAIL and OWNER_PASSWORD to create it.")

# Low-stock alerts: logged here, emailed by Azure Monitor (see notify.py).
notifier = LowStockNotifier()
LOW_STOCK_EMAILS_ON = os.environ.get("LOW_STOCK_ALERTS") == "on"  # set by infra/main.bicep


# Online deposit with Stripe (test mode). None = off, customers pay at pickup.
payments = payments_from_env()


def stock_went_down(product, quantity):
    """Tell the notifier about a sale or reservation that lowered the stock."""
    notifier.stock_changed(product, product["stock"] + int(quantity))


_PRODUCT_IMAGES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "img", "products")


def product_img(sku):
    """Static path of a product's picture; a generic one for products added from a scan."""
    name = f"{sku}.svg"
    if isinstance(sku, str) and os.path.exists(os.path.join(_PRODUCT_IMAGES, name)):
        return f"img/products/{name}"
    return "img/products/scanned.svg"


# ---------- Who is signed in ----------

def current_user():
    return session.get("user")


def is_owner():
    user = current_user()
    return bool(user and user.get("role") == OWNER)


def sign_in(user):
    session.clear()  # a fresh session at every sign-in
    session.permanent = True
    session["user"] = user


# After sign-in we only return to one of these pages. The address the browser
# sent is never used in the redirect itself, so nobody can send users elsewhere.
NEXT_PAGES = {
    "/shop": "customer",
    "/reservations": "my_reservations",
    "/owner": "owner",
    "/owner/shelf-scan": "owner_shelf_scan",
}


def next_endpoint(target, default):
    path = urlsplit(target if isinstance(target, str) else "").path
    return NEXT_PAGES.get(path, default)


# ---------- CSRF protection ----------
# Every form sends a secret token that only our own pages know, so another
# website cannot make a signed-in user's browser submit our forms.

CSRF_FIELD = "csrf_token"


def csrf_token():
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


@app.before_request
def check_csrf():
    if request.method != "POST" or not app.config.get("CSRF_CHECK", True):
        return None
    if request.path.startswith("/api/"):
        # Browsers cannot send JSON to another site's API without its permission (CORS).
        if request.is_json:
            return None
        return jsonify(error="Send JSON with Content-Type: application/json."), 415
    expected = session.get("_csrf", "")
    sent = request.form.get(CSRF_FIELD, "")
    if not expected or not hmac.compare_digest(sent, expected):
        abort(400)
    return None


@app.context_processor
def shared_values():
    # Values every page template can use.
    return {
        "status_of": Inventory.status,
        "labels": STATUS_LABELS,
        "user": current_user(),
        "is_owner": is_owner(),
        "csrf_token": csrf_token,
        "csrf_field": CSRF_FIELD,
        "payments_on": payments is not None,
        "test_card": TEST_CARD,
        "deposit_of": deposit_cents,
        "product_img": product_img,
    }


def login_required(view):
    """Pages for registered users: not signed in -> customer sign-in page."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_user() is None:
            flash("Please sign in or create an account to see our products.", "ok")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapper


def owner_required(view):
    """Owner pages: not signed in -> owner sign-in page; signed in without the owner role -> 403."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_user() is None:
            return redirect(url_for("owner_login", next=request.path))
        if not is_owner():
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def owner_api(view):
    """API: not signed in -> 401; signed in without the owner role -> 403 (JSON)."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_user() is None:
            return jsonify(error="Sign in first."), 401
        if not is_owner():
            return jsonify(error="Owner role required."), 403
        return view(*args, **kwargs)
    return wrapper


@app.errorhandler(403)
def forbidden(_error):
    return render_template("forbidden.html"), 403


@app.errorhandler(400)
def bad_request(_error):
    return render_template("message.html", title="Please try again",
                           text="This form has expired. Go back, refresh the page and try again."), 400


@app.errorhandler(413)
def too_large(_error):
    return render_template("message.html", title="Photo too large",
                           text="Please upload a photo smaller than 10 MB."), 413


# ---------- Public landing page ----------

@app.get("/")
def landing():
    return render_template("landing.html")


# ---------- Shop (registered users only) ----------

@app.get("/shop")
@login_required
def customer():
    query = request.args.get("q", "")
    products = [inventory.public_view(p) for p in inventory.search(query)]
    return render_template("customer.html", products=products, query=query,
                           max_reserve=MAX_RESERVE_QUANTITY)


# ---------- Reservations (customers) ----------

def make_reservation(sku, quantity):
    """Shared by the page and the API. Returns the reservation view."""
    user = current_user()
    product, reservation = inventory.reserve(sku, quantity, user["email"], user["name"])
    stock_went_down(product, reservation["quantity"])
    return reservation


def go_to_checkout(reservation):
    """Send the customer to Stripe's payment page for the deposit.
    If Stripe is not reachable, keep the reservation; they can pay later or at pickup."""
    done = url_for("deposit_paid", reservation_id=reservation["id"], _external=True)
    try:
        checkout_url = payments.create_checkout(
            reservation,
            success_url=done + "?session_id={CHECKOUT_SESSION_ID}",  # Stripe fills in the ID
            cancel_url=url_for("my_reservations", _external=True),
        )
    except PaymentError as error:
        flash(f"{error} Your reservation is saved: pay the deposit later on this page, "
              "or pay in full at pickup.", "error")
        return redirect(url_for("my_reservations"))
    return redirect(checkout_url, code=303)


@app.post("/shop/reserve")
@login_required
def reserve():
    if is_owner():
        flash("The owner account cannot reserve items. Record a sale instead.", "error")
        return redirect(url_for("customer"))
    try:
        reservation = make_reservation(request.form.get("sku"), request.form.get("quantity", 1))
    except StockError as error:
        flash(str(error), "error")
        return redirect(url_for("customer"))
    if payments is not None:
        return go_to_checkout(reservation)
    flash(f"Reserved {reservation['quantity']} × {reservation['product_name']}. "
          "We will hold it for you at the store.", "ok")
    return redirect(url_for("my_reservations"))


@app.post("/reservations/<reservation_id>/pay")
@login_required
def pay_deposit(reservation_id):
    # Pay the deposit later, for a reservation that is waiting and not paid yet.
    if payments is None:
        flash("Online payment is off. Please pay at pickup.", "error")
        return redirect(url_for("my_reservations"))
    try:
        reservation = inventory.reservation(reservation_id, customer_email=current_user()["email"])
        if reservation["status"] != RESERVED or reservation["deposit_paid"]:
            raise StockError("This reservation has nothing to pay online.")
    except StockError as error:
        flash(str(error), "error")
        return redirect(url_for("my_reservations"))
    return go_to_checkout(reservation)


@app.get("/reservations/<reservation_id>/paid")
@login_required
def deposit_paid(reservation_id):
    # Stripe sends the customer here after paying. We never trust the browser:
    # the app asks Stripe itself whether this payment page was really paid.
    email = current_user()["email"]
    try:
        reservation = inventory.reservation(reservation_id, customer_email=email)
        if reservation["deposit_paid"]:
            flash("Your deposit is paid.", "ok")
            return redirect(url_for("my_reservations"))
        payment_id = payments.confirm(request.args.get("session_id"), reservation) if payments else None
        if not payment_id:
            raise StockError("We could not confirm the payment. If you paid, refresh this page in a minute.")
        amount = deposit_cents(reservation["price"], reservation["quantity"])
        inventory.mark_deposit_paid(reservation_id, email, payment_id, amount)
        flash(f"Deposit of ${amount / 100:.2f} paid. We will hold {reservation['quantity']} × "
              f"{reservation['product_name']} for you; pay the rest at pickup.", "ok")
    except StockError as error:
        flash(str(error), "error")
    return redirect(url_for("my_reservations"))


def refund_if_paid(reservation):
    """After a cancellation: give the deposit back. Returns a note for the message."""
    if not reservation.get("deposit_paid"):
        return ""
    if payments is None:
        return " Refund the deposit in the Stripe dashboard."
    try:
        payments.refund(reservation["payment_id"])
        return f" The ${reservation['deposit_cents'] / 100:.2f} deposit was refunded."
    except PaymentError:
        return " The deposit could not be refunded automatically; refund it in the Stripe dashboard."


@app.get("/reservations")
@login_required
def my_reservations():
    return render_template("reservations.html",
                           reservations=inventory.reservations(customer_email=current_user()["email"]))


@app.post("/reservations/<reservation_id>/cancel")
@login_required
def cancel_my_reservation(reservation_id):
    try:
        _, reservation = inventory.set_reservation_status(reservation_id, CANCELLED,
                                                          customer_email=current_user()["email"])
        flash("Your reservation is cancelled." + refund_if_paid(reservation), "ok")
    except StockError as error:
        flash(str(error), "error")
    return redirect(url_for("my_reservations"))


# ---------- Customer sign up, sign in, sign out ----------

@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        try:
            user = accounts.sign_up(request.form.get("name"), request.form.get("email"),
                                    request.form.get("password"))
        except AccountError as error:
            flash(str(error), "error")
            return render_template("signup.html", name=request.form.get("name", ""),
                                   email=request.form.get("email", "")), 400
        sign_in(user)
        flash(f"Welcome, {user['name']}. Your account is ready.", "ok")
        return redirect(url_for("customer"))
    return render_template("signup.html", name="", email="")


@app.route("/login", methods=["GET", "POST"])
def login():
    next_page = request.values.get("next", "")
    if request.method == "POST":
        user = accounts.authenticate(request.form.get("email"), request.form.get("password"))
        if user is not None and user["role"] == OWNER:
            # The owner has a separate sign-in page; do not sign in here.
            flash("This is the customer sign-in. The store owner signs in on the owner page.", "error")
            return redirect(url_for("owner_login"))
        if user is None:
            flash("The email or password is not correct.", "error")
            return render_template("login.html", email=request.form.get("email", ""),
                                   next_page=next_page), 401
        sign_in(user)
        return redirect(url_for(next_endpoint(next_page, "customer")))
    return render_template("login.html", email="", next_page=next_page)


@app.post("/logout")
def logout():
    session.clear()
    flash("You have signed out.", "ok")
    return redirect(url_for("landing"))


# ---------- Owner sign-in (separate page, owner accounts only) ----------

@app.route("/owner/login", methods=["GET", "POST"])
def owner_login():
    next_page = request.values.get("next", "")
    if request.method == "POST":
        user = accounts.authenticate(request.form.get("email"), request.form.get("password"))
        if user is None or user["role"] != OWNER:
            # Same message for a wrong password and for a customer account.
            flash("The email or password is not correct.", "error")
            return render_template("owner_signin.html", email=request.form.get("email", ""),
                                   next_page=next_page), 401
        sign_in(user)
        return redirect(url_for(next_endpoint(next_page, "owner")))
    return render_template("owner_signin.html", email="", next_page=next_page)


# ---------- Owner dashboard (owner role required) ----------

@app.get("/owner")
@owner_required
def owner():
    products = inventory.all()
    summary = {
        "total": len(products),
        "units": sum(p["stock"] for p in products),
        "low": sum(1 for p in products if Inventory.status(p) == "low"),
        "out": sum(1 for p in products if Inventory.status(p) == "out"),
    }
    waiting = inventory.reservations(status=RESERVED)
    summary["reserved"] = len(waiting)
    return render_template(
        "owner.html",
        products=products,
        low_stock=inventory.low_stock(),
        summary=summary,
        waiting=waiting,
        email_on=LOW_STOCK_EMAILS_ON,
    )


@app.post("/owner/sale")
@owner_required
def owner_sale():
    try:
        product = inventory.record_sale(request.form["sku"], request.form["quantity"])
        stock_went_down(product, request.form["quantity"])
        flash(f"Sale recorded. {product['name']}: {product['stock']} left.", "ok")
    except (StockError, KeyError) as error:
        flash(str(error), "error")
    return redirect(url_for("owner"))


@app.post("/owner/restock")
@owner_required
def owner_restock():
    try:
        product = inventory.restock(request.form["sku"], request.form["quantity"])
        flash(f"Restock recorded. {product['name']}: {product['stock']} in stock.", "ok")
    except (StockError, KeyError) as error:
        flash(str(error), "error")
    return redirect(url_for("owner"))


@app.post("/owner/reservations/<reservation_id>/<action>")
@owner_required
def owner_reservation(reservation_id, action):
    new_status = {"pickup": PICKED_UP, "cancel": CANCELLED}.get(action)
    if new_status is None:
        abort(404)
    try:
        _, reservation = inventory.set_reservation_status(reservation_id, new_status)
        note = refund_if_paid(reservation) if new_status == CANCELLED else ""
        flash(f"{reservation['product_name']} for {reservation['customer_name']}: "
              f"{reservation['status_label'].lower()}.{note}", "ok")
    except StockError as error:
        flash(str(error), "error")
    return redirect(url_for("owner"))


@app.route("/owner/shelf-scan", methods=["GET", "POST"])
@owner_required
def owner_shelf_scan():
    result = None
    if request.method == "POST":
        upload = request.files.get("photo")
        try:
            result = shelf_scan.scan(upload.read() if upload else b"", inventory.all())
        except shelf_scan.ScanError as error:
            flash(str(error), "error")
    return render_template("shelf_scan.html", result=result)


@app.post("/owner/shelf-scan/apply")
@owner_required
def owner_shelf_scan_apply():
    # Update the stock of the ticked rows; create the products that do not exist yet.
    result = stock_count.apply_scan(inventory, stock_count.rows_from_form(request.form),
                                    on_stock_change=notifier.stock_changed)
    if result["updated"]:
        flash("Stock updated: " + "; ".join(result["updated"]) + ".", "ok")
    if result["created"]:
        flash("New products added: " + "; ".join(result["created"]) + ".", "ok")
    if result["skipped"]:
        flash("Not changed: " + "; ".join(result["skipped"]) + ".", "error")
    if not any(result.values()):
        flash("Nothing was ticked, so nothing changed.", "error")
        return redirect(url_for("owner_shelf_scan"))
    return redirect(url_for("owner"))


@app.get("/owner/test-error")
@owner_required
def owner_test_error():
    # Owner-only: causes a server error (HTTP 500) so we can test the alert.
    raise RuntimeError("Test error for the StockWise 5xx alert")


# ---------- API ----------

@app.get("/api/health")
def health():
    # Used by monitoring, and by the pipeline to confirm the new version is live.
    return jsonify(status="ok", storage="database" if MONGODB_URI else "memory",
                   payments="stripe-test" if payments else "off", version=APP_VERSION)


@app.get("/api/products")
def api_products():
    # Registered users only: what customers see (name, price, units in stock, status).
    if current_user() is None:
        return jsonify(error="Sign in first."), 401
    return jsonify([inventory.public_view(p) for p in inventory.search(request.args.get("q"))])


@app.get("/api/me")
def api_me():
    # Who is signed in (never includes the password hash).
    user = current_user()
    if user is None:
        return jsonify(error="Sign in first."), 401
    return jsonify(user)


def reservation_request_error(data):
    """Why a JSON reservation request is not acceptable, or None if it is fine.
    Only plain values may reach the database (blocks NoSQL injection such as {"$ne": null})."""
    if not isinstance(data, dict):
        return 'Send a JSON object, e.g. {"sku": "EL-1001", "quantity": 1}.'
    quantity = data.get("quantity", 1)
    if not isinstance(data.get("sku"), str) or isinstance(quantity, bool) or not isinstance(quantity, (int, str)):
        return "sku must be text and quantity a whole number."
    return None


@app.route("/api/reservations", methods=["GET", "POST"])
def api_reservations():
    # GET: the signed-in customer's reservations. POST {"sku", "quantity"}: create one.
    user = current_user()
    if user is None:
        return jsonify(error="Sign in first."), 401
    if request.method == "GET":
        return jsonify(inventory.reservations(customer_email=user["email"]))
    if is_owner():
        return jsonify(error="The owner account cannot reserve items."), 403
    data = request.get_json(silent=True)
    problem = reservation_request_error(data)
    if problem:
        return jsonify(error=problem), 400
    try:
        return jsonify(make_reservation(data["sku"], data.get("quantity", 1))), 201
    except StockError as error:
        return jsonify(error=str(error)), 409


@app.get("/api/owner/reservations")
@owner_api
def api_owner_reservations():
    # Owner-only API: all reservations, or ?status=reserved / picked_up / cancelled.
    status = request.args.get("status") or None
    if status not in (None, RESERVED, PICKED_UP, CANCELLED):
        return jsonify(error="status must be reserved, picked_up or cancelled."), 400
    return jsonify(inventory.reservations(status=status))


@app.get("/api/owner/low-stock")
@owner_api
def api_low_stock():
    # Owner-only API: products that are low or out of stock.
    return jsonify([
        {"sku": p["sku"], "name": p["name"], "stock": p["stock"], "status": Inventory.status(p)}
        for p in inventory.low_stock()
    ])


if __name__ == "__main__":
    # Local run only. On Azure, gunicorn starts the app (see infra/main.bicep).
    # Debug mode only when asked for (FLASK_DEBUG=1), never by default.
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=5001)
