#!/usr/bin/env python3
"""
install.py — one-shot installer for local-mail-mcp.

Sets up the whole thing without hand-editing any config files:

    venv      create ./.venv and install the `mcp` package
    relay     configure macOS Postfix to relay through your SMTP provider
              (ProtonMail by default) and send a test message   [uses sudo]
    register  merge a `local-mail` entry into Claude Desktop's config JSON
    all       venv + relay + register   (the one-shot; this is the default)

Run it as your NORMAL user — NOT with sudo. The `relay` step elevates only the
individual Postfix commands via sudo, so you'll be prompted for your password
at that point. Running the whole script as root would put the venv and Claude
config in root's home, which is wrong.

Secrets: the SMTP token is taken from the PROTONMAIL_SMTP_TOKEN environment
variable, or prompted for with no echo. It is never passed on the command line
(so it can't leak via your shell history or the process list).

No third-party dependencies — standard library only.

Examples:
    python3 install.py all --from claudeapp@yourdomain --to you@personal.com
    python3 install.py relay --from claudeapp@yourdomain --to you@personal.com --dry-run
    python3 install.py register --from claudeapp@yourdomain --to you@personal.com
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

IS_WINDOWS = platform.system() == "Windows"
HERE = Path(__file__).resolve().parent
SERVER = HERE / "local_mail_mcp.py"
VENV = HERE / ".venv"
VENV_PY = VENV / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
VENV_PIP = VENV / ("Scripts/pip.exe" if IS_WINDOWS else "bin/pip")
SASL_PASSWD = "/etc/postfix/sasl_passwd"


def _run(cmd, **kw):
    """Run a command, echoing it first. Raises on non-zero exit."""
    print("  $ " + " ".join(cmd))
    return subprocess.run(cmd, check=True, **kw)


def _timestamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def default_config_path() -> Path:
    home = Path.home()
    system = platform.system()
    if system == "Darwin":
        return home / "Library/Application Support/Claude/claude_desktop_config.json"
    if system == "Windows":
        base = os.environ.get("APPDATA", str(home / "AppData/Roaming"))
        return Path(base) / "Claude/claude_desktop_config.json"
    return home / ".config/Claude/claude_desktop_config.json"


# --------------------------------------------------------------------------- #
# Steps
# --------------------------------------------------------------------------- #
MIN_PY = (3, 10)  # the `mcp` package requires Python >= 3.10


def _venv_python_ok() -> bool:
    """True if an existing venv's interpreter is present and >= MIN_PY."""
    if not VENV_PY.exists():
        return False
    probe = subprocess.run(
        [str(VENV_PY), "-c", "import sys; print('%d %d' % sys.version_info[:2])"],
        capture_output=True, text=True,
    )
    if probe.returncode != 0:
        return False
    try:
        return tuple(int(x) for x in probe.stdout.split()) >= MIN_PY
    except ValueError:
        return False


def step_venv(args) -> None:
    if sys.version_info < MIN_PY:
        sys.exit(
            f"This installer needs Python {MIN_PY[0]}.{MIN_PY[1]} or newer (the `mcp` "
            f"package requires it), but you launched it with Python "
            f"{sys.version_info[0]}.{sys.version_info[1]}.\n"
            "macOS's built-in `python3` (Command Line Tools) is 3.9 — too old. Install a "
            "newer Python, e.g. `brew install python`, then re-run this script with it:\n"
            "    python3.12 install.py all --from ... --to ..."
        )
    if args.dry_run:
        print(f"[dry-run] would create venv at {VENV} (Python "
              f"{sys.version_info[0]}.{sys.version_info[1]}) and install `mcp`")
        return
    # If a previous run left a venv built with an incompatible Python, rebuild it.
    if VENV.exists() and not _venv_python_ok():
        print(f"  existing venv at {VENV} is missing its interpreter or too old; recreating")
        shutil.rmtree(VENV)
    if not VENV.exists():
        _run([sys.executable, "-m", "venv", str(VENV)])
    else:
        print(f"  reusing existing venv: {VENV}")
    # PIP_USER=0 sidesteps a global `user = true` pip config, which is illegal
    # inside a venv and otherwise aborts the install. Upgrade pip first so it can
    # read modern wheel metadata.
    env = dict(os.environ, PIP_USER="0")
    _run([str(VENV_PIP), "install", "--upgrade", "pip"], env=env)
    _run([str(VENV_PIP), "install", "--upgrade", "mcp"], env=env)
    _run([str(VENV_PY), "-c", "import mcp, pydantic; print('  deps OK')"])


def step_relay(args) -> None:
    if platform.system() != "Darwin" and not args.dry_run:
        print("relay: this step targets macOS Postfix; skipping on this OS.", file=sys.stderr)
        return
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        sys.exit("Do not run as root. Run as your normal user; the script sudo's the "
                 "Postfix commands itself.")
    if not args.dry_run:
        for tool in ("postconf", "postfix", "postmap", "sendmail"):
            if shutil.which(tool) is None:
                sys.exit(f"relay: '{tool}' not found. Is Postfix installed/enabled? "
                         "(macOS ships it, disabled by default.)")

    host, port = args.smtp_host, str(args.smtp_port)
    settings = [
        f"relayhost = [{host}]:{port}",
        "smtp_sasl_auth_enable = yes",
        "smtp_sasl_security_options = noanonymous",
        f"smtp_sasl_password_maps = hash:{SASL_PASSWD}",
        "smtp_tls_security_level = encrypt",
    ]
    if Path("/etc/ssl/cert.pem").exists() or args.dry_run:
        settings.append("smtp_tls_CAfile = /etc/ssl/cert.pem")

    if args.dry_run:
        print("[dry-run] relay would run:")
        for s in settings:
            print(f"    sudo postconf -e {s!r}")
        print(f"    (back up {SASL_PASSWD} if it exists)")
        print(f"    echo '[{host}]:{port} {args.from_addr}:<TOKEN>' | sudo tee {SASL_PASSWD}")
        print(f"    sudo postmap {SASL_PASSWD}")
        print(f"    sudo chmod 600 {SASL_PASSWD} {SASL_PASSWD}.db")
        print("    sudo postfix reload   (or start)")
        print(f"    send test message  From: {args.from_addr}  To: {args.to_addr}")
        return

    token = os.environ.get("PROTONMAIL_SMTP_TOKEN")
    if not token:
        token = getpass.getpass("SMTP token (input hidden): ").strip()
    if not token:
        sys.exit("relay: no SMTP token provided.")
    if not args.to_addr:
        sys.exit("relay: --to is required (a recipient for the test message).")

    for s in settings:
        _run(["sudo", "postconf", "-e", s])

    if Path(SASL_PASSWD).exists():
        backup = f"{SASL_PASSWD}.bak-{_timestamp()}"
        _run(["sudo", "cp", SASL_PASSWD, backup])
        print(f"  backed up existing credentials -> {backup}")

    sasl_line = f"[{host}]:{port} {args.from_addr}:{token}\n".encode()
    print(f"  $ sudo tee {SASL_PASSWD}   (credential line; token not shown)")
    subprocess.run(["sudo", "tee", SASL_PASSWD], input=sasl_line,
                   stdout=subprocess.DEVNULL, check=True)

    _run(["sudo", "postmap", SASL_PASSWD])
    _run(["sudo", "chmod", "600", SASL_PASSWD, f"{SASL_PASSWD}.db"])

    running = subprocess.run(["sudo", "postfix", "status"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    _run(["sudo", "postfix", "reload" if running else "start"])

    msg = (f"From: {args.from_addr}\nTo: {args.to_addr}\n"
           f"Subject: Postfix relay test\n\n"
           f"Test message sent via the Postfix -> {host} SMTP relay.\n").encode()
    _run(["sendmail", "-f", args.from_addr, "-t"], input=msg)
    print(f"  test message queued to {args.to_addr}. Confirm it arrives before relying on it.")


def step_register(args) -> None:
    if not SERVER.exists():
        sys.exit(f"register: server script not found at {SERVER}")
    if not args.dry_run and not VENV_PY.exists():
        print(f"  warning: interpreter not found at {VENV_PY}; run the `venv` step first "
              "(or `all`).", file=sys.stderr)

    config_path = Path(args.config) if args.config else default_config_path()

    data: dict = {}
    if config_path.exists() and config_path.stat().st_size > 0:
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            sys.exit(f"register: {config_path} exists but is not valid JSON ({e}). "
                     "Fix or move it and re-run; refusing to overwrite a file I can't parse.")
    if not isinstance(data, dict):
        sys.exit("register: top-level JSON is not an object; aborting.")
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        sys.exit("register: 'mcpServers' exists but is not an object; aborting.")

    env = {"LOCAL_MAIL_FROM": args.from_addr}
    if args.to_addr:
        env["LOCAL_MAIL_DEFAULT_TO"] = args.to_addr
    action = "Update" if args.name in servers else "Add"
    servers[args.name] = {"command": str(VENV_PY), "args": [str(SERVER)], "env": env}

    rendered = json.dumps(data, indent=2) + "\n"
    if args.dry_run:
        print(f"[dry-run] register would {action.lower()} '{args.name}' in {config_path}:\n")
        print(rendered)
        return

    config_path.parent.mkdir(parents=True, exist_ok=True)
    if config_path.exists() and config_path.stat().st_size > 0:
        backup = config_path.with_name(config_path.name + f".bak-{_timestamp()}")
        shutil.copy2(config_path, backup)
        print(f"  backed up existing config -> {backup}")
    config_path.write_text(rendered, encoding="utf-8")
    print(f"  {action}ed '{args.name}' in {config_path}")


def step_all(args) -> None:
    print("== venv ==")
    step_venv(args)
    print("== relay ==")
    step_relay(args)
    print("== register ==")
    step_register(args)
    print("\nDone. Now fully quit Claude (Cmd-Q on macOS) and reopen it so it loads "
          "the connector.")


STEPS = {"all": step_all, "venv": step_venv, "relay": step_relay, "register": step_register}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="One-shot installer for local-mail-mcp.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("command", nargs="?", default="all", choices=list(STEPS),
                    help="which step to run (default: all)")
    ap.add_argument("--from", dest="from_addr", default=None,
                    help="sender address: SMTP username AND LOCAL_MAIL_FROM")
    ap.add_argument("--to", dest="to_addr", default=None,
                    help="recipient: relay test target AND LOCAL_MAIL_DEFAULT_TO")
    ap.add_argument("--name", default="local-mail", help="key under mcpServers")
    ap.add_argument("--smtp-host", default="smtp.protonmail.ch")
    ap.add_argument("--smtp-port", default=587, type=int)
    ap.add_argument("--config", default=None, help="path to claude_desktop_config.json")
    ap.add_argument("--dry-run", action="store_true",
                    help="show what each step would do without changing anything")
    args = ap.parse_args(argv)

    interactive = sys.stdin.isatty()
    needs_from = args.command in ("all", "relay", "register")
    if needs_from and not args.from_addr and interactive:
        args.from_addr = input(
            "Sender address (the custom-domain address tied to your SMTP token): "
        ).strip()
    if needs_from and not args.from_addr:
        ap.error("--from is required for this command")

    wants_to = args.command in ("all", "relay", "register")
    if wants_to and args.to_addr is None and interactive:
        args.to_addr = input("Recipient address (where mail should go): ").strip() or None

    STEPS[args.command](args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
