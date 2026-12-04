"""迁移 CLI 离线验证测试。"""
from app.db.migrations.__main__ import main
from app.db.migrations.manifest import validate_manifest


def test_validate_command_is_explicitly_offline(capsys):
    assert main(["validate"]) == 0
    output = capsys.readouterr().out
    expected_revision_count = len(validate_manifest())
    assert f"Migration validation passed: {expected_revision_count} revision(s)" in output
    assert "No database connection was opened" in output


def test_cli_requires_an_explicit_subcommand():
    try:
        main([])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("CLI must require an explicit command")


def test_inspect_requires_dedicated_read_only_credential_without_app_dsn_fallback(
    monkeypatch, capsys
):
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.delenv("SCHEMA_INSPECT_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "mysql+asyncmy://app:secret@db.internal/platform")
    monkeypatch.setenv(
        "SQLALCHEMY_DATABASE_URI",
        "mysql+asyncmy://app:secret@db.internal/platform",
    )

    assert main(["inspect"]) == 2
    captured = capsys.readouterr()
    assert "dedicated read-only schema inspection credential is required" in captured.err
    assert "secret" not in captured.out
    assert "secret" not in captured.err
