"""Private, restartable replay records. A public gate report is never a cache."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

STATE = ".aris/repro-state.json"
FILES = ".aris/repro-files"
VERSION = 1


def prepare(work, kit=None, reset=False):
    """Older kits linked the whole .aris directory into every paper. Share
    only the tools and guidance. Never import another paper's writable data:
    of the old shared directory only this paper's own verified evidence comes
    along, proven by hash (carry_evidence)."""
    local = Path(work) / ".aris"
    old = None
    if local.is_symlink():
        old = Path(os.path.realpath(local))
        kit = kit or old
        local.unlink()
    local.mkdir(exist_ok=True, parents=True)
    if old is not None:
        carry_evidence(work, old / "evidence.json")
    if kit:
        for name in ("tools", "env-ledger.md", "assurance.txt"):
            dest = local / name
            # A kit that moved leaves the link pointing nowhere: point it again.
            if dest.is_symlink() and not dest.exists():
                dest.unlink()
            if not os.path.lexists(dest):
                dest.symlink_to(Path(kit).absolute() / name)
    for name in (STATE, FILES, ".aris/evidence.json"):
        p = Path(work) / name
        if p.is_symlink():
            p.unlink()
    if reset:
        (Path(work) / STATE).unlink(missing_ok=True)
        prune(work, [])


def carry_evidence(work, shared):
    """The evidence chain (.aris/evidence.json: the hashes step 10 and the
    aggregation replay verified) sat in the one .aris older kits shared, so a
    paper past step 10 when its kit upgrades would lose it, and step 14 would
    turn away every number from a declared output -- back to step 11, again and
    again, with nothing to re-verify them. Carry over what is provably this
    paper's: an entry whose file here still hashes to what was verified.
    Another paper's entries do not match, so they never become evidence here
    (one that does names the very same bytes), and an entry is carried only as
    the evidence chain itself would accept it at use."""
    dest = Path(work) / ".aris" / "evidence.json"
    if os.path.lexists(dest):
        return
    try:
        old = json.loads(Path(shared).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(old, dict):
        return
    carried = {}
    declared = old.get("declared")
    if isinstance(declared, dict):
        mine = {rel: sha for rel, sha in declared.items() if same_file(work, rel, sha)}
        if mine:
            carried["declared"] = mine
    agg = old.get("aggregation")
    outputs = agg.get("outputs") if isinstance(agg, dict) else None
    if isinstance(outputs, dict) and outputs and all(same_file(work, rel, sha) for rel, sha in outputs.items()):
        carried["aggregation"] = agg
    if carried:
        atomic_json(str(dest), carried)


def same_file(work, rel, sha):
    """`rel` names a regular file inside `work` (no link, no way out) whose
    bytes hash to `sha`."""
    if not isinstance(rel, str) or not isinstance(sha, str) or not rel or os.path.isabs(rel):
        return False
    path = os.path.join(work, rel)
    root = os.path.realpath(work)
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    if os.path.commonpath([root, os.path.realpath(path)]) != root:
        return False
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return False
    return h.hexdigest() == sha


def atomic_json(path, data):
    """A kill during serialization leaves the preceding complete file."""
    f = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=os.path.dirname(path),
                                    suffix=".json.tmp", delete=False)
    try:
        with f:
            json.dump(data, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def load(work):
    try:
        state = json.loads((Path(work) / STATE).read_text(encoding="utf-8"))
        if (isinstance(state, dict) and state.get("version") == VERSION
                and state.get("workdir") == os.path.realpath(work)
                and state.get("status") in ("running", "failed", "passed")
                and isinstance(state.get("entries"), list)
                and isinstance(state.get("pending"), list)
                and all(isinstance(e, dict) and isinstance(e.get("script"), str)
                        and isinstance(e.get("output"), str) and isinstance(e.get("failure"), str)
                        for e in state["pending"])
                and all(isinstance(e, dict) and isinstance(e.get("script"), str)
                        and isinstance(e.get("output"), str) and isinstance(e.get("path"), str)
                        and isinstance(e.get("folder", ""), str)
                        and ("result" not in e or (isinstance(e["result"], dict)
                             and isinstance(e.get("checked_at"), str)))
                        for e in state["entries"])):
            return state
    except (OSError, ValueError):
        pass
    return {}


def save(work, state, status="running"):
    state.update(version=VERSION, workdir=os.path.realpath(work), status=status)
    atomic_json(os.path.join(work, STATE), state)


def digest_tree(root):
    """Hash the whole regenerated feed, including undeclared side files.
    A symlink or special file isn't a self-contained copy. Regenerate it."""
    h = hashlib.sha256()
    for directory, dirs, names in os.walk(root, onerror=raise_error):
        dirs.sort()
        if any(os.path.islink(os.path.join(directory, d)) for d in dirs):
            return None
        for name in sorted(names):
            path = os.path.join(directory, name)
            if os.path.islink(path) or not os.path.isfile(path):
                return None
            h.update(os.fsencode(os.path.relpath(path, root)) + b"\0")
            file_hash = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    file_hash.update(chunk)
            h.update(file_hash.digest())
    return h.hexdigest()


def raise_error(error):
    raise error


def feed(work, entry):
    name = entry.get("folder")
    if (not isinstance(name, str) or not name.startswith("feed-")
            or os.path.basename(name) != name or not entry.get("digest")):
        return None
    path = os.path.join(work, FILES, name)
    try:
        if not os.path.islink(path) and digest_tree(path) == entry["digest"]:
            return path
    except OSError:
        pass
    return None


def prune(work, entries):
    """Only remove gate-owned scratch directories, never paths from a record."""
    root = Path(work) / FILES
    live = {e.get("folder") for e in entries}
    for path in root.glob("feed-*"):
        if path.name not in live and not path.is_symlink() and path.is_dir():
            shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    prepare(sys.argv[1], sys.argv[2], "--reset" in sys.argv[3:])
