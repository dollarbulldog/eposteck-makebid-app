"""One private default unit file for the single authorized MakeBid account."""
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from engine import units

FOLDER = Path(os.environ.get("LOCALAPPDATA") or Path.home()/".local"/"share") / "POSTECK" / "MakeBid"


def read_default(version="unit.txt"):
    path = FOLDER / version
    if not path.exists():
        return None
    data = path.read_bytes()
    units(data)
    return data


def replace(path, data):
    with NamedTemporaryFile(dir=FOLDER, delete=False) as tmp:
        tmp.write(data)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def save_default(data):
    units(data)
    FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    previous = read_default()
    if previous and previous != data:
        replace(FOLDER/"unit.previous.txt", previous)
    replace(FOLDER/"unit.txt", data)

