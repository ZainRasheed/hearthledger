"""Local config (~/.hearthledger/config.local.toml) and keychain secret references.

Secrets are never stored in config: a value like "keychain:hearthledger-mailbox" names a macOS
keychain entry, resolved only at the moment it is needed and never logged or printed.
"""

import copy
from dataclasses import dataclass
import os
import subprocess
import tomllib

CONFIG_FILE = "config.local.toml"

DEFAULTS = {
    "mailbox": {"host": "imap.gmail.com", "user": "", "password_ref": "keychain:hearthledger-mailbox"},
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
    r = subprocess.run(args, capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        raise SecretNotFound(args[3])
    return r.stdout


def resolve_secret(ref, runner=_security):
    """Resolve 'keychain:<service>' to its value. Anything else is refused."""
    if not isinstance(ref, str) or not ref.startswith("keychain:") or len(ref) <= len("keychain:"):
        raise ValueError("secrets must be referenced as keychain:<service>")
    service = ref[len("keychain:"):]
    return runner(["security", "find-generic-password", "-s", service, "-w"]).rstrip("\n")
