"""Small file helpers shared by the local modules."""
import hashlib
import json
import os
import time


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def signature(path):
    """Size and modification time, or None when the file does not exist."""
    try:
        s = os.stat(path)
        return [s.st_size, s.st_mtime_ns]
    except FileNotFoundError:
        return None


def replace(source, target):
    """os.replace that waits briefly when another Windows process has the target open."""
    for attempt in range(40):
        try:
            return os.replace(source, target)
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.05)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, value):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(value, f)  # ASCII, because Linux file names need not be valid Unicode
    replace(path + ".tmp", path)
