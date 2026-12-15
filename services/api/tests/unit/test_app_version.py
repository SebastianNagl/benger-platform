"""``app_version.app_version()``: the image tag from ``BENGER_APP_VERSION``."""

from app_version import ENV_VAR, app_version


def test_unset_means_no_version(monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)
    assert app_version() is None


def test_blank_means_no_version(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "   ")
    assert app_version() is None


def test_returns_the_stripped_tag_and_reads_the_env_on_every_call(monkeypatch):
    monkeypatch.setenv(ENV_VAR, " v2026.11.16-abc1234-def5678 \n")
    assert app_version() == "v2026.11.16-abc1234-def5678"
    monkeypatch.setenv(ENV_VAR, "dev")
    assert app_version() == "dev"


def test_connection_settings_carry_the_version(monkeypatch):
    from app_version import SESSION_SETTING, postgres_options, postgres_server_settings

    monkeypatch.setenv(ENV_VAR, "v2026.12.15-abc1234-def5678")
    assert postgres_server_settings() == {SESSION_SETTING: "v2026.12.15-abc1234-def5678"}
    assert postgres_options() == " -c benger.app_version=v2026.12.15-abc1234-def5678"


def test_no_version_and_unsafe_versions_set_nothing(monkeypatch):
    from app_version import postgres_options, postgres_server_settings

    monkeypatch.delenv(ENV_VAR, raising=False)
    assert postgres_server_settings() == {} and postgres_options() == ""
    for value in ("two words", "quote'd", "back\\slash", "x" * 129):
        monkeypatch.setenv(ENV_VAR, value)
        assert postgres_server_settings() == {} and postgres_options() == "", value


def test_the_api_engines_put_the_version_on_their_connections(monkeypatch):
    """Both api engines (psycopg2 options, asyncpg server settings) carry the
    version as the session setting the version trigger reads."""
    import importlib.util
    import os

    monkeypatch.setenv(ENV_VAR, "v2026.12.15-abc-def")
    path = os.path.join(os.path.dirname(__file__), "..", "..", "database.py")
    spec = importlib.util.spec_from_file_location("_api_database_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        assert module.connect_args["options"].endswith(" -c benger.app_version=v2026.12.15-abc-def")
        settings = module.async_connect_args["server_settings"]
        assert settings["benger.app_version"] == "v2026.12.15-abc-def"
    finally:
        module.engine.dispose()
