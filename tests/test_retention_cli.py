import sys

import pytest

from llm_gateway import cli


@pytest.mark.parametrize("job", ["rollup", "cleanup", "expire"])
async def test_maintenance_preview(
    db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    job: str,
) -> None:
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setattr(sys, "argv", ["gateway", job, "--application-id", "absent"])
    await cli.main()
    assert '"dry_run": true' in capsys.readouterr().out
