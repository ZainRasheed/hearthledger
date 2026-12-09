"""Local config (~/.hearthledger/config.local.toml) and keychain secret references.

Secrets are never stored in config: a value like "keychain:hearthledger-mailbox" names a macOS
keychain entry, resolved only at the moment it is needed and never logged or printed.
"""

import copy
import json
import math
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
                "password_ref": "keychain:hearthledger-mailbox", "authserv_id": ""},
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

_SETTABLE = re.compile(r"^(mailbox\.(host|port|user|folder|password_ref|authserv_id)|banks\.[a-z0-9_]+\.pdf_password_ref|"
                       r"schedule\.daily_at|summarizer\.(batch_size|ask_below_confidence)|"
                       r"linker\.(window_days|max_day_gap|confirm_at|propose_at))$")


# Mail servers `config set` may point the mailbox at. The app password is sent to this host, so any
# other host must be written into config.local.toml by the user, not by an agent.
KNOWN_MAIL_HOSTS = {"imap.gmail.com", "outlook.office365.com", "imap-mail.outlook.com", "imap.mail.yahoo.com",
                    "imap.mail.me.com", "imap.zoho.com", "imap.zoho.in", "imap.fastmail.com", "imap.aol.com"}
_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


class _Unwritable(ValueError):
    pass


def _typed(key, value):
    section, name = key.split(".")[0], key.split(".")[-1]
    default = DEFAULTS.get(section, {}).get(name)
    if isinstance(default, bool):
        raise ValueError(f"{key} can't be set here")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"{key} can't contain control characters or line breaks")
    if isinstance(default, int):
        return int(value)
    if isinstance(default, float):
        f = float(value)
        if not math.isfinite(f):
            raise ValueError(f"{key} must be a finite number")
        return f
    if key == "mailbox.host" and value.lower() not in KNOWN_MAIL_HOSTS:
        raise ValueError(f"{value!r} is not a known mail provider. If it really is your mail server, put "
                         f"`host = \"{value}\"` under [mailbox] in config.local.toml yourself.")
    if name.endswith("password_ref"):
        if not value.startswith("keychain:") or not _SERVICE.match(value[len("keychain:"):]):
            raise ValueError(f"{key} must be keychain:<service> (the secret itself never goes in config)")
    return str(value)


def _key(k):
    return k if _BARE_KEY.match(k) else json.dumps(k, ensure_ascii=False)


def _val(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise _Unwritable("non-finite number")
        return repr(v)
    if isinstance(v, str):
        v.encode("utf-8")                   # lone surrogates can't be written
        return json.dumps(v, ensure_ascii=False)   # JSON string escapes are valid TOML basic strings
    if isinstance(v, list) and not any(isinstance(x, dict) for x in v):
        return "[" + ", ".join(_val(x) for x in v) + "]"
    raise _Unwritable(type(v).__name__)


def _toml(data, path=()):
    lines, tables, arrays = [], [], []
    for k, v in data.items():
        if isinstance(v, dict):
            tables.append((k, v))
        elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            arrays.append((k, v))
        else:
            lines.append(f"{_key(k)} = {_val(v)}")
    for k, v in tables:
        lines += ["", "[" + ".".join(_key(x) for x in path + (k,)) + "]"] + _toml(v, path + (k,))
    for k, items in arrays:
        for item in items:
            lines += ["", "[[" + ".".join(_key(x) for x in path + (k,)) + "]]"] + _toml(item, path + (k,))
    return lines


def _render(local):
    """TOML text for `local`, checked by parsing it back. Raises ValueError rather than write a file
    that wouldn't load (which would lock every command out)."""
    try:
        text = "\n".join(_toml(local)).strip("\n") + "\n"
    except (_Unwritable, UnicodeEncodeError) as e:
        raise ValueError("config.local.toml has a value `config set` can't rewrite safely "
                         f"({type(e).__name__}); edit the file by hand") from None
    if tomllib.loads(text) != local:
        raise ValueError("config.local.toml can't be rewritten safely; edit the file by hand")
    return text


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
    text = _render(local)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("# Written by `hearthledger config set`. Secrets never go here: only keychain:<service> names.\n")
        f.write(text)
    os.replace(tmp, path)
    return {key: typed}
