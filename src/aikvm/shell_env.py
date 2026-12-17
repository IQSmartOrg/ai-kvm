"""The input device's address and API password in ~/.zshrc, for the MCP server and CLI.

The variable names say PI for history; they hold the settings of any hid-bridge
device (pi-http, http-bridge, serial-bridge).

`aikvm setup` (or `aikvm setup password`) writes one marked block, replaced on
each run and never duplicated:

    # >>> ai-kvm >>>
    export AIKVM_PI_URL='http://aikvm.local:8080'
    export AIKVM_PI_PASSWORD='...'
    # <<< ai-kvm <<<

and makes the file readable only by you (chmod 600), since it holds a password.

`aikvm serve` reads the block when the variables aren't in its environment (for
example when Claude Code was started from the Dock). It parses the block; it
never runs the shell file.
"""

import os
import re
import shlex

from aikvm.config import url_for_host  # noqa: F401  (re-exported)

BEGIN, END = "# >>> ai-kvm >>>", "# <<< ai-kvm <<<"
MIN_PASSWORD = 12
VARS = ("AIKVM_PI_URL", "AIKVM_PI_PASSWORD")


def default_rc():
    return os.path.expanduser("~/.zshrc")


def password_problem(password):
    """Why this API password can't be used, or None if it's fine.

    It travels in an HTTP header, which Python encodes as latin-1, and both ends
    strip surrounding whitespace. So: printable ASCII only, no spaces at the ends.
    """
    if len(password) < MIN_PASSWORD:
        return f"at least {MIN_PASSWORD} characters"
    if any(not " " <= c <= "~" for c in password):
        return (
            "only printable ASCII characters (letters, digits, punctuation, "
            "spaces): no accents, emoji, tabs or line breaks"
        )
    if password != password.strip(" "):
        return "no spaces at the start or end"
    return None


def validate_password(password):
    problem = password_problem(password)
    if problem:
        raise ValueError(f"API password: {problem}")
    return password


def shell_quote(value):
    """Single-quote for sh/zsh: safe for any characters, including quotes and $."""
    return "'" + value.replace("'", "'\\''") + "'"


def render_block(url, password):
    """url may be None (e.g. a serial device): then only the password is written."""
    url_line = f"export AIKVM_PI_URL={shell_quote(url)}\n" if url else ""
    return f"{BEGIN}\n{url_line}export AIKVM_PI_PASSWORD={shell_quote(password)}\n{END}\n"


_BLOCK = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", re.S)


def _read(rc):
    try:
        with open(rc or default_rc()) as f:
            return f.read()
    except FileNotFoundError:
        return ""


def has_block(rc=None):
    return bool(_BLOCK.search(_read(rc)))


def read_block(rc=None):
    """The variables in the ai-kvm block, parsed (never executed). {} if none."""
    m = _BLOCK.search(_read(rc))
    if not m:
        return {}
    found = {}
    for line in m.group(0).splitlines():
        mm = re.fullmatch(r"\s*export\s+(AIKVM_PI_URL|AIKVM_PI_PASSWORD)=(.*)", line)
        if not mm:
            continue
        try:
            words = shlex.split(mm.group(2), comments=False, posix=True)
        except ValueError:
            continue
        if len(words) == 1:
            found[mm.group(1)] = words[0]
    return found


def get(name, rc=None):
    """A variable from the environment, else from the ai-kvm block, else None."""
    return os.environ.get(name) or read_block(rc).get(name) or None


def load_into_environ(rc=None):
    """Fill AIKVM_PI_URL / AIKVM_PI_PASSWORD from the block where the environment
    lacks them. Returns the names that were filled."""
    block = read_block(rc)
    filled = []
    for name in VARS:
        if not os.environ.get(name) and block.get(name):
            os.environ[name] = block[name]
            filled.append(name)
    return filled


def remove(rc=None):
    """Delete the ai-kvm block (and the blank line before it). True if one was removed."""
    rc = rc or default_rc()
    text = _read(rc)
    new = re.sub(r"\n?" + _BLOCK.pattern, "", text, count=1, flags=re.S)
    if new == text:
        return False
    with open(rc, "w") as f:
        f.write(new)
    return True


def save(url, password, rc=None):
    """Insert or replace the ai-kvm block in the shell rc file. Returns the path."""
    validate_password(password)
    if url is not None and ("\n" in url or "'" in url):
        raise ValueError("invalid Pi URL")
    rc = rc or default_rc()
    text = _read(rc)
    block = render_block(url, password)
    if _BLOCK.search(text):
        text = _BLOCK.sub(lambda _: block, text, count=1)
    else:
        if text and not text.endswith("\n"):
            text += "\n"
        text += ("\n" if text else "") + block
    tmp = rc + ".ai-kvm.tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, rc)
    return rc
