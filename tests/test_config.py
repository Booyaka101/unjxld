"""Config layering and the startup refusals."""

from __future__ import annotations

from pathlib import Path

import pytest

from unjxld.config import Config, ConfigError, load, validate


def roles(tmp_path, **overrides) -> dict[str, str]:
    env = {
        "UNJXLD_INBOX": str(tmp_path / "inbox"),
        "UNJXLD_OUTBOX": str(tmp_path / "outbox"),
        "UNJXLD_QUARANTINE": str(tmp_path / "quarantine"),
        "UNJXLD_CONFIG": str(tmp_path / "absent.toml"),
    }
    env.update(overrides)
    return env


def test_defaults_match_the_documented_ones(tmp_path):
    cfg = load(roles(tmp_path))
    assert cfg.scan_interval == 30.0
    assert cfg.stable_checks == 3
    assert cfg.stable_interval == 5.0
    assert cfg.compression == "auto"
    assert cfg.embed_raw is False
    assert cfg.only_unreadable is True
    assert cfg.originals == "keep"
    assert cfg.max_output_ratio == 6.0
    assert cfg.concurrency == 1
    assert cfg.preserve_mtime is True
    assert cfg.dry_run is False
    assert cfg.metrics_port == 9109
    assert cfg.log == "json"
    assert cfg.convert_timeout == 1800.0
    assert cfg.retry_quarantined is False
    assert cfg.once is False
    assert cfg.verify_raw_checksum is True
    assert cfg.apply_dng_opcodes == "auto"
    assert cfg.auto_skip_jxl is True


def test_env_is_parsed_into_real_types(tmp_path):
    cfg = load(roles(tmp_path, UNJXLD_SCAN_INTERVAL="5", UNJXLD_STABLE_CHECKS="7",
                     UNJXLD_CONCURRENCY="4", UNJXLD_METRICS_PORT="9999",
                     UNJXLD_MAX_OUTPUT_RATIO="2.5", UNJXLD_CONVERT_TIMEOUT="60"))
    assert cfg.scan_interval == 5.0
    assert cfg.stable_checks == 7
    assert cfg.concurrency == 4
    assert cfg.metrics_port == 9999
    assert cfg.max_output_ratio == 2.5
    assert cfg.convert_timeout == 60.0
    assert isinstance(cfg.inbox, Path)


@pytest.mark.parametrize("raw", ["true", "True", "1", "yes", "on"])
def test_truthy_spellings(tmp_path, raw):
    assert load(roles(tmp_path, UNJXLD_DRY_RUN=raw)).dry_run is True


@pytest.mark.parametrize("raw", ["false", "FALSE", "0", "no", "off"])
def test_falsey_spellings(tmp_path, raw):
    assert load(roles(tmp_path, UNJXLD_ONLY_UNREADABLE=raw)).only_unreadable is False


def test_nonsense_boolean_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="UNJXLD_DRY_RUN"):
        load(roles(tmp_path, UNJXLD_DRY_RUN="maybe"))


def test_nonsense_number_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="UNJXLD_SCAN_INTERVAL"):
        load(roles(tmp_path, UNJXLD_SCAN_INTERVAL="soon"))


def test_empty_env_var_falls_back_to_the_default(tmp_path):
    assert load(roles(tmp_path, UNJXLD_COMPRESSION="")).compression == "auto"


def test_toml_file_is_read(tmp_path):
    path = tmp_path / "unjxld.toml"
    path.write_text(
        'compression = "lossless"\nscan_interval = 15\nconcurrency = 2\n', encoding="utf-8")
    cfg = load(roles(tmp_path, UNJXLD_CONFIG=str(path)))
    assert cfg.compression == "lossless"
    assert cfg.scan_interval == 15
    assert cfg.concurrency == 2


def test_env_beats_the_toml_file(tmp_path):
    path = tmp_path / "unjxld.toml"
    path.write_text('compression = "lossless"\n', encoding="utf-8")
    cfg = load(roles(tmp_path, UNJXLD_CONFIG=str(path), UNJXLD_COMPRESSION="uncompressed"))
    assert cfg.compression == "uncompressed"


def test_unknown_toml_key_is_refused(tmp_path):
    path = tmp_path / "unjxld.toml"
    path.write_text('compresion = "lossless"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown key"):
        load(roles(tmp_path, UNJXLD_CONFIG=str(path)))


def test_broken_toml_is_refused(tmp_path):
    path = tmp_path / "unjxld.toml"
    path.write_text("compression = \n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load(roles(tmp_path, UNJXLD_CONFIG=str(path)))


def test_missing_toml_file_is_fine(tmp_path):
    assert load(roles(tmp_path, UNJXLD_CONFIG=str(tmp_path / "nope.toml"))).compression == "auto"


@pytest.mark.parametrize(("key", "value"), [
    ("UNJXLD_COMPRESSION", "jpegxl"),
    ("UNJXLD_APPLY_DNG_OPCODES", "none"),
    ("UNJXLD_ORIGINALS", "archive"),
    ("UNJXLD_LOG", "syslog"),
    ("UNJXLD_SCAN_INTERVAL", "0"),
    ("UNJXLD_STABLE_CHECKS", "0"),
    ("UNJXLD_STABLE_INTERVAL", "0"),
    ("UNJXLD_MAX_OUTPUT_RATIO", "0"),
    ("UNJXLD_CONVERT_TIMEOUT", "0"),
    ("UNJXLD_CONCURRENCY", "0"),
    ("UNJXLD_METRICS_PORT", "70000"),
    ("UNJXLD_METRICS_PORT", "0"),
])
def test_a_rejected_value_names_its_own_variable(tmp_path, key, value):
    with pytest.raises(ConfigError, match=key):
        load(roles(tmp_path, **{key: value}))


def test_inbox_equal_to_outbox_is_refused(tmp_path):
    shared = str(tmp_path / "photos")
    with pytest.raises(ConfigError, match="same directory"):
        load(roles(tmp_path, UNJXLD_INBOX=shared, UNJXLD_OUTBOX=shared))


def test_quarantine_equal_to_outbox_is_refused(tmp_path):
    shared = str(tmp_path / "out")
    with pytest.raises(ConfigError, match="same directory"):
        load(roles(tmp_path, UNJXLD_OUTBOX=shared, UNJXLD_QUARANTINE=shared))


def test_outbox_inside_inbox_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="inside UNJXLD_INBOX"):
        load(roles(tmp_path, UNJXLD_OUTBOX=str(tmp_path / "inbox" / "converted")))


def test_quarantine_inside_inbox_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="inside UNJXLD_INBOX"):
        load(roles(tmp_path, UNJXLD_QUARANTINE=str(tmp_path / "inbox" / "bad")))


def test_originals_dir_only_matters_when_moving(tmp_path):
    shared = str(tmp_path / "inbox")
    load(roles(tmp_path, UNJXLD_ORIGINALS_DIR=shared))
    with pytest.raises(ConfigError):
        load(roles(tmp_path, UNJXLD_ORIGINALS="move", UNJXLD_ORIGINALS_DIR=shared))


def test_trailing_slashes_do_not_hide_a_collision(tmp_path):
    with pytest.raises(ConfigError, match="same directory"):
        load(roles(tmp_path, UNJXLD_INBOX=str(tmp_path / "p"), UNJXLD_OUTBOX=str(tmp_path / "p") + "/"))


def test_ledger_lives_under_state():
    cfg = Config()
    assert cfg.ledger_path.parent == cfg.state


def test_validate_returns_the_config_it_was_given():
    cfg = Config(inbox=Path("/a"), outbox=Path("/b"), quarantine=Path("/c"))
    assert validate(cfg) is cfg


def test_the_state_directory_must_be_its_own(tmp_path):
    shared = str(tmp_path / "out")
    with pytest.raises(ConfigError, match="same directory"):
        load(roles(tmp_path, UNJXLD_OUTBOX=shared, UNJXLD_STATE=shared))


def test_the_state_directory_may_not_live_in_the_inbox(tmp_path):
    with pytest.raises(ConfigError, match="inside UNJXLD_INBOX"):
        load(roles(tmp_path, UNJXLD_STATE=str(tmp_path / "inbox" / "state")))


def test_symlink_outbox_inside_inbox_is_refused(tmp_path):
    inbox = tmp_path / "inbox"
    nested = inbox / "converted"
    nested.mkdir(parents=True)
    alias = tmp_path / "outbox-link"
    try:
        alias.symlink_to(nested, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    with pytest.raises(ConfigError, match="inside UNJXLD_INBOX"):
        load(roles(tmp_path, UNJXLD_INBOX=str(inbox), UNJXLD_OUTBOX=str(alias)))


def test_norm_uses_realpath_for_symlink_aliases(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    nested = inbox / "out"
    alias = tmp_path / "alias"
    monkeypatch.setattr(
        "unjxld.config.os.path.realpath",
        lambda p: str(nested) if p.endswith("alias") else p,
    )
    with pytest.raises(ConfigError, match="inside UNJXLD_INBOX"):
        load(roles(tmp_path, UNJXLD_INBOX=str(inbox), UNJXLD_OUTBOX=str(alias)))


@pytest.mark.parametrize("mode", ["list1", "list2", "list3"])
def test_apply_dng_opcodes_requires_relaxed_raw_checksum(tmp_path, mode):
    with pytest.raises(ConfigError, match="UNJXLD_VERIFY_RAW_CHECKSUM=true"):
        load(roles(tmp_path, UNJXLD_APPLY_DNG_OPCODES=mode))
    cfg = load(roles(tmp_path, UNJXLD_APPLY_DNG_OPCODES=mode, UNJXLD_VERIFY_RAW_CHECKSUM="false"))
    assert cfg.apply_dng_opcodes == mode
    assert cfg.verify_raw_checksum is False
