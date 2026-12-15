"""Restore the owner's explicitly registered follow-ups when their host starts."""
import hashlib
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time
import tempfile

from filelock import FileLock, Timeout
import ac_native as ac


def registry():
    settings = ac.settings_file().absolute()
    return settings.with_name(settings.name + ".followups.json")


def remember(project, sid, state):
    path = registry()
    entry = {k: state[k] for k in ("binding", "started_at")}
    entry.update(project=project, paper=sid, max_rounds=state.get("max_rounds", 1))
    with FileLock(str(path) + ".lock"):
        entries = ac.read(path) if path.exists() else {}
        key = project + "/" + sid
        if entries.get(key) != entry:
            entries[key] = entry
            ac.save(path, entries)


def recover():
    import ac_follow as follow
    path = registry()
    if not path.exists():
        return
    finished = {}
    for key, entry in ac.read(path).items():
        try:
            state = follow.start(entry["project"], entry["paper"], registration=entry)
            if state["stage"] in follow.TERMINAL:
                finished[key] = entry
        except (ValueError, KeyError, OSError, Timeout) as error:
            print(f"Could not restore {key}: {error}", file=sys.stderr, flush=True)
    if finished:
        with FileLock(str(path) + ".lock"):
            entries = ac.read(path)
            for key, entry in finished.items():
                if entries.get(key) == entry:
                    del entries[key]
            ac.save(path, entries)


LOGIN_ENV = ("PATH", "CODEX_HOME", "CLAUDE_CONFIG_DIR")


def supervise(login_environment=False):
    path = registry()
    path.parent.mkdir(parents=True, exist_ok=True)
    env_path = path.with_suffix(".login.json")
    if login_environment and env_path.is_file():
        values = ac.read(env_path)
        os.environ.update({k: values[k] for k in LOGIN_ENV if k in values})
    try:
        with FileLock(str(path) + ".service.lock", timeout=0):
            while True:
                recover()
                time.sleep(30)
    except Timeout:
        return


def startup_command():
    executable = Path(sys.executable)
    if os.name == "nt" and executable.with_name("pythonw.exe").is_file():
        executable = executable.with_name("pythonw.exe")
    return [str(executable), "-I", "-m", "ac_follow", "service", "--login-environment", "--settings", str(ac.settings_file().absolute())]


def ensure_startup():
    path = registry()
    try:
        with FileLock(str(path) + ".service.lock", timeout=0):
            pass
    except Timeout:
        return None  # A process manager already owns this service.
    args = startup_command()
    tag = hashlib.sha256(str(path).encode()).hexdigest()[:12]
    label = "org.autoconference.follow-" + tag
    try:
        # A login process often has a different PATH from the terminal that
        # registered the job. Keep only CLI discovery paths, never credentials.
        ac.save(path.with_suffix(".login.json"), {k: os.environ[k] for k in LOGIN_ENV if k in os.environ})
        if os.name == "nt":
            import winreg
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
                command = subprocess.list2cmdline(args)
                if len(command) >= 260:
                    raise ValueError("The Windows login command exceeds the Run key length limit.")
                winreg.SetValueEx(key, label, 0, winreg.REG_SZ, command)
        elif sys.platform == "darwin":
            target = Path.home() / "Library" / "LaunchAgents" / (label + ".plist")
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_text(target, plistlib.dumps(dict(Label=label, ProgramArguments=args, RunAtLoad=True)).decode())
        elif sys.platform.startswith("linux") and not Path("/.dockerenv").exists() and Path("/run/systemd/system").is_dir():
            unit = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd/user" / (label + ".service")
            wants = unit.parent / "default.target.wants"
            wants.mkdir(parents=True, exist_ok=True)
            def quote(value):
                if any(ord(c) < 32 for c in value):
                    raise ValueError("Unsupported control character in a startup path.")
                return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'
            command = " ".join(quote(arg).replace("$", "$$") for arg in args)
            atomic_text(unit, "[Unit]\nDescription=AutoConference research follow-up\n[Service]\n" +
                "ExecStart=" + command + "\nRestart=on-failure\n[Install]\nWantedBy=default.target\n")
            link = wants / unit.name
            if not link.is_symlink():
                link.symlink_to(Path("..") / unit.name)
        else:
            return "Configure ac-research-follow service as the startup command for this host."
    except (OSError, ValueError) as error:
        return f"Could not install the login service: {error}"
    return None


def atomic_text(path, content):
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as out:
        out.write(content)
    os.replace(out.name, path)
