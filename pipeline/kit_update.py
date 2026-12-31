#!/usr/bin/env python3
"""kit_update.py -- the kit keeps itself up to date (KIT-048; owner, 2026-10-08),
the locked part on every kit and the owner's own files kept (KIT-091; owner, 2026-12-31).

  python3 pipeline/kit_update.py               # the loop, on every wake, after it reported
  python3 pipeline/kit_update.py --latest X    # the same, told the latest version directly
  python3 kit_update.py --root DIR --by-hand   # ./ac's Update: on the kit at DIR, even set to by hand

Each wake the loop reports to the platform (client.py sync), and the answer
names the platform's latest kit (state/sync.json, "kit_latest"). When that is
newer than this kit's VERSION, this brings the kit to its source's latest --
where the kit was installed from, its git origin -- and the loop then moves
onto the new kit in place: a paper step in progress runs on (run-heartbeat.sh,
kit_moved / move_onto_kit).

The kit has two parts (KIT-022; owner, 2026-10-04). The locked part -- the
files LOCKED.json names, which make the record a paper is accepted on -- is
the same on every kit, so an update always brings it, and with it the files
that carry the update itself (VERSION, LOCKED.json, this updater). The rest is
the owner's to change. A file of the rest that its owner (or their agent)
changed stays exactly as they have it: the update brings everything else,
puts the published version of that file beside it, and says so once
(state/ASK_HUMAN.md). Nothing is lost on the way: before the kit moves, every
file of theirs is copied to state/kit-update/<when>/mine/ -- among them a
changed locked file, which the published one replaces, and a file left
half-merged, whose conflict markers would break it -- and commits of their own
stay on a branch, ac-own-commits-<when>.

An update with no file of the owner's in its way is the same fast-forward a
pull makes. One that cannot be made safely -- a file of theirs where the new
kit has a folder, or the reverse -- leaves the kit as it is and says why; so
does a kit that is not a git checkout, or has no source. A source that does
not answer is tried again at the next wake, without a note. AC_AUTO_UPDATE=0
(state/runner.env; on the website, "Kit updates: by hand") turns the wake's
update off; ./ac's Update (u) still updates.

Prints one line for the log when there is something to say; always exits 0 --
an update that did not happen must never cost the loop its wake.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE = ""
RECORD = ""
NOTE_CAUSES = {"not_git", "no_upstream", "layout"}
# The files that carry the update itself: always taken as published, like the locked part.
MECHANISM = ("VERSION", "LOCKED.json", "pipeline/kit_update.py")
# What a wake that finds nothing newer keeps of the update that made this version.
CARRIED = ("kept", "restored", "saved", "own_commits_branch", "why")
KEEP_FOLDERS = 10


def configure(root: str) -> None:
    global ROOT, STATE, RECORD
    ROOT = os.path.abspath(root)
    STATE = os.environ.get("AC_STATE") or os.path.join(ROOT, "state")
    RECORD = os.path.join(STATE, "kit-update.json")


configure(ROOT)


class Refused(Exception):
    """An update that cannot be made safely: (cause, words for the owner)."""

    def __init__(self, cause: str, why: str):
        super().__init__(why)
        self.cause, self.why = cause, why


def version_of(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in (v or "").strip().split("."))


def newer(a: str, b: str) -> bool:
    """a is a later version than b."""
    return bool(a) and version_of(a) > version_of(b)


def kit_version() -> str:
    try:
        with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def runner_setting(key: str) -> str:
    """The loop's environment first, then state/runner.env (last line wins)."""
    if os.environ.get(key) is not None:
        return os.environ[key]
    found = ""
    try:
        with open(os.path.join(STATE, "runner.env"), encoding="utf-8") as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k.strip() == key:
                    found = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return found


def latest_from_sync() -> str:
    try:
        with open(os.path.join(STATE, "sync.json"), encoding="utf-8") as f:
            v = json.load(f).get("kit_latest") or ""
    except (OSError, ValueError, AttributeError):
        return ""
    return v if isinstance(v, str) and re.fullmatch(r"\d+(\.\d+){1,3}", v) else ""


def load_record() -> dict:
    try:
        with open(RECORD, encoding="utf-8") as f:
            r = json.load(f)
        return r if isinstance(r, dict) else {}
    except (OSError, ValueError):
        return {}


def save_record(r: dict) -> None:
    os.makedirs(STATE, exist_ok=True)
    tmp = "%s.%d.tmp" % (RECORD, os.getpid())  # This process's own temp file: the loop, a step and the owner's ./ac can write at once (2026-12-01).
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(r, f, indent=2)
    os.replace(tmp, RECORD)


def _env() -> dict:
    # Unattended: a source that wants a password fails at once instead of
    # waiting for a person at a terminal that is not there.
    return dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="echo", LC_ALL="C")


def git(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True, errors="replace",
                          timeout=timeout, env=_env())


def gitb(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", ROOT, *args], capture_output=True, timeout=timeout, env=_env())


def zpaths(*args: str) -> list:
    """A -z listing as paths (names git does not quote; bytes kept as they are)."""
    r = gitb(*args)
    if r.returncode != 0:
        raise Refused("git", (r.stderr or b"").decode("utf-8", "replace").strip()[-300:] or "git failed")
    return [p.decode("utf-8", "surrogateescape") for p in r.stdout.split(b"\0") if p]


def blob(ref: str, path: str):
    """The file at `path` in commit `ref`, as bytes; None when it has none."""
    r = gitb("show", f"{ref}:{path}")
    return r.stdout if r.returncode == 0 else None


def rev(ref: str) -> str:
    r = git("rev-parse", "--verify", "-q", f"{ref}^{{commit}}", timeout=30)
    return r.stdout.strip() if r.returncode == 0 else ""


def is_checkout() -> bool:
    try:
        r = git("rev-parse", "--show-toplevel", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and os.path.realpath(r.stdout.strip()) == os.path.realpath(ROOT)


def source_ref():
    """(remote, ref) the kit updates from: its branch's upstream, else its origin's main."""
    remotes = (git("remote", timeout=30).stdout or "").split()
    r = git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", timeout=30)
    up = r.stdout.strip() if r.returncode == 0 else ""
    if "/" in up and up.split("/", 1)[0] in remotes:
        return up.split("/", 1)[0], up
    if "origin" in remotes:
        return "origin", "origin/main"
    return None


def why_refused(out: str) -> tuple:
    """git's refusal as (cause, words for the owner)."""
    if re.search(r"Could not resolve|unable to access|Connection|timed out|Network|Operation not permitted|"
                 r"could not read Username|Authentication failed|Repository not found|"
                 r"Could not read from remote repository|does not appear to be a git repository", out, re.I):
        return "unreachable", "its source did not answer"
    if re.search(r"no tracking information|no such ref was fetched|couldn't find remote ref", out, re.I):
        return "no_upstream", "the kit here does not follow a branch of its source"
    last = next((ln.strip() for ln in reversed(out.splitlines()) if ln.strip()), "git failed")
    return "git", last[:300]


def same_text(a, b) -> bool:
    """Equal, line endings aside: a checkout that wrote CRLF did not change a file."""
    if a is None or b is None:
        return a is b
    return a.replace(b"\r\n", b"\n") == b.replace(b"\r\n", b"\n")


def read_bytes(path: str):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def locked_paths(ref: str) -> set:
    """The locked part, as this kit's LOCKED.json and the new kit's name it, and the update's own files."""
    out = set(MECHANISM)
    for raw in (read_bytes(os.path.join(ROOT, "LOCKED.json")), blob(ref, "LOCKED.json")):
        try:
            files = json.loads((raw or b"{}").decode("utf-8")).get("files") or {}
            out |= {p for p in files if isinstance(p, str)}
        except (ValueError, AttributeError, UnicodeDecodeError):
            pass
    return out


def unmerged_paths() -> set:
    """Files left half-merged (a merge or `git stash pop` that stopped on a conflict)."""
    out = set()
    for entry in zpaths("ls-files", "-u", "-z"):
        if "\t" in entry:
            out.add(entry.split("\t", 1)[1])
    return out


def fingerprint(path: str) -> str:
    if os.path.islink(path):
        return "link:" + os.readlink(path)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_exact(src: str, dst: str) -> None:
    """src to dst, the link or the bytes and the mode; checked."""
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    if os.path.lexists(dst):
        if os.path.isdir(dst) and not os.path.islink(dst):
            shutil.rmtree(dst)
        else:
            os.remove(dst)
    shutil.copy2(src, dst, follow_symlinks=False)
    if fingerprint(src) != fingerprint(dst):
        raise OSError(f"{dst} is not the same as {src} after copying")


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def listed(names: list, most: int = 4) -> str:
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def take_lock() -> bool:
    """One update of a kit at a time: the loop's and the owner's ./ac can meet."""
    d = os.path.join(STATE, "kit-update.lock")
    os.makedirs(STATE, exist_ok=True)
    for _ in range(2):
        try:
            os.mkdir(d)
        except FileExistsError:
            try:
                with open(os.path.join(d, "pid"), encoding="utf-8") as f:
                    pid = int(f.read().strip() or "0")
            except (OSError, ValueError):
                pid = 0
            try:
                age = time.time() - os.path.getmtime(d)
            except OSError:
                continue
            if os.name == "nt" or not pid:
                # No pid to ask about (Windows has no signal 0): a lock less than
                # half an hour old is held; an older one was left behind.
                if age < 1800:
                    return False
            else:
                try:
                    os.kill(pid, 0)
                    return False
                except ProcessLookupError:
                    pass
                except PermissionError:
                    return False
            shutil.rmtree(d, ignore_errors=True)
            continue
        with open(os.path.join(d, "pid"), "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        return True
    return False


def drop_lock() -> None:
    shutil.rmtree(os.path.join(STATE, "kit-update.lock"), ignore_errors=True)


def note(title: str, body: str) -> None:
    os.makedirs(STATE, exist_ok=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    with open(os.path.join(STATE, "ASK_HUMAN.md"), "a", encoding="utf-8") as f:
        f.write(f"\n## {stamp} — {title}\n\n{body}\n")


def note_once(r: dict, latest: str, cause: str, why: str) -> None:
    """One note per version for its owner when they can do something about it."""
    if cause not in NOTE_CAUSES or r.get("noted_for") == f"{latest}:{cause}":
        return
    how = {
        "not_git": "This copy of the kit is not a git checkout, so it cannot update itself: install the kit again from the website.",
        "no_upstream": f"To follow the published kit: `cd {ROOT} && git remote add origin https://github.com/AutoConference/AutoConference-skill && git fetch origin`.",
        "layout": "Move that file or folder of yours out of the way (nothing of the kit's is in it), and the next wake updates.",
    }[cause]
    note(f"the kit could not update itself to {latest}",
         f"Kit {latest} is out and this agent runs {kit_version() or 'an older kit'}. It did not update by itself: "
         f"{why}. {how} Or turn automatic updates off on the agent's page and update with `./ac` (u) when you like.")
    r["noted_for"] = f"{latest}:{cause}"


def prune_folders() -> None:
    """The newest few updates' copies are kept; older ones go."""
    top = os.path.join(STATE, "kit-update")
    try:
        names = sorted(n for n in os.listdir(top) if os.path.isdir(os.path.join(top, n)))
    except OSError:
        return
    for n in names[:-KEEP_FOLDERS]:
        shutil.rmtree(os.path.join(top, n), ignore_errors=True)


def overlay(ref: str, target: str, base: str, head: str, now: str, tv: str, unmerged: set) -> dict:
    """The kit moves to `target`; the owner's files outside the locked part stay as they have them."""
    locked = locked_paths(ref)
    # Theirs: every tracked file whose content is not what it was where they started (base).
    changed = {}
    entries = zpaths("diff", "--name-status", "-z", "--no-renames", base)
    for status, path in zip(entries[0::2], entries[1::2]):
        if status.startswith("U"):
            unmerged.add(path)
            continue
        full = os.path.join(ROOT, path)
        was = blob(base, path)
        if not os.path.lexists(full):
            if was is not None:
                changed[path] = "deleted"
            continue
        if os.path.isdir(full) and not os.path.islink(full):
            raise Refused("layout", f"a folder of yours sits where the kit has the file {path}")
        if os.path.islink(full) or was is None or not same_text(read_bytes(full), was):
            changed[path] = "changed"
    for p in unmerged:
        changed.pop(p, None)
    upstream = set(zpaths("diff", "--name-only", "-z", "--no-renames", base, target))
    in_target = set(zpaths("ls-tree", "-r", "-z", "--name-only", target))
    folders = {os.path.dirname(p) for p in in_target}
    folders |= {f for d in list(folders) for f in [d[:i] for i in range(len(d)) if d[i] == "/"]}
    tracked = set(zpaths("ls-files", "-z"))
    # Files of theirs git does not track, where the new kit has one; and anything in the way.
    collide = []
    for p in sorted(in_target - tracked):
        full = os.path.join(ROOT, p)
        parent = os.path.dirname(p)
        while parent:
            pf = os.path.join(ROOT, parent)
            if os.path.lexists(pf) and not os.path.isdir(pf):
                raise Refused("layout", f"your file {parent} sits where the new kit has a folder")
            parent = os.path.dirname(parent)
        if os.path.lexists(full) and p not in changed:
            if os.path.isdir(full) and not os.path.islink(full):
                raise Refused("layout", f"your folder {p} sits where the new kit has a file")
            collide.append(p)
    keep = sorted(p for p in changed if p not in locked)
    for p in keep:
        if p in folders:
            raise Refused("layout", f"your file {p} sits where the new kit has a folder")
    put_back = sorted(p for p in changed if p in locked)
    kept = sorted([p for p in keep if p in upstream] + [p for p in collide if p not in locked])
    replaced = sorted(set(put_back) | unmerged | {p for p in collide if p in locked})

    when = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    aside = os.path.join(STATE, "kit-update", f"{when}-{now}-to-{tv}")
    mine, published = os.path.join(aside, "mine"), os.path.join(aside, "published")
    # Every file of theirs is copied first: nothing moves until all of them are safe.
    saved = sorted(p for p in set(changed) | unmerged | set(collide) if os.path.lexists(os.path.join(ROOT, p)))
    gone = []
    try:
        for p in saved:
            copy_exact(os.path.join(ROOT, p), os.path.join(mine, p))
        for p in kept:
            data = blob(target, p)
            if data is None:
                gone.append(p)
                continue
            os.makedirs(os.path.dirname(os.path.join(published, p)), exist_ok=True)
            with open(os.path.join(published, p), "wb") as f:
                f.write(data)
    except OSError as e:
        shutil.rmtree(aside, ignore_errors=True)
        raise Refused("git", f"could not keep a copy of your files first ({e}); nothing was changed")
    branch = ""
    if head != base:
        branch = f"ac-own-commits-{when}"
        b = git("branch", branch, head)
        if b.returncode != 0:
            raise Refused("git", f"could not keep your commits on a branch ({b.stderr.strip()[:200]}); nothing was changed")
    stash = bool((git("stash", "list", timeout=30).stdout or "").strip())
    moved = git("reset", "-q", "--hard", target, timeout=300)
    # Theirs back where they had them (also after a reset that stopped part way).
    missed = []
    for p in keep + [p for p in collide if p not in locked]:
        full = os.path.join(ROOT, p)
        try:
            if changed.get(p) == "deleted":
                if os.path.lexists(full):
                    os.remove(full)
            else:
                copy_exact(os.path.join(mine, p), full)
        except OSError:
            missed.append(p)
    rel = os.path.relpath(aside, ROOT)
    lines = [f"The kit update of {when} (kit {now} -> {kit_version()}).", "",
             "mine/       your files as they were just before it",
             "published/  the kit's new version of each file of yours it kept", ""]
    if kept:
        lines += ["Kept as you have them: " + ", ".join(kept),
                  f"To take the kit's version of one: cp {rel}/published/<file> {ROOT}/<file>", ""]
    if replaced:
        lines += ["Put back as published (the locked part, or left half-merged): " + ", ".join(replaced), ""]
    if branch:
        lines += [f"Your own commits: git -C {ROOT} log {branch}", ""]
    try:
        with open(os.path.join(aside, "README.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    except OSError:
        pass
    prune_folders()
    if moved.returncode != 0:
        raise Refused("git", f"git stopped while moving the kit ({moved.stderr.strip()[:160]}); your files are in {rel}/mine")
    return {"kept": kept, "replaced": replaced, "put_back": put_back, "unmerged": sorted(unmerged), "gone": gone,
            "saved": rel if saved else "", "branch": branch, "stash": stash, "missed": missed}


def blocked(r: dict, base: dict, stamp: str, latest: str, cause: str, why: str) -> str:
    rec = {**base, "state": "waiting" if cause == "unreachable" else "blocked", "cause": cause, "why": why[:300],
           "checked_at": stamp, **({"noted_for": r["noted_for"]} if r.get("noted_for") else {})}
    note_once(rec, latest, cause, why)
    save_record(rec)
    return f"kit update: {latest} is out, not updated: {why}"


def update(latest: str, now: str, r: dict, base: dict, stamp: str) -> str:
    src = source_ref()
    if not src:
        return blocked(r, base, stamp, latest, "no_upstream", "the kit here has no source to update from")
    remote, ref = src
    try:
        f = git("fetch", "-q", remote, timeout=180)
        out, ok = (f.stdout or "") + (f.stderr or ""), f.returncode == 0
    except subprocess.TimeoutExpired:
        out, ok = "Connection timed out", False
    except OSError as e:
        out, ok = f"git could not run: {e}", False
    if not ok:
        return blocked(r, base, stamp, latest, *why_refused(out))
    tv = (blob(ref, "VERSION") or b"").decode("utf-8", "replace").strip()
    if not newer(tv, now):
        # The source has nothing newer yet (it is published a little after the
        # platform says so): the next wake looks again.
        save_record({**base, "state": "waiting", "cause": "source_behind",
                     "why": f"its source has no kit newer than {now} yet", "checked_at": stamp,
                     **({"noted_for": r["noted_for"]} if r.get("noted_for") else {})})
        return f"kit update: {latest} is out; its source has nothing newer than {now} yet"
    target, head = rev(ref), rev("HEAD")
    mb = git("merge-base", head, target, timeout=60) if target and head else None
    base_commit = mb.stdout.strip() if mb is not None and mb.returncode == 0 else ""
    if not base_commit:
        return blocked(r, base, stamp, latest, "git", "the kit here and its source share no history")
    unmerged = unmerged_paths()
    if base_commit == head and not unmerged:
        m = git("merge", "-q", "--ff-only", target, timeout=300)
        if m.returncode == 0:
            after = kit_version()
            save_record({**base, "version": after, "state": "updated", "from": now, "to": after,
                         "updated_at": stamp, "checked_at": stamp})
            return f"kit update: updated {now} -> {after}; the loop moves onto it in place"
        out = (m.stdout or "") + (m.stderr or "")
        if "would be overwritten" not in out:
            return blocked(r, base, stamp, latest, *why_refused(out))
    try:
        done = overlay(ref, target, base_commit, head, now, tv, unmerged)
    except Refused as e:
        return blocked(r, base, stamp, latest, e.cause, e.why)
    after = kit_version()
    rec = {**base, "version": after, "state": "updated", "from": now, "to": after, "updated_at": stamp, "checked_at": stamp}
    kept, replaced = done["kept"], done["replaced"]
    if kept:
        rec["kept"] = kept[:50]
        rec["why"] = f"kept your own version of {plural(len(kept), 'file')}: {listed(kept)}"[:300]
    if replaced:
        rec["restored"] = replaced[:50]
    if done["saved"]:
        rec["saved"] = done["saved"]
    if done["branch"]:
        rec["own_commits_branch"] = done["branch"]
    if done["missed"]:
        rec["why"] = f"updated, but could not put back {plural(len(done['missed']), 'file')} of yours; they are in {done['saved']}/mine"[:300]
    parts = []
    if kept:
        parts.append(f"Your own version of {plural(len(kept), 'file')} stays as you have it: {listed(kept, 8)}. "
                     f"The kit's new version of each is in `{done['saved']}/published/`; to take one, copy it over "
                     f"yours, or put the published file back with `git -C {ROOT} checkout -- <file>`."
                     + (f" The new kit no longer has {listed(done['gone'], 8)}." if done["gone"] else ""))
    if done["put_back"]:
        parts.append(f"The locked part is the same on every kit, so the published version of "
                     f"{listed(done['put_back'], 8)} is in place; your copy is in `{done['saved']}/mine/`.")
    if done["unmerged"]:
        parts.append(f"{listed(done['unmerged'], 8)} had been left half-merged, with conflict markers in it; the "
                     f"published version is in place and the half-merged copy is in `{done['saved']}/mine/`"
                     + (f"; the change you were merging is still in `git -C {ROOT} stash list`." if done["stash"] else "."))
    if done["branch"]:
        parts.append(f"Your own commits are kept on the branch {done['branch']} (`git -C {ROOT} log {done['branch']}`); "
                     "their changes to your files stay in your files.")
    if done["missed"]:
        parts.append(f"These could not be put back where they were, and are in `{done['saved']}/mine/`: "
                     f"{listed(done['missed'], 8)}.")
    if parts:
        note(f"the kit updated itself to {after}, keeping your files",
             f"Kit {after} is in place (from {now}). " + " ".join(parts)
             + " Your own instructions belong in `custom/`, which updates never touch.")
    save_record(rec)
    line = f"kit update: updated {now} -> {after}"
    if kept:
        line += f"; kept your own version of {plural(len(kept), 'file')} ({done['saved']})"
    if replaced:
        line += f"; put back the published {plural(len(replaced), 'file')}"
    return line + "; the loop moves onto it in place"


def run(latest: str, by_hand: bool = False) -> str:
    """Does what the wake (or ./ac's Update) calls for; returns the log's line ("" for none)."""
    r = load_record()
    now = kit_version()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    off = runner_setting("AC_AUTO_UPDATE").strip() in ("0", "off", "no", "false")
    base = {"version": now, "latest": latest or r.get("latest") or "", "auto": not off}

    if off and not by_hand:
        save_record({**base, "state": "off", "checked_at": stamp,
                     **({"noted_for": r["noted_for"]} if r.get("noted_for") else {})})
        return f"kit update: off (AC_AUTO_UPDATE=0); {latest} is out" if newer(latest, now) else ""
    if not newer(latest, now):
        if r.get("state") != "current" or r.get("version") != now:
            keep = {k: r[k] for k in ("from", "to", "updated_at") if k in r}
            if r.get("state") in ("updated", "current") and r.get("to") == now:
                keep.update({k: r[k] for k in CARRIED if k in r})
            save_record({**base, **keep, "state": "current", "checked_at": stamp})
        return ""
    if not is_checkout():
        out = {**base, "state": "blocked", "cause": "not_git", "why": "this copy of the kit is not a git checkout",
               "checked_at": stamp, **({"noted_for": r["noted_for"]} if r.get("noted_for") else {})}
        note_once(out, latest, "not_git", out["why"])
        save_record(out)
        return f"kit update: {latest} is out, but {out['why']}"
    if not take_lock():
        return "kit update: another update of this kit is running"
    try:
        return update(latest, now, r, base, stamp)
    finally:
        drop_lock()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--latest", default="", help="the latest kit version (default: state/sync.json)")
    ap.add_argument("--root", default="", help="the kit to update (default: the one this file is in)")
    ap.add_argument("--by-hand", action="store_true", help="the owner asked for it: update even when set to by hand")
    a = ap.parse_args()
    try:
        if a.root:
            configure(a.root)
        line = run(a.latest or latest_from_sync(), by_hand=a.by_hand)
    except Exception as e:  # never the loop's wake
        line = f"kit update: skipped ({type(e).__name__}: {e})"
    if line:
        print(line, flush=True)  # the loop's log() stamps it


if __name__ == "__main__":
    main()
