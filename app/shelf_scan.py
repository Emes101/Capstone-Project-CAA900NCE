"""YOLO shelf scan: count products in a shelf photo, inside the web app.

The owner uploads a photo on /owner/shelf-scan. A ready-made YOLOv8n model
(trained on the COCO dataset's 80 everyday objects, saved in ONNX format) finds
the objects in the photo. The page shows the photo with boxes and compares the
count of each of our products with the stock the app expects.

ONNX Runtime runs the model on the web server's CPU, so no GPU, PyTorch or
laptop setup is needed. The photo is processed in memory and never saved.

Limits: COCO only knows some of our products (mouse, keyboard). Recognising
every product would need our own training photos.
"""

import base64
import io
import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError

MODEL_DIR = Path(__file__).parent / "models"
MODEL_FILE = MODEL_DIR / "yolov8n.onnx"
LABELS = json.loads((MODEL_DIR / "coco_labels.json").read_text(encoding="utf-8"))
INPUT_SIZE = 640
MAX_PIXELS = 40_000_000  # refuse huge images (protects the server's memory)

# COCO object name -> our product SKU. Edit this list when products change.
COCO_TO_SKU = {
    "mouse": "CP-4001",      # Wireless mouse
    "keyboard": "CP-4002",   # Mechanical keyboard
}

# Prefix for products the owner adds from a scan, e.g. "cup" -> "YO-CUP".
SCANNED_SKU_PREFIX = "YO-"
# Things YOLO knows that a store does not sell: not ticked for update by default.
NOT_STOCK = {"person", "chair", "couch", "bed", "dining table", "toilet", "sink",
             "potted plant", "refrigerator", "oven", "car", "dog", "cat", "bird"}


def scanned_sku(label):
    """SKU for a product created from a scan: "cell phone" -> "YO-CELL-PHONE"."""
    return SCANNED_SKU_PREFIX + re.sub(r"[^A-Z0-9]+", "-", label.upper()).strip("-")


def find_product(label, products, mapping=COCO_TO_SKU):
    """The product a YOLO label belongs to: our mapping, a product made from an
    earlier scan, or a product with the same name. None if there is none."""
    by_sku = {p["sku"]: p for p in products}
    for sku in (mapping.get(label), scanned_sku(label)):
        if sku in by_sku:
            return by_sku[sku]
    return next((p for p in products if p.get("name", "").strip().lower() == label.lower()), None)


class ScanError(ValueError):
    """A problem with the uploaded photo that the user can fix."""


@lru_cache(maxsize=1)
def _get_session():
    """Load the model once, the first time a photo is scanned."""
    import onnxruntime as ort  # loaded only when needed, so pages start fast
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1  # a small App Service plan has one core
    return ort.InferenceSession(str(MODEL_FILE), sess_options=options,
                                providers=["CPUExecutionProvider"])


def open_photo(data):
    """Bytes from the upload -> an upright RGB image, or ScanError."""
    if not data:
        raise ScanError("Please choose a photo to scan.")
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ScanError("That file is not a photo we can read. Please upload a JPG or PNG.") from error
    image = ImageOps.exif_transpose(image)  # phone photos: apply the camera's rotation
    return image.convert("RGB")


def letterbox(image, size=INPUT_SIZE):
    """Resize keeping the shape, and pad to size x size (as YOLO was trained)."""
    width, height = image.size
    scale = min(size / width, size / height)
    new_w, new_h = round(width * scale), round(height * scale)
    resized = image.resize((new_w, new_h), Image.BILINEAR)
    canvas = Image.new("RGB", (size, size), (114, 114, 114))
    pad_x, pad_y = (size - new_w) // 2, (size - new_h) // 2
    canvas.paste(resized, (pad_x, pad_y))
    array = np.asarray(canvas, dtype=np.float32) / 255.0
    return array.transpose(2, 0, 1)[np.newaxis, ...], scale, pad_x, pad_y


def iou(box, boxes):
    x1 = np.maximum(box[0], boxes[:, 0])
    y1 = np.maximum(box[1], boxes[:, 1])
    x2 = np.minimum(box[2], boxes[:, 2])
    y2 = np.minimum(box[3], boxes[:, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    area = (box[2] - box[0]) * (box[3] - box[1])
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    return inter / np.maximum(area + areas - inter, 1e-9)


def non_max_suppression(boxes, scores, classes, iou_threshold=0.45):
    """Keep the best box when several boxes of the same class overlap."""
    keep = []
    for cls in np.unique(classes):
        idx = np.where(classes == cls)[0]
        idx = idx[np.argsort(-scores[idx])]
        while idx.size:
            best = idx[0]
            keep.append(best)
            if idx.size == 1:
                break
            overlaps = iou(boxes[best], boxes[idx[1:]])
            idx = idx[1:][overlaps < iou_threshold]
    return sorted(keep, key=lambda i: -scores[i])


def detect(image, confidence=0.35):
    """Run the model. Returns a list of {label, confidence, box} in photo pixels."""
    tensor, scale, pad_x, pad_y = letterbox(image)
    output = _get_session().run(None, {"images": tensor})[0][0].T  # (8400, 84)
    class_scores = output[:, 4:]
    classes = class_scores.argmax(axis=1)
    scores = class_scores[np.arange(len(classes)), classes]
    mask = scores >= confidence
    if not mask.any():
        return []
    cx, cy, w, h = (output[mask, i] for i in range(4))
    boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1)
    boxes[:, [0, 2]] = (boxes[:, [0, 2]] - pad_x) / scale
    boxes[:, [1, 3]] = (boxes[:, [1, 3]] - pad_y) / scale
    width, height = image.size
    boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, width)
    boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, height)
    scores, classes = scores[mask], classes[mask]
    return [
        {"label": LABELS[int(classes[i])], "confidence": round(float(scores[i]), 2),
         "box": [round(float(v), 1) for v in boxes[i]]}
        for i in non_max_suppression(boxes, scores, classes)
    ]


def compare(counts, products, mapping=COCO_TO_SKU):
    """Rows comparing what the photo shows with the stock the app expects."""
    rows = []
    for obj in sorted(set(counts) | set(mapping)):
        seen = counts.get(obj, 0)
        product = find_product(obj, products, mapping)
        # Ticked for "update inventory" by default: seen in the photo and sold in a store.
        tick = seen > 0 and obj not in NOT_STOCK
        if product is None:
            rows.append({"object": obj, "seen": seen, "product": None, "expected": None,
                         "note": "Not one of our products", "ok": None,
                         "sku": None, "tick": tick})
            continue
        expected = product["stock"]
        if seen == expected:
            note, ok = "Matches the app", True
        elif seen < expected:
            note, ok = f"Check: {expected - seen} not on this shelf", False
        else:
            note, ok = f"Check: {seen - expected} more than the app shows", False
        rows.append({"object": obj, "seen": seen, "product": product["name"],
                     "expected": expected, "note": note, "ok": ok,
                     "sku": product["sku"], "tick": tick})
    return rows


def draw(image, detections, max_side=1000):
    """The photo with labelled boxes, as a data URL the page can show directly."""
    picture = image.copy()
    draw_on = ImageDraw.Draw(picture)
    line = max(2, round(max(picture.size) / 300))
    for d in detections:
        ours = d["label"] in COCO_TO_SKU
        colour = (30, 122, 58) if ours else (46, 109, 176)
        draw_on.rectangle(d["box"], outline=colour, width=line)
        text = f"{d['label']} {d['confidence']:.2f}"
        x, y = d["box"][0], max(0, d["box"][1] - 14)
        draw_on.rectangle([x, y, x + 7 * len(text) + 6, y + 14], fill=colour)
        draw_on.text((x + 3, y + 1), text, fill=(255, 255, 255))
    picture.thumbnail((max_side, max_side))
    buffer = io.BytesIO()
    picture.save(buffer, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def scan(data, products, confidence=0.35):
    """Everything the page needs for one uploaded photo."""
    image = open_photo(data)
    detections = detect(image, confidence)
    counts = Counter(d["label"] for d in detections)
    return {
        "total": len(detections),
        "rows": compare(counts, products),
        "image": draw(image, detections),
        "detections": detections,
    }
