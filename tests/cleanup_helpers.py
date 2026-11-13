"""What the clean-up tests share: a fixed day, files that look old, importance levels, and pictures, videos and PDFs
made to measure."""
import os
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pikepdf
import pymupdf
from PIL import Image, ImageDraw

from ffdrive.cleanup.propose import find_proposals
from ffdrive.core.models import Rules
from ffdrive.db.catalogue import Catalogue
from ffdrive.db.inventory import Inventory
from ffdrive.db.rules import load_rules
from ffdrive.storage.importance import update_importance

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
LONG_AGO = NOW - timedelta(days=400)
LOW = "importance 0.21 of 1"
EVERY_SIZE = {"recording": 1, "pdf": 1, "document": 1, "image": 1, "other": 1}


def every_size(cat: Catalogue) -> Rules:
    """The stored rules, except every recording, picture and PDF counts as large."""
    return replace(load_rules(cat), large_bytes=EVERY_SIZE)


def proposals_now(cat: Catalogue, rules: Rules | None = None):
    """Work out each file's importance first, then find proposals, just as refresh_proposals does."""
    update_importance(cat, NOW)
    return find_proposals(cat, NOW, rules or load_rules(cat))


def aged(*paths: Path) -> None:
    """Make the files look as if they have neither changed nor been opened in 400 days."""
    for path in paths:
        os.utime(path, (LONG_AGO.timestamp(), LONG_AGO.timestamp()))


def aged_all(*folders: Path) -> None:
    """Make every file inside these folders look as if it has not changed in 400 days."""
    aged(*(path for folder in folders for path in folder.rglob("*") if path.is_file()))


def rated(cat: Catalogue, importance: float | None, *names: str) -> None:
    """Record the importance of the scanned files named, or of every file when no name is given."""
    inventory = Inventory(cat)
    for row in inventory.files(("active",)):
        if not names or row.path.name in names:
            inventory.set_importance(row.id, importance)


def by_path(proposals) -> dict[str, object]:
    return {p.path.name: p for p in proposals}


def video(path: Path, size: str = "1920x1080", seconds: int = 4) -> Path:
    """A recording with sound whose picture keeps moving, encoded at high quality: shrunk, it is always smaller."""
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(seconds), "-c:v", "libx264", "-crf", "16",
                    "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


def picture(path: Path, size=(4000, 3000), **options) -> Path:
    """A picture made of lines: once shrunk, the PNG may even be larger."""
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    for x in range(0, size[0], 50):
        draw.line([(x, 0), (size[0] - x, size[1])], fill=(x % 256, 80, 160), width=3)
    image.save(path, **options)
    return path


def photo(path: Path, size=(4000, 3000)) -> Path:
    """A picture with noise, like a photo: shrunk, it is always smaller."""
    noise = Image.effect_noise(size, 60)
    Image.merge("RGB", (noise, Image.linear_gradient("L").resize(size), noise.transpose(Image.Transpose.FLIP_LEFT_RIGHT))
                ).save(path)
    return path


def pdf_with_picture(path: Path, picture_path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    page.insert_text((40, 40), "Results of the pilot", fontsize=20)
    page.insert_image(pymupdf.Rect(40, 60, 800, 560), filename=str(picture_path))
    doc.save(path)
    doc.close()
    return path
