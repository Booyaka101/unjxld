"""Configuration from defaults, an optional TOML file, then the environment.

Environment wins over the file, the file wins over the defaults.
"""

from __future__ import annotations

import os
import tomllib
import typing
from dataclasses import dataclass, fields
from pathlib import Path

DEFAULT_CONFIG_PATH = "/config/unjxld.toml"

COMPRESSION_CHOICES = ("auto", "lossless", "uncompressed")
APPLY_DNG_OPCODES_CHOICES = ("auto", "list1", "list2", "list3")
ORIGINALS_CHOICES = ("keep", "move", "delete")
LOG_CHOICES = ("json", "text")


class ConfigError(Exception):
    """A configuration that cannot be run. The message is meant for the operator."""


@dataclass(frozen=True)
class Config:
    inbox: Path = Path("/inbox")
    outbox: Path = Path("/outbox")
    quarantine: Path = Path("/quarantine")
    originals_dir: Path = Path("/originals")
    state: Path = Path("/state")
    scan_interval: float = 30.0
    stable_checks: int = 3
    stable_interval: float = 5.0
    compression: str = "auto"
    embed_raw: bool = False
    only_unreadable: bool = True
    originals: str = "keep"
    max_output_ratio: float = 6.0
    concurrency: int = 1
    preserve_mtime: bool = True
    dry_run: bool = False
    metrics_port: int = 9109
    log: str = "json"
    once: bool = False
    # A 200 MP file on a slow NAS is the case this needs to outlast; the ladder spends it
    # per rung, not per file.
    convert_timeout: float = 1800.0
    retry_quarantined: bool = False
    verify_raw_checksum: bool = True
    apply_dng_opcodes: str = "auto"
    auto_skip_jxl: bool = True

    @property
    def ledger_path(self) -> Path:
        return self.state / "unjxld.db"


_PARSERS: dict[type, object] = {
    Path: lambda v: Path(str(v)),
    float: float,
    int: int,
    str: str,
}


def _parse_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"expected a boolean, got {value!r}")


def _coerce(name: str, target: type, value: object) -> object:
    try:
        if target is bool:
            return _parse_bool(value)
        return _PARSERS[target](value)
    except (ConfigError, TypeError, ValueError, KeyError) as exc:
        raise ConfigError(f"UNJXLD_{name.upper()}: cannot read {value!r} as {target.__name__}") from exc


def load(env: dict[str, str] | None = None, config_path: str | os.PathLike[str] | None = None) -> Config:
    env = os.environ if env is None else env
    path = Path(config_path or env.get("UNJXLD_CONFIG", DEFAULT_CONFIG_PATH))

    values: dict[str, object] = {}
    if path.is_file():
        try:
            with open(path, "rb") as fh:
                table = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"{path}: {exc}") from exc
        known = {f.name for f in fields(Config)}
        for key, value in table.items():
            key = key.lower()
            if key not in known:
                raise ConfigError(f"{path}: unknown key {key!r}")
            values[key] = value

    for field in fields(Config):
        raw = env.get(f"UNJXLD_{field.name.upper()}")
        if raw is not None and raw != "":
            values[field.name] = raw

    hints = typing.get_type_hints(Config)
    kwargs = {
        name: _coerce(name, hints[name], value)
        for name, value in values.items()
    }
    return validate(Config(**kwargs))


def validate(cfg: Config) -> Config:
    if cfg.compression not in COMPRESSION_CHOICES:
        raise ConfigError(f"UNJXLD_COMPRESSION must be one of {'|'.join(COMPRESSION_CHOICES)}, got {cfg.compression!r}")
    if cfg.apply_dng_opcodes not in APPLY_DNG_OPCODES_CHOICES:
        raise ConfigError(
            f"UNJXLD_APPLY_DNG_OPCODES must be one of {'|'.join(APPLY_DNG_OPCODES_CHOICES)}, "
            f"got {cfg.apply_dng_opcodes!r}"
        )
    if cfg.apply_dng_opcodes != "auto" and cfg.verify_raw_checksum:
        raise ConfigError(
            f"UNJXLD_APPLY_DNG_OPCODES={cfg.apply_dng_opcodes!r} transforms raw pixel data before "
            "writing the DNG, so it cannot be combined with UNJXLD_VERIFY_RAW_CHECKSUM=true"
        )
    if cfg.originals not in ORIGINALS_CHOICES:
        raise ConfigError(f"UNJXLD_ORIGINALS must be one of {'|'.join(ORIGINALS_CHOICES)}, got {cfg.originals!r}")
    if cfg.log not in LOG_CHOICES:
        raise ConfigError(f"UNJXLD_LOG must be one of {'|'.join(LOG_CHOICES)}, got {cfg.log!r}")
    if cfg.scan_interval < 1:
        raise ConfigError("UNJXLD_SCAN_INTERVAL must be at least 1 second")
    if cfg.stable_checks < 1:
        raise ConfigError("UNJXLD_STABLE_CHECKS must be at least 1")
    if cfg.stable_interval <= 0:
        raise ConfigError("UNJXLD_STABLE_INTERVAL must be positive")
    if cfg.max_output_ratio <= 0:
        raise ConfigError("UNJXLD_MAX_OUTPUT_RATIO must be positive")
    if cfg.convert_timeout <= 0:
        raise ConfigError("UNJXLD_CONVERT_TIMEOUT must be positive")
    if cfg.concurrency < 1:
        raise ConfigError("UNJXLD_CONCURRENCY must be at least 1")
    if not 1 <= cfg.metrics_port <= 65535:
        raise ConfigError(f"UNJXLD_METRICS_PORT out of range: {cfg.metrics_port}")

    roles = {"UNJXLD_INBOX": cfg.inbox, "UNJXLD_OUTBOX": cfg.outbox,
             "UNJXLD_QUARANTINE": cfg.quarantine, "UNJXLD_STATE": cfg.state}
    if cfg.originals == "move":
        roles["UNJXLD_ORIGINALS_DIR"] = cfg.originals_dir
    resolved = {name: _norm(p) for name, p in roles.items()}
    names = list(resolved)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if resolved[a] == resolved[b]:
                raise ConfigError(f"{a} and {b} are the same directory ({resolved[a]}); they must be distinct")
    # Nesting is as bad as equality: an outbox under the inbox gets rescanned and a
    # quarantine under the inbox retries its own failures forever.
    for name in names:
        if name != "UNJXLD_INBOX" and _is_within(resolved[name], resolved["UNJXLD_INBOX"]):
            raise ConfigError(
                f"{name} ({resolved[name]}) is inside UNJXLD_INBOX ({resolved['UNJXLD_INBOX']}); "
                "everything unjxld writes has to live outside the folder it scans"
            )
    return cfg


def _norm(p: Path) -> Path:
    return Path(os.path.realpath(os.path.abspath(str(p))))


def _is_within(child: Path, parent: Path) -> bool:
    return child != parent and parent in child.parents
