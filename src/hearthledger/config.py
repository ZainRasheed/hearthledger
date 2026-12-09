"""Local config (~/.hearthledger/config.local.toml) and keychain secret references.

Secrets are never stored in config: a value like "keychain:hearthledger-mailbox" names a macOS
keychain entry, resolved only at the moment it is needed and never logged or printed.
"""

import copy
import json
from dataclasses import dataclass
import os
import re
import subprocess
import tomllib

# Keychain service names: letters, digits, dot, underscore, dash; must not start like an option.
_SERVICE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

CONFIG_FILE = "config.local.toml"

DEFAULTS = {
    "mailbox": {"host": "imap.gmail.com", "port": 993, "user": "", "folder": "INBOX",
                "password_ref": "keychain:hearthledger-mailbox"},
    "banks": {},
    "schedule": {"daily_at": "09:00"},
    "summarizer": {"batch_size": 25, "ask_below_confidence": 0.6},
    "linker": {"window_days": 60, "max_day_gap": 2, "confirm_at": 0.8, "propose_at": 0.5},
}


class SecretNotFound(Exception):
    """A keychain entry is missing. The message names the service, never a value."""


@dataclass
class Config:
    home: str
    data: dict

    @property
    def db_path(self):
        return os.path.join(self.home, "ledger.db")

    @property
    def statements_dir(self):
        return os.path.join(self.home, "statements")


def default_home():
    return os.environ.get("HEARTHLEDGER_HOME", os.path.expanduser("~/.hearthledger"))


def _merge(base, override):
    out = copy.deepcopy(base)
    for k, v in override.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load(home=None):
    home = home or default_home()
    path = os.path.join(home, CONFIG_FILE)
    data = DEFAULTS
    if os.path.exists(path):
        with open(path, "rb") as f:
            data = _merge(DEFAULTS, tomllib.load(f))
    return Config(home=home, data=copy.deepcopy(data))


def _security(args):
    """Run /usr/bin/security with an argv built by resolve_secret (no shell)."""
    if args[:3] != ["security", "find-generic-password", "-s"] or not _SERVICE.match(args[3]):
        raise ValueError("refusing unexpected keychain command")
    r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", args[3], "-w"],
                       capture_output=True, text=True, timeout=15, shell=False)
    if r.returncode != 0:
        raise SecretNotFound(args[3])
    return r.stdout


def resolve_secret(ref, runner=_security):
    """Resolve 'keychain:<service>' to its value. Anything else is refused."""
    if not isinstance(ref, str) or not ref.startswith("keychain:"):
        raise ValueError("secrets must be referenced as keychain:<service>")
    service = ref[len("keychain:"):]
    if not _SERVICE.match(service):
        raise ValueError("keychain service names may use letters, digits, '.', '_' and '-' only")
    return runner(["security", "find-generic-password", "-s", service, "-w"]).rstrip("\n")


# ------------------------------------------------------------------ editing config.local.toml

_SETTABLE = re.compile(r"^(mailbox\.(host|port|user|folder|password_ref)|banks\.[a-z0-9_]+\.pdf_password_ref|"
                       r"schedule\.daily_at|summarizer\.(batch_size|ask_below_confidence)|"
                       r"linker\.(window_days|max_day_gap|confirm_at|propose_at))$")


def _typed(key, value):
    section, name = key.split(".")[0], key.split(".")[-1]
    default = DEFAULTS.get(section, {}).get(name)
    if isinstance(default, bool):
        raise ValueError(f"{key} can't be set here")
    if isinstance(default, int):
        return int(value)
    if isinstance(default, float):
        return float(value)
    if name.endswith("password_ref"):
        if not value.startswith("keychain:") or not _SERVICE.match(value[len("keychain:"):]):
            raise ValueError(f"{key} must be keychain:<service> (the secret itself never goes in config)")
    return str(value)


def _toml(data, prefix=""):
    lines, tables = [], []
    for k, v in data.items():
        if isinstance(v, dict):
            tables.append((k, v))
        else:
            lines.append(f"{k} = {json.dumps(v)}")
    out = ([f"[{prefix}]"] if prefix and lines else []) + lines
    for k, v in tables:
        sub = _toml(v, f"{prefix}.{k}" if prefix else k)
        if sub:
            out += ([""] if out else []) + sub
    return out


def set_value(home, key, value):
    """Set one known key in config.local.toml (written atomically, mode 600). Comments are not kept."""
    if not _SETTABLE.match(key or ""):
        raise ValueError(f"{key!r} is not a setting that can be changed here")
    typed = _typed(key, value)
    path = os.path.join(home, CONFIG_FILE)
    local = {}
    if os.path.exists(path):
        with open(path, "rb") as f:
            local = tomllib.load(f)
    node = local
    *parents, last = key.split(".")
    for part in parents:
        node = node.setdefault(part, {})
    node[last] = typed
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("# Written by `hearthledger config set`. Secrets never go here: only keychain:<service> names.\n")
        f.write("\n".join(_toml(local)) + "\n")
    os.replace(tmp, path)
    return {key: typed}
