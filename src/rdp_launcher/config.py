"""Configuration persistence for accounts, cached AVD resources, and preferences."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .clouds import guess_cloud_for_upn
from .session_settings import SessionSettings


def default_config_path() -> Path:
    return (
        Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        / "rdp-launcher"
        / "config.json"
    )


def default_cache_dir() -> Path:
    return (
        Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "rdp-launcher"
    )


@dataclass
class AvdResource:
    resource_id: str
    title: str
    workspace: str
    rdp_url: str
    resource_type: str = "Desktop"
    local_rdp_path: str = ""


@dataclass
class AccountProfile:
    upn: str
    cloud: str = "commercial"
    resources: list[AvdResource] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: dict) -> AccountProfile:
        upn = str(raw.get("upn", "")).strip()
        cloud = str(raw.get("cloud") or guess_cloud_for_upn(upn))
        resources = []
        for item in raw.get("resources") or []:
            if isinstance(item, dict) and item.get("title"):
                resources.append(
                    AvdResource(
                        resource_id=str(item.get("resource_id") or item.get("title")),
                        title=str(item["title"]),
                        workspace=str(item.get("workspace") or "AVD Workspace"),
                        rdp_url=str(item.get("rdp_url") or ""),
                        resource_type=str(item.get("resource_type") or "Desktop"),
                        local_rdp_path=str(item.get("local_rdp_path") or ""),
                    )
                )
        return cls(upn=upn, cloud=cloud, resources=resources)

    def to_dict(self) -> dict:
        return {
            "upn": self.upn,
            "cloud": self.cloud,
            "resources": [asdict(r) for r in self.resources],
        }


def load_config(path: Path | None = None) -> dict:
    cfg_path = path or default_config_path()
    defaults: dict = {
        "accounts": [],
        "selected_account": "",
        "extra_rdp_files": [],
        "browser_mode": "default",
        "custom_browser": "",
        "session_defaults": {},
        "connection_overrides": {},
    }
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            defaults.update(data)
    except (OSError, ValueError):
        pass

    # Normalize session_defaults and migrate legacy top-level scale.
    raw_session_defaults = defaults.get("session_defaults")
    if not isinstance(raw_session_defaults, dict):
        raw_session_defaults = {}
    legacy_scale = defaults.pop("scale", None)
    if "scale" not in raw_session_defaults and legacy_scale is not None:
        raw_session_defaults["scale"] = legacy_scale
    defaults["session_defaults"] = SessionSettings.from_dict(
        raw_session_defaults
    ).to_dict()

    if not isinstance(defaults.get("connection_overrides"), dict):
        defaults["connection_overrides"] = {}

    # Migrate legacy string account lists to structured AccountProfile dicts.
    normalized: list[dict] = []
    seen: set[str] = set()
    for entry in defaults.get("accounts") or []:
        if isinstance(entry, str) and entry.strip():
            upn = entry.strip()
            if upn.lower() not in seen:
                seen.add(upn.lower())
                normalized.append(
                    AccountProfile(upn=upn, cloud=guess_cloud_for_upn(upn)).to_dict()
                )
        elif isinstance(entry, dict) and str(entry.get("upn", "")).strip():
            profile = AccountProfile.from_dict(entry)
            if profile.upn.lower() not in seen:
                seen.add(profile.upn.lower())
                normalized.append(profile.to_dict())
    defaults["accounts"] = normalized

    if not isinstance(defaults.get("extra_rdp_files"), list):
        defaults["extra_rdp_files"] = []
    return defaults


def save_config(cfg: dict, path: Path | None = None) -> None:
    cfg_path = path or default_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cfg, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=cfg_path.parent, prefix=".config.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp_name, cfg_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def get_account_profiles(cfg: dict) -> list[AccountProfile]:
    return [AccountProfile.from_dict(a) for a in cfg.get("accounts") or []]


def upsert_account_profile(cfg: dict, profile: AccountProfile) -> None:
    accounts = cfg.setdefault("accounts", [])
    for idx, item in enumerate(accounts):
        if str(item.get("upn", "")).lower() == profile.upn.lower():
            accounts[idx] = profile.to_dict()
            return
    accounts.append(profile.to_dict())


def remove_account_profile(cfg: dict, upn: str) -> None:
    cfg["accounts"] = [
        item
        for item in cfg.get("accounts") or []
        if str(item.get("upn", "")).lower() != upn.lower()
    ]
    if str(cfg.get("selected_account", "")).lower() == upn.lower():
        cfg["selected_account"] = cfg["accounts"][0]["upn"] if cfg["accounts"] else ""
