"""Collects the files to upload. Nothing leaves the computer here."""
import io
import json
import os
import zipfile

from colab_handoff.bridge import HandoffError
from colab_handoff.files import signature

STATE_DIR = ".handoff"
SKIP_DIRS = {STATE_DIR, ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__"}


def is_secret(name):
    return name.lower().startswith(".env")


def exact_case(project, relative):
    """Windows ignores case, Colab does not. Return the path as it is spelled on disk."""
    folder, parts = project, []
    for part in relative.split(os.sep):
        names = os.listdir(folder)
        if part not in names:
            part = next((n for n in names if n.lower() == part.lower()), part)
        parts.append(part)
        folder = os.path.join(folder, part)
    return "/".join(parts)


def collect(project, uploads):
    """{path on Colab: local path} and the secret files that were left out."""
    files, secrets = {}, []
    for item in uploads:
        full = os.path.abspath(os.path.join(project, item))
        try:
            relative = os.path.relpath(full, project)
        except ValueError:  # another drive
            relative = ".."
        if relative.split(os.sep)[0] == "..":
            raise HandoffError(f"{item} is outside the project folder. Run the command from a folder that contains it.")
        if not os.path.exists(full):
            raise HandoffError(f"{item} does not exist.")
        if os.path.isfile(full):  # named explicitly, so even .env is intended
            files[exact_case(project, relative)] = full
            continue
        base = exact_case(project, relative) if relative != "." else ""
        for folder, dirs, names in os.walk(full):
            secrets += ["/".join(filter(None, [base, os.path.relpath(os.path.join(folder, d), full).replace(os.sep, "/")])) + "/" for d in dirs if is_secret(d)]
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not is_secret(d))
            for name in sorted(names):
                path = os.path.join(folder, name)
                key = "/".join(filter(None, [base, os.path.relpath(path, full).replace(os.sep, "/")]))
                if is_secret(name):
                    secrets.append(key)
                else:
                    files[key] = path
    return files, sorted(set(secrets) - set(files))


def pack(files, job):
    """(zip bytes, {path: signature at upload time})"""
    signatures, buffer = {}, io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        z.writestr("job.json", json.dumps(job))
        for key, path in sorted(files.items()):
            signatures[key] = signature(path)
            z.write(path, "project/" + key)
    return buffer.getvalue(), signatures
