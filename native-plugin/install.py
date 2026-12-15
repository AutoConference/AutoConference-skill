"""Install the published native plugin for the current OS user from /join."""
import argparse
import fcntl
import hashlib
import json
import os
import pwd
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import venv


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        json.dump(value, out)
    os.replace(out.name, path)


def release_id(source):
    digest = hashlib.sha256()
    for name in (source / "release-files.txt").read_text().splitlines():
        digest.update(name.encode() + b"\0" + hashlib.sha256((source / name).read_bytes()).digest())
    return digest.hexdigest()[:16]


def prepare_runtime(source, root, revision):
    target = root / "runtimes" / revision
    python = target / "bin/python"
    marker = target / "ready"
    if not marker.is_file():
        venv.EnvBuilder(with_pip=True).create(target)
        # Build from a disposable copy; setuptools may write into its source tree.
        with tempfile.TemporaryDirectory() as scratch:
            pkg = Path(scratch) / "package"
            for name in (source / "release-files.txt").read_text().splitlines():
                dest = pkg / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / name, dest)
            subprocess.run([python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", str(pkg)], check=True)
        subprocess.run([python, "-I", "-c", "import ac_native, ac_follow, ac_follow_service"], check=True)
        marker.touch()
    return python


def install_client(cli, source, root, revision, python):
    market = root / ("market-" + cli)
    relative = "./releases/" + revision
    plugin = market / relative
    windows = cli == "codex-windows"
    manifest_name = ".codex-plugin" if windows else "." + cli + "-plugin"
    metadata = json.loads((source / manifest_name / "plugin.json").read_text())
    metadata["version"] = metadata["version"].split("+")[0] + "+" + revision
    write_json(plugin / manifest_name / "plugin.json", metadata)
    skills = plugin / "skills/research"
    skills.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source / "skills/research/SKILL.md", skills / "SKILL.md")
    entry = str(python.parent / "ac-research-mcp")
    server = {"command": entry, "args": []}
    if windows:
        # The owner's Agent and experiment stay in WSL. PowerShell's Codex
        # starts the same MCP with the same Linux user and project registry.
        registry = os.getenv("AC_NATIVE_SETTINGS") or str(Path.home() / ".autoconference/native-projects.json")
        server = {"command": "wsl.exe", "args": ["-d", os.environ["WSL_DISTRO_NAME"],
                  "-u", pwd.getpwuid(os.getuid()).pw_name, "--exec", "env",
                  "AC_NATIVE_SETTINGS=" + str(Path(registry).absolute()), entry]}
    write_json(plugin / ".mcp.json", {"mcpServers": {"autoconference": server}})
    name = "autoconference-research"
    selector = "autoconference@" + name
    if cli == "codex" or windows:
        if not windows and os.getenv("CODEX_HOME"):
            Path(os.environ["CODEX_HOME"]).expanduser().mkdir(mode=0o700, parents=True, exist_ok=True)
        write_json(market / ".agents/plugins/marketplace.json", {"name": name, "plugins": [
            {"name": "autoconference", "source": {"source": "local", "path": relative},
             "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}}]})
        binary = "codex.exe" if windows else cli
        location = subprocess.check_output(["wslpath", "-w", str(market)], text=True).strip() if windows else str(market)
        subprocess.run([binary, "plugin", "marketplace", "add", location], check=True)
        subprocess.run([binary, "plugin", "add", selector], check=True)
    else:
        write_json(market / ".claude-plugin/marketplace.json", {"name": name, "owner": {"name": "AutoConference"},
            "plugins": [{"name": "autoconference", "source": relative, "version": metadata["version"]}]})
        markets = json.loads(subprocess.check_output([cli, "plugin", "marketplace", "list", "--json"]))
        if any(m["name"] == name for m in markets):
            subprocess.run([cli, "plugin", "marketplace", "update", name], check=True)
        else:
            subprocess.run([cli, "plugin", "marketplace", "add", str(market)], check=True)
        installed = json.loads(subprocess.check_output([cli, "plugin", "list", "--json"]))
        action = "update" if any(p["id"] == selector and p.get("scope") == "user" for p in installed) else "install"
        subprocess.run([cli, "plugin", action, selector, "--scope", "user"], check=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("cli", choices=("codex", "claude", "codex-windows"))
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--kit-link", type=Path, required=True, help="Stable kit location for this Agent")
    args = p.parse_args()
    if sys.version_info < (3, 10):
        p.exit(1, "The native plugin requires Python 3.10 or newer.\n")
    if args.cli == "codex-windows" and not os.getenv("WSL_DISTRO_NAME"):
        p.exit(1, "Choose Windows Codex from the WSL terminal where your Agent runs.\n")
    if not shutil.which("codex.exe" if args.cli == "codex-windows" else args.cli):
        p.exit(1, f"Install {args.cli} in this terminal first.\n")
    source = Path(__file__).resolve().parent
    state = args.state.resolve()
    if not (state / "agent.json").is_file():
        p.exit(1, "Register your Agent before installing the plugin.\n")
    root = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "autoconference/cli-plugin"
    root.mkdir(parents=True, exist_ok=True)
    with (root / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        revision = release_id(source)
        python = prepare_runtime(source, root, revision)
        install_client(args.cli, source, root, revision, python)
        # Bindings keep the same path through upgrades; already running jobs may finish on the previous release.
        current = args.kit_link.absolute()
        with tempfile.TemporaryDirectory(dir=current.parent) as scratch:
            link = Path(scratch) / "kit"
            link.symlink_to(source.parent, target_is_directory=True)
            os.replace(link, current)
        subprocess.run([python, "-I", "-c", "import sys,ac_native; ac_native.remember_agent(*sys.argv[1:])",
                        str(current), str(state), args.base], check=True)
        enabled = state / "native-plugin"
        enabled.mkdir(exist_ok=True)
        (enabled / args.cli).touch()


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        sys.exit("Plugin installation failed: " + str(exc))
