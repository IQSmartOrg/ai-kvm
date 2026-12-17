"""Where ai-kvm keeps things on the Mac, and its non-secret settings.

Everything is computed from HOME when called (not at import), so tests can point
HOME at a temporary folder.

  ~/.config/ai-kvm/config.json     non-secret settings: Pi host/user, how the
                                   Claude Code integration was installed
  ~/.config/ai-kvm/profiles.json   keyboard profiles (AIKVM_PROFILE_FILE overrides)
  ~/.local/share/ai-kvm/           generated Claude Code plugin marketplace
  ~/Library/Caches/ai-kvm/         downloaded Raspberry Pi OS images
  ~/.zshrc (marked block)          AIKVM_PI_URL / AIKVM_PI_PASSWORD (shell_env.py)

The API password is never stored in config.json.
"""

import json
import os

DEFAULT_HOST = "aikvm.local"
DEFAULT_PORT = 8080
SECRET_KEYS = {"password", "api_password", "AIKVM_PI_PASSWORD"}


def home(*parts):
    return os.path.join(os.path.expanduser("~"), *parts)


def config_dir():
    return home(".config", "ai-kvm")


def config_file():
    return os.path.join(config_dir(), "config.json")


def profile_file():
    return os.environ.get("AIKVM_PROFILE_FILE") or os.path.join(config_dir(), "profiles.json")


def data_dir():
    return home(".local", "share", "ai-kvm")


def cache_dir():
    return home("Library", "Caches", "ai-kvm")


def claude_dir():
    """Claude Code's user folder (CLAUDE_CONFIG_DIR if set, else ~/.claude)."""
    return os.environ.get("CLAUDE_CONFIG_DIR") or home(".claude")


def load():
    try:
        with open(config_file()) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def update(**values):
    """Merge values into config.json (None deletes a key). Returns the new config."""
    bad = SECRET_KEYS & set(values)
    if bad:
        raise ValueError(f"secrets don't belong in config.json: {', '.join(sorted(bad))}")
    data = load()
    for k, v in values.items():
        if v is None:
            data.pop(k, None)
        else:
            data[k] = v
    os.makedirs(config_dir(), exist_ok=True)
    tmp = config_file() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, config_file())
    return data


def url_for_host(host):
    return f"http://{host}:{DEFAULT_PORT}" if "://" not in host else host.rstrip("/")
