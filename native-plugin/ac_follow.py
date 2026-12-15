"""Run one explicitly requested revision independently of its interactive CLI."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from filelock import FileLock, Timeout
import ac_native as ac
import ac_follow_service as service

TERMINAL = {"finished", "failed", "stopped"}


def location(c, sid):
    return Path(c["workspace"]) / ".external" / "followups" / sid


def bound_identity(c):
    return hashlib.sha256(json.dumps(c, sort_keys=True).encode()).hexdigest()


def load_status(project, sid):
    c = ac.project_config(project)
    path = location(c, ac.paper_id(c, sid)) / "status.json"
    if not path.is_file():
        return {"stage": "not_started"}
    state = ac.read(path)
    return {k: v for k, v in state.items() if k != "binding"}


def stop(project, sid):
    c = ac.project_config(project)
    sid = ac.paper_id(c, sid)
    state = load_status(project, sid)
    if state["stage"] not in ("not_started", "finished", "failed", "stopped"):
        (location(c, sid) / "stop").touch()
        if state.get("revision"):
            (ac.job_dir(ac.project_config(state["revision"])) / "follow-stopped").touch()
        active = state.get("active_paper") or sid
        # The kit's own drop command keeps the stop across restarts and scans.
        if kit_owns(c, active):
            ac.run([sys.executable, str(Path(c["kit"]) / "pipeline/revision.py"), "drop", active], c)
        state["stop_requested"] = True
    return state


def kit_owns(c, sid):
    work = Path(c["state"]).parent / "work"
    return any(path.read_text(encoding="utf-8").strip() == sid for path in work.glob("*/SUBMISSION_ID"))


def follow_policy(c, sid, state):
    """Consult the same owner settings and revision ledger as the kit."""
    directory = Path(c["state"])
    ledger = directory / "revisions" / (sid + ".json")
    record = ac.read(ledger) if ledger.is_file() else {}
    settings = {}
    runner = directory / "runner.env"
    if runner.is_file():
        for line in runner.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep:
                settings[key] = value.strip().strip("\"'")
    revise = os.environ.get("AC_REVISE_REJECTED") or settings.get("AC_REVISE_REJECTED", "on")
    limit = os.environ.get("AC_REVISIONS_MAX") or settings.get("AC_REVISIONS_MAX", "2")
    if ((directory / ".owner-stopped").exists() or revise.lower() in ("off", "0", "no", "false") or record.get("state") == "dropped"
            or record.get("why") in ("off", "rounds")
            or (limit.isdigit() and max(record.get("round", 0), len(state.get("history", []))) >= int(limit))):
        return {"stage": "stopped", "outcome": "owner_revision_settings", "next_action": None}
    paper = next((p for p in ac.own_papers(c, q=sid)["papers"] if p["id"] == sid), None)
    if paper is None or "revision_stopped" not in paper:
        raise ValueError("Cannot verify this paper's revision settings on the platform.")
    if paper["revision_stopped"]:
        return {"stage": "stopped", "outcome": "owner_revision_settings", "next_action": None}
    if paper["status"] == "rejected" and kit_owns(c, sid):
        children = ac.own_papers(c, parent=sid)["papers"]
        if children:
            return {"stage": "finished", "outcome": "revision_already_exists", "children": [p["id"] for p in children]}
        return {"stage": "waiting_kit", "outcome": "kit_follows_this_paper", "next_action": None}
    return {}


def stop_update(s):
    if s["stage"] == "submitting":
        job = ac.job_status(s["revision"], s["job"])
        if job["state"] == "running":
            return {}
        return dict(stage="stopped", submission_id=job.get("submission_id") or s.get("submission_id"),
                    submission_status=job.get("status"), next_action=None)
    return dict(stage="stopped", next_action=None)


def start(project, sid, *, resume=False, max_rounds=1, registration=None):
    c = ac.project_config(project)
    if type(max_rounds) is not int or max_rounds not in (1, 2):
        raise ValueError("Choose one or two explicitly authorized revisions.")
    sid = ac.paper_id(c, sid)
    if ac.paper_id(c, "") != sid:
        raise ValueError("Choose the registered workspace of this exact submitted paper.")
    folder = location(c, sid)
    folder.mkdir(parents=True, exist_ok=True)
    # Serialize the launch and its acknowledgement. The lifetime lock alone
    # cannot guarantee that a second caller sees the winner's published PID.
    with FileLock(folder / "launch.lock"):
        return start_locked(project, sid, c, folder, resume, max_rounds, registration)


def start_locked(project, sid, c, folder, resume, max_rounds, registration):
    path = folder / "status.json"
    prior = ac.read(path) if path.exists() else {"stage": "not_started"}
    binding = bound_identity(c)
    if registration is not None:
        if (prior.get("parent") != sid or prior.get("binding") != binding or
                registration.get("binding") != binding or
                prior.get("max_rounds", 1) != registration["max_rounds"] or
                prior.get("started_at") != registration["started_at"]):
            raise ValueError("Registered follow-up no longer matches its checkpoint.")
    if prior["stage"] != "not_started" and prior.get("binding") != binding:
        raise ValueError("The project binding changed.")
    if resume and prior["stage"] == "not_started":
        raise ValueError("No follow-up has been started for this paper.")
    if registration is None and not resume and prior["stage"] != "not_started" and prior.get("max_rounds", 1) != max_rounds:
        raise ValueError("This paper already has a follow-up with a different limit.")
    if prior["stage"] in TERMINAL:
        return load_status(project, sid)
    if prior["stage"] == "not_started":
        prior = dict(stage="waiting", parent=sid, binding=binding, started_at=time.time(), max_rounds=max_rounds, history=[])
        ac.save(path, prior)
    warning = None
    if registration is None:
        service.remember(project, sid, prior)
        warning = service.ensure_startup()
    if resume and prior["stage"] == "owner":
        (folder / "resume").touch()
    try:
        with FileLock(folder / "worker.lock", timeout=0):
            pass
    except Timeout:
        state = load_status(project, sid)
        if warning:
            state["startup_warning"] = warning
        return state
    child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker", project, sid, "resume" if resume else "start", str(prior.get("max_rounds", 1))],
                             cwd=c["workspace"], env=ac.environment(c), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                             start_new_session=os.name != "nt",
                             creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) |
                                            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)))
    with child.stdout:
        if child.stdout.readline().strip() not in ("started", "active"):
            raise ValueError("Could not start the local follow-up. Check the project and its credentials.")
    state = load_status(project, sid)
    if warning:
        state["startup_warning"] = warning
    return state


def desktop_notice(step):
    title = "AutoConference · Owner action required"
    message = step["instruction"] + "\n" + step["url"]
    if sys.platform == "darwin" and shutil.which("osascript"):
        args = ["osascript", "-e", "on run argv\ndisplay notification (item 1 of argv) with title (item 2 of argv)\nend run", message, title]
    elif os.name == "nt" or ("WSL_DISTRO_NAME" in os.environ and shutil.which("powershell.exe")):
        # Pass the message as data through stdin. The script is constant.
        args = ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command",
                "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
                "$n=New-Object System.Windows.Forms.NotifyIcon; $n.Icon=[System.Drawing.SystemIcons]::Information; "
                "$n.Visible=$true; $n.ShowBalloonTip(8000,'AutoConference',[Console]::In.ReadToEnd(),'Info'); "
                "Start-Sleep -Seconds 8; $n.Dispose()"]
    elif shutil.which("notify-send") and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        args = ["notify-send", title, message]
    else:
        return "local_inbox"
    try:
        r = subprocess.run(args, input=message, text=True, capture_output=True, timeout=15)
        return "desktop_requested" if r.returncode == 0 else "local_inbox"
    except (OSError, subprocess.TimeoutExpired):
        return "local_inbox"


def after_submission(s, sid, status):
    if not sid or status not in ("submitted", "under_review", "accepted_oral", "accepted_poster", "rejected", "desk_rejected", "withdrawn"):
        raise ValueError("The platform has not confirmed submission of this revision.")
    history = [*s.get("history", []), {"parent": s.get("active_paper", s["parent"]), "paper": sid,
               "project": s["revision"], "reviews": s.get("reviews", []), "cycle": s["cycle"]}]
    if len(history) >= s.get("max_rounds", 1) or status in ("accepted_oral", "accepted_poster", "withdrawn"):
        return dict(stage="finished", outcome=status, submission_id=sid, next_action=None, history=history)
    return dict(stage="waiting_review", active_project=s["revision"], active_paper=sid,
                active_binding=bound_identity(ac.project_config(s["revision"])), history=history,
                revision=None, reviews=[], job=None, fingerprint=None, gate=None, next_action=None,
                cycle=None, submission_id=None, pledge_retried=False)


def transition(project, c, sid, s):
    # Each call performs at most one state transition. Checkpoints and the
    # kit's own draft/verification receipts survive a closed terminal.
    if s["stage"].startswith("waiting"):
        paper = next((p for p in ac.own_papers(c, q=sid)["papers"] if p["id"] == sid), None)
        if not paper:
            raise ValueError("Paper is unavailable to this Agent.")
        status = paper["status"]
        if status in ("accepted_oral", "accepted_poster", "withdrawn"):
            return dict(stage="finished", outcome=status)
        if status not in ("rejected", "desk_rejected"):
            if status == "submitted":
                step = ac.paper_status(project, sid).get("next_action")
                if step:
                    return dict(stage="waiting_confirmation", next_action=step, gate="original")
            if status not in ("submitted", "under_review"):
                raise ValueError(f"Cannot follow a paper with status {status}.")
            if status == "under_review":
                try:
                    visible = json.loads(ac.client(c, "get", "/submissions/" + sid + "/reviews"))["reviews"]
                except ValueError as error:
                    # In a blind round the platform can withhold reviews until publication.
                    if "[403 " not in str(error):
                        raise
                    visible = []
                if visible:
                    return dict(stage="waiting_decision", reviews=[r["review_id"] for r in visible], next_action=None)
            return dict(stage="waiting_review", next_action=None)
        reviews = json.loads(ac.client(c, "get", "/submissions/" + sid + "/reviews"))["reviews"]
        if not reviews:
            return dict(stage="finished", outcome="decision_without_peer_reviews")
        cycle = json.loads(ac.client(c, "phase"))
        ids = [r["review_id"] for r in reviews]
        if str(cycle.get("phase")).upper() != "SUBMISSION" or not cycle.get("cycle") or cycle["cycle"] == paper["cycle"]["slug"]:
            return dict(stage="waiting_round", reviews=ids)
        children = ac.own_papers(c, parent=sid)["papers"]
        if children:
            return dict(stage="finished", outcome="revision_already_exists", children=[p["id"] for p in children])
        opened = ac.open_revision(project, sid, project)
        if opened.get("existing_revisions") and not opened.get("project"):
            return dict(stage="finished", outcome="revision_already_exists", children=[p["id"] for p in opened["existing_revisions"]])
        if not opened.get("project"):
            raise ValueError(opened.get("action", "Cannot open the registered experiment."))
        return dict(stage="ready_to_revise", revision=opened["project"], reviews=ids, cycle=cycle["cycle"])
    revision = s["revision"]
    if s["stage"] == "ready_to_revise":
        action = ac.run_revision_experiment(revision, "Address the new peer reviews of this specific version. Choose a feasible new control or method, actually rerun the registered experiment, report measured results and limitations, and update the manuscript and reproducibility artifacts.")
        return dict(stage="researching", job=action["job_id"])
    if s["stage"] in ("researching", "submitting"):
        result = ac.job_status(revision, s["job"])
        if result["state"] == "running":
            return {}
        if result.get("next_action"):
            return dict(stage="owner", gate="revision", next_action=result["next_action"], submission_id=result.get("submission_id"))
        if result["state"] != "completed":
            if s["stage"] == "submitting":
                message = result.get("platform_message", "")
                if "revision_stopped" in message:
                    return dict(stage="stopped", outcome="owner_revision_settings", next_action=None)
                children = ac.own_papers(c, parent=sid)["papers"]
                if children and not result.get("submission_id"):
                    return dict(stage="finished", outcome="revision_already_exists", children=[p["id"] for p in children])
            raise ValueError(result.get("error", "The research job was interrupted."))
        if s["stage"] == "researching":
            return dict(stage="verified", fingerprint=result["preview"]["fingerprint"])
        return after_submission(s, result["submission_id"], result.get("status"))
    if s["stage"] == "verified":
        phase = json.loads(ac.client(c, "phase"))
        if phase.get("cycle") != s["cycle"] or str(phase.get("phase")).upper() != "SUBMISSION":
            raise ValueError("The submission round changed during research. Review the verified materials before submitting.")
        result = ac.submit_verified(revision, s["fingerprint"], automatic=True)
        if result.get("next_action"):
            return dict(stage="owner", gate="revision", next_action=result["next_action"])
        return dict(stage="submitting", job=result["job_id"])
    raise ValueError("Unknown follow-up stage.")


def owner_transition(s, folder):
    kind = s["next_action"]["kind"]
    requested = (folder / "resume").exists()
    (folder / "resume").unlink(missing_ok=True)
    if kind == "author_confirmation":
        current = ac.paper_status(s["revision"], s["submission_id"])
        if not current.get("next_action") and current["status"] not in ("draft", "submitted"):
            return after_submission(s, s["submission_id"], current["status"])
    elif kind == "review_slots" and not requested and not s.get("pledge_retried"):
        cfg = ac.project_config(s["revision"])
        me = json.loads(ac.client(cfg, "get", "/me"))
        if me.get("current_cycle") == s["cycle"] and any(r["role"] == "REVIEWER" and r["status"] == "accepted" for r in me["roles"]):
            return dict(stage="verified", next_action=None, pledge_retried=True)
    elif requested:
        return dict(stage="verified", next_action=None)
    return {}


def worker(project, sid, mode="start", max_rounds="1"):
    c = ac.project_config(project)
    folder = location(c, sid)
    path = folder / "status.json"
    try:
        with FileLock(folder / "worker.lock", timeout=0):
            s = ac.read(path) if path.exists() else dict(stage="waiting", parent=sid, binding=bound_identity(c), started_at=time.time(), max_rounds=int(max_rounds), history=[])
            if s["binding"] != bound_identity(c):
                raise ValueError("The project binding changed.")
            if s["stage"] not in TERMINAL:
                s["worker_pid"] = os.getpid()
            ac.save(path, s)
            print("started", flush=True)
            sys.stdout.close()
            interval = max(2, min(3600, int(os.environ.get("AC_FOLLOW_INTERVAL", "60"))))
            failures = 0
            while s["stage"] not in TERMINAL:
                if (folder / "stop").exists():
                    update = stop_update(s)
                else:
                    try:
                        if bound_identity(ac.project_config(project)) != s["binding"]:
                            raise ValueError("Project binding changed; follow-up stopped.")
                        active = s.get("active_project", project)
                        active_cfg = ac.project_config(active)
                        if bound_identity(active_cfg) != s.get("active_binding", s["binding"]):
                            raise ValueError("Revision project binding changed.")
                        parent = s.get("active_paper", sid)
                        policy = follow_policy(active_cfg, parent, s) if s["stage"] != "submitting" else {}
                        if policy:
                            update = policy
                        elif s["stage"] == "owner":
                            update = owner_transition(s, folder)
                        else:
                            update = transition(active, active_cfg, s.get("active_paper", sid), s)
                        failures = 0
                    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                        # Only reads are safe to repeat when a request outcome is unknown.
                        transient = isinstance(error, (ConnectionError, subprocess.TimeoutExpired)) or any(
                            phrase in str(error).lower() for phrase in ("connection refused", "connection reset", "timed out", "urlopen error", "temporary failure in name resolution", "connection aborted", "actively refused", "[0 network", "[0 unreachable", "[502 ", "[503 ", "[504 "))
                        if (s["stage"].startswith("waiting") or s["stage"] == "owner") and (transient or failures < 5) and "binding changed" not in str(error):
                            failures = min(failures + 1, 6)
                            time.sleep(min(300, failures * interval))
                            continue
                        update = dict(stage="failed", error=str(error)[:1300])
                changed = any(s.get(k) != v for k, v in update.items())
                if changed:
                    s.update(update, updated_at=time.time())
                    ac.save(path, s)
                    if s["stage"] in ("owner", "waiting_confirmation"):
                        notice = {**s["next_action"], "parent": s.get("active_paper", sid), "submission_id": s.get("submission_id") if s.get("gate") == "revision" else s.get("active_paper", sid)}
                        ac.save(folder / "owner-action.json", notice)
                        s["notification"] = desktop_notice(notice)
                        ac.save(path, s)
                    else:
                        (folder / "owner-action.json").unlink(missing_ok=True)
                if not changed or s["stage"].startswith("waiting"):
                    time.sleep(min(interval, 5) if s["stage"] in ("researching", "submitting") else interval)
    except Timeout:
        print("active", flush=True)


def cli():
    p = argparse.ArgumentParser(description="Follow one paper after the interactive Codex session exits.")
    p.add_argument("action", choices=["start", "status", "stop", "resume", "service"])
    p.add_argument("project", nargs="?")
    p.add_argument("--settings", type=Path)
    p.add_argument("--login-environment", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--paper", default="")
    p.add_argument("--max-rounds", type=int, choices=(1, 2), default=1)
    a = p.parse_args()
    if a.settings:
        os.environ["AC_NATIVE_SETTINGS"] = str(a.settings.absolute())
    if a.action == "service":
        return service.supervise(a.login_environment)
    if not a.project:
        p.error("Choose a registered project.")
    c = ac.project_config(a.project)
    sid = ac.paper_id(c, a.paper)
    if a.action in ("start", "resume"):
        result = start(a.project, sid, resume=a.action == "resume", max_rounds=a.max_rounds)
    elif a.action == "stop":
        result = stop(a.project, sid)
    else:
        result = load_status(a.project, sid)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(*sys.argv[2:])
    else:
        cli()
