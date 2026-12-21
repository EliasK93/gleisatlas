import re
from pathlib import Path

import pytest

from scripts import server
from scripts.azure import CSP_WILDCARD, IMAGE
from scripts.server import (
    activate_script,
    data_files,
    headers_caddy,
    missing_impressum,
    platforms,
    rollback_script,
)

ROOT = Path(__file__).resolve().parents[2]
SHA = "0123456789abcdef0123456789abcdef01234567"


def real_config() -> str:
    return (ROOT / "frontend" / "public" / "staticwebapp.config.json").read_text("utf-8")


def header_values(caddy: str) -> dict[str, str]:
    return dict(re.findall(r'^\t(\S+) "(.*)"$', caddy, re.MULTILINE))


def test_the_headers_file_has_every_global_header_in_one_header_block():
    caddy = headers_caddy(real_config())
    assert re.search(r"^header \{\n(\t.+\n)+\}\n\Z", caddy, re.MULTILINE)
    assert set(header_values(caddy)) == {
        "Content-Security-Policy",
        "X-Content-Type-Options",
        "Referrer-Policy",
        "Strict-Transport-Security",
        "Permissions-Policy",
        "Cross-Origin-Opener-Policy",
    }


def test_connect_src_is_exactly_the_own_origin_and_the_map_tiles():
    csp = header_values(headers_caddy(real_config()))["Content-Security-Policy"]
    directives = dict(d.strip().split(" ", 1) for d in csp.split(";"))
    assert directives["connect-src"] == "'self' https://tiles.openfreemap.org"
    assert "  " not in csp and "azurecontainerapps" not in csp


def test_the_headers_file_refuses_a_config_without_the_azure_wildcard():
    config = real_config().replace(CSP_WILDCARD, "")
    with pytest.raises(ValueError, match="wildcard"):
        headers_caddy(config)


def test_platforms_lists_the_images_of_an_index_without_the_attestations():
    index = {
        "manifests": [
            {"platform": {"os": "linux", "architecture": "amd64"}},
            {"platform": {"os": "linux", "architecture": "arm64", "variant": "v8"}},
            {"platform": {"os": "unknown", "architecture": "unknown"}},
        ]
    }
    assert platforms(index) == {"linux/amd64", "linux/arm64"}


def test_a_single_platform_manifest_has_no_platforms():
    assert platforms({"config": {}, "layers": []}) == set()


def test_missing_impressum_needs_only_the_e_mail_from_the_environment_or_the_env_file():
    text = "# comment\nVITE_IMPRESSUM_NAME=A\nVITE_IMPRESSUM_EMAIL=\n"
    assert missing_impressum({}, text) == ["VITE_IMPRESSUM_EMAIL"]
    assert missing_impressum({"VITE_IMPRESSUM_EMAIL": "e"}, text) == []
    assert missing_impressum({}, "VITE_IMPRESSUM_EMAIL=e\n") == []  # the address may follow


def test_data_files_are_the_top_level_files_and_the_job_folders_without_temporary_files(
    tmp_path: Path,
):
    for name in (
        "tage.parquet",
        "months/2026-11/runs.parquet",
        "days/2026-12-19/hours.parquet",
        "live/2026-12-20/state.parquet",
        "raw/monthly_processed_data/data-2026-11.parquet",
        "handover/notes.md",
        "gtfs/fv.zip",
        "months/2026-12.tmp/runs.parquet",
        "replay.parquet.part",
    ):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"x")
    assert data_files(tmp_path) == [
        "days/2026-12-19/hours.parquet",
        "live/2026-12-20/state.parquet",
        "months/2026-11/runs.parquet",
        "tage.parquet",
    ]


def test_ssh_takes_host_user_and_key_from_the_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GLEISATLAS_HOST", "203.0.113.7")
    monkeypatch.setenv("GLEISATLAS_USER", "deployer")
    monkeypatch.setenv("GLEISATLAS_SSH_KEY", "/keys/k")
    assert server.ssh() == ["ssh", "-i", "/keys/k", "deployer@203.0.113.7"]


def test_ssh_asks_for_the_host_and_defaults_user_and_key(monkeypatch: pytest.MonkeyPatch):
    for name in ("GLEISATLAS_HOST", "GLEISATLAS_USER", "GLEISATLAS_SSH_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("builtins.input", lambda _: " 2001:db8::1 ")
    key = str(Path.home() / ".ssh" / "gleisatlas")
    assert server.ssh() == ["ssh", "-i", key, "gleisatlas@2001:db8::1"]


@pytest.mark.parametrize("host", ["-oProxyCommand=x", "a b", "host;rm"])
def test_ssh_refuses_what_is_not_a_host(monkeypatch: pytest.MonkeyPatch, host: str):
    monkeypatch.setenv("GLEISATLAS_HOST", host)
    with pytest.raises(SystemExit):
        server.ssh()


@pytest.mark.parametrize("user", ["-oProxyCommand=x", "a b", "Root", "me@host"])
def test_ssh_refuses_what_is_not_a_user_name(monkeypatch: pytest.MonkeyPatch, user: str):
    monkeypatch.setenv("GLEISATLAS_HOST", "203.0.113.7")
    monkeypatch.setenv("GLEISATLAS_USER", user)
    with pytest.raises(SystemExit):
        server.ssh()


def test_the_activate_script_writes_the_env_moves_the_links_and_keeps_three_releases():
    script = activate_script(SHA)
    lines = script.splitlines()
    assert lines[0] == "set -eu"
    assert f"    mv releases/{SHA}.new releases/{SHA}" in lines
    assert f"{IMAGE} {SHA}" in script and "> releases/" + SHA + "/.env" in script
    assert "stat -c %u /srv/gleisatlas" in script
    assert f"    ln -sfn releases/{SHA} current" in lines
    order = ["ln -sfn releases/", "docker compose up -d", "/datenstand", "tail -n +4"]
    assert [script.index(s) for s in order] == sorted(script.index(s) for s in order)
    assert f"docker image ls --format '{{{{.Tag}}}}' {IMAGE}" in script


def test_a_redeploy_of_a_sha_on_the_server_keeps_its_folder_and_drops_the_upload():
    script = activate_script(SHA)
    keep = script.index(f"if [ -d releases/{SHA} ]; then")
    assert script.index(f"rm -rf releases/{SHA}.new") > keep
    assert f"rm -rf releases/{SHA}\n" not in script


def test_the_rollback_script_refuses_without_a_previous_release_and_swaps_the_links():
    script = rollback_script()
    assert "there is no previous release to roll back to" in script
    swap = ['ln -sfn "$prev" current', 'ln -sfn "$cur" previous', "docker compose up -d"]
    assert [script.index(s) for s in swap] == sorted(script.index(s) for s in swap)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """Every outside effect of deploy, rollback and data, with a clean tree at SHA."""
    seen: list[tuple] = []

    def run(cmd: list[str], **kw: object) -> str:
        seen.append(("run", cmd, kw.get("env")))
        return {"status": "", "rev-parse": SHA}.get(cmd[1], "")

    monkeypatch.setenv("GLEISATLAS_HOST", "203.0.113.7")
    monkeypatch.setattr(server, "run", run)
    monkeypatch.setattr(server.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(server, "image_platforms", lambda image, tag: {"linux/arm64"})
    monkeypatch.setattr(server, "missing_impressum", lambda environ, text: [])
    monkeypatch.setattr(server, "stage_release", lambda out: seen.append(("stage",)))
    monkeypatch.setattr(server, "stream", lambda t, args, cmd: seen.append(("stream", args, cmd)))
    monkeypatch.setattr(server, "remote", lambda t, script: seen.append(("remote", script)))
    return seen


def test_deploy_builds_for_api_uploads_the_release_and_activates_it(calls: list[tuple]):
    assert server.main(["deploy"]) == 0
    build = next(c for c in calls if c[0] == "run" and "build" in c[1])
    assert build[2] == {"VITE_API_URL": "/api"}
    kinds = [c[0] for c in calls if c[0] != "run"]
    assert kinds == ["stage", "stream", "remote"]
    stream = next(c for c in calls if c[0] == "stream")
    assert stream[2].endswith(f"tar -x -C /srv/gleisatlas/releases/{SHA}.new")
    assert calls[-1] == ("remote", activate_script(SHA))


def test_deploy_stops_before_any_upload_without_an_arm64_image(
    calls: list[tuple], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(server, "image_platforms", lambda image, tag: {"linux/amd64"})
    with pytest.raises(SystemExit):
        server.main(["deploy"])
    assert all(c[0] == "run" for c in calls)


def test_deploy_stops_on_a_dirty_tree(calls: list[tuple], monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "run", lambda cmd, **kw: " M scripts/server.py")
    with pytest.raises(SystemExit):
        server.main(["deploy"])
    assert calls == []


def test_rollback_runs_the_rollback_script(calls: list[tuple]):
    assert server.main(["rollback"]) == 0
    assert calls == [("remote", rollback_script())]


def test_data_streams_the_file_list_into_the_data_folder(
    calls: list[tuple], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
):
    (tmp_path / "data" / "raw").mkdir(parents=True)
    (tmp_path / "data" / "tage.parquet").write_bytes(b"x" * 1000)
    (tmp_path / "data" / "raw" / "big.parquet").write_bytes(b"x")
    monkeypatch.setattr(server, "ROOT", tmp_path)
    listed: list[str] = []
    monkeypatch.setattr(
        server,
        "stream",
        lambda t, args, cmd: listed.extend([*args[:3], Path(args[3]).read_bytes().decode(), cmd]),
    )
    assert server.main(["data"]) == 0
    assert listed == [
        "-C",
        str(tmp_path / "data"),
        "-T",
        "tage.parquet\n",
        "tar -x -C /srv/gleisatlas/data",
    ]
    assert "sending 1 files" in capsys.readouterr().out
