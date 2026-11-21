"""Tests for the YOLO shelf scan (real model, run with ONNX Runtime on the CPU).
Run from the repository root with: pytest"""

import io
from pathlib import Path

import pytest
from PIL import Image

import app as app_module
import shelf_scan
from inventory import Inventory

PHOTO = Path(__file__).parent / "data" / "coco_000000000643.jpg"
OWNER = {"email": "owner@stockwise.test", "password": "owner-pass-123"}


def blank_photo(fmt="PNG"):
    buffer = io.BytesIO()
    Image.new("RGB", (320, 240), (240, 240, 240)).save(buffer, format=fmt)
    return buffer.getvalue()


def test_model_finds_objects_in_a_real_photo():
    labels = [d["label"] for d in shelf_scan.detect(shelf_scan.open_photo(PHOTO.read_bytes()))]
    assert "tv" in labels
    assert all(0.35 <= d["confidence"] <= 1 for d in shelf_scan.detect(shelf_scan.open_photo(PHOTO.read_bytes())))


def test_boxes_are_inside_the_photo():
    image = shelf_scan.open_photo(PHOTO.read_bytes())
    for d in shelf_scan.detect(image):
        x1, y1, x2, y2 = d["box"]
        assert 0 <= x1 < x2 <= image.width and 0 <= y1 < y2 <= image.height


def test_empty_photo_finds_nothing():
    assert shelf_scan.detect(shelf_scan.open_photo(blank_photo())) == []


def test_not_a_photo_is_refused():
    with pytest.raises(shelf_scan.ScanError):
        shelf_scan.open_photo(b"this is not an image")
    with pytest.raises(shelf_scan.ScanError):
        shelf_scan.open_photo(b"")


def test_comparison_with_stock():
    products = [{"sku": "CP-4001", "name": "Wireless mouse", "stock": 12},
                {"sku": "CP-4002", "name": "Mechanical keyboard", "stock": 3}]
    rows = {r["object"]: r for r in shelf_scan.compare({"mouse": 3, "keyboard": 3, "cup": 1}, products)}
    assert rows["mouse"]["note"] == "Check: 9 not on this shelf" and rows["mouse"]["ok"] is False
    assert rows["keyboard"]["note"] == "Matches the app" and rows["keyboard"]["ok"] is True
    assert rows["cup"]["note"] == "Not one of our products"
    more = {r["object"]: r for r in shelf_scan.compare({"keyboard": 5}, products)}
    assert more["keyboard"]["note"] == "Check: 2 more than the app shows"


def test_overlapping_boxes_are_merged():
    boxes = shelf_scan.np.array([[0, 0, 10, 10], [1, 1, 10, 10], [50, 50, 60, 60]], dtype=float)
    scores = shelf_scan.np.array([0.9, 0.8, 0.7])
    classes = shelf_scan.np.array([1, 1, 1])
    assert shelf_scan.non_max_suppression(boxes, scores, classes) == [0, 2]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app_module, "inventory", Inventory.from_file())
    with app_module.app.test_client() as client:
        yield client


def test_owner_scans_a_photo_on_the_website(client):
    client.post("/owner/login", data=OWNER)
    response = client.post("/owner/shelf-scan", content_type="multipart/form-data",
                           data={"photo": (io.BytesIO(PHOTO.read_bytes()), "shelf.jpg")})
    assert response.status_code == 200
    page = response.data
    assert b"Result:" in page and b"data:image/jpeg;base64," in page
    assert b"Wireless mouse" in page and b"tv" in page


def test_bad_upload_shows_a_message(client):
    client.post("/owner/login", data=OWNER)
    response = client.post("/owner/shelf-scan", content_type="multipart/form-data",
                           data={"photo": (io.BytesIO(b"not an image"), "notes.txt")})
    assert b"not a photo we can read" in response.data


def test_shelf_scan_is_owner_only(client):
    assert "/owner/login" in client.get("/owner/shelf-scan").headers["Location"]
    client.post("/signup", data={"name": "Eve", "email": "eve-scan@example.com", "password": "eve-pass-123"})
    assert client.get("/owner/shelf-scan").status_code == 403


def test_photo_too_large_is_refused(client):
    client.post("/owner/login", data=OWNER)
    big = b"0" * (11 * 1024 * 1024)
    response = client.post("/owner/shelf-scan", content_type="multipart/form-data",
                           data={"photo": (io.BytesIO(big), "big.jpg")})
    assert response.status_code == 413
