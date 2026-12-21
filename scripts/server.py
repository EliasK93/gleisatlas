"""Deploy Gleisatlas to its own server, roll it back, and fill its data (docs/server.md §4).

    uv run python scripts/server.py deploy
    uv run python scripts/server.py rollback
    uv run python scripts/server.py data

All three run `ssh` with the key GLEISATLAS_SSH_KEY (default ~/.ssh/gleisatlas) as GLEISATLAS_USER
(default gleisatlas) on GLEISATLAS_HOST, or a prompt for the host: none of them is in the repo.
The server was set up with server/setup.sh. Steps stream their output; the first failure stops
the script with the step and the error, exit code 1.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.azure import (  # noqa: E402
    IMAGE,
    MANIFEST_TYPES,
    NPM,
    die,
    narrow_csp,
    personal,
    run,
    step,
)

SRV = "/srv/gleisatlas"
RELEASE_FILES = ("compose.yaml", "Caddyfile", "job.sh")  # from server/
IMPRESSUM = ("VITE_IMPRESSUM_EMAIL",)  # the address may follow: the page then says so
DATA_DIRS = ("months", "days", "live")  # with the top-level files; raw/ and the rest stay here
KEEP = 3  # releases and API images on the server
DEPLOY_STEPS = 5


def headers_caddy(config: str) -> str:
    """Caddy's `header` block from the Static Web Apps config's `globalHeaders`. The API is served
    under the site's own origin, so the Azure wildcard leaves `connect-src` without a stand-in."""
    headers = json.loads(narrow_csp(config, ""))["globalHeaders"]
    csp = "Content-Security-Policy"
    headers[csp] = " ".join(headers[csp].split())
    # JSON quotes an ASCII string the way the Caddyfile does: in double quotes, with \" and \\
    lines = "".join(f"\t{name} {json.dumps(value)}\n" for name, value in headers.items())
    return (
        "# written by scripts/server.py from frontend/public/staticwebapp.config.json\n"
        f"header {{\n{lines}}}\n"
    )


def platforms(index: dict) -> set[str]:
    """The os/arch pairs of an image index; a single-platform manifest has none, and buildx's
    attestations (platform unknown/unknown) are left out."""
    return {
        f"{p['os']}/{p['architecture']}"
        for m in index.get("manifests", [])
        if (p := m.get("platform")) and p.get("os") != "unknown"
    }


def image_platforms(image: str, tag: str) -> set[str]:
    """The platforms of `image:tag` on GHCR, read without credentials (so the image is public);
    empty when it is missing, private or GHCR cannot be reached."""
    path = image.removeprefix("ghcr.io/")
    try:
        with urllib.request.urlopen(
            f"https://ghcr.io/token?scope=repository:{path}:pull", timeout=30
        ) as r:
            token = json.load(r)["token"]
        get = urllib.request.Request(
            f"https://ghcr.io/v2/{path}/manifests/{tag}",
            headers={"Authorization": f"Bearer {token}", "Accept": MANIFEST_TYPES},
        )
        with urllib.request.urlopen(get, timeout=30) as r:
            return platforms(json.load(r))
    except (OSError, ValueError, KeyError, TypeError):  # HTTPError is an OSError
        return set()


def missing_impressum(environ: dict[str, str], env_file: str) -> list[str]:
    """The required Impressum keys set neither in the environment nor in
    frontend/.env.production.local."""
    in_file = dict(
        line.split("=", 1) for line in env_file.splitlines() if "=" in line and line[:1] != "#"
    )
    return [k for k in IMPRESSUM if not (environ.get(k) or in_file.get(k, "")).strip()]


def data_files(data_dir: Path) -> list[str]:
    """What `data` sends: the top-level files and the folders the API and the jobs read, without
    temporary files (`.tmp` folders and files, `.part` downloads)."""
    found = [p for p in data_dir.iterdir() if p.is_file()]
    for d in DATA_DIRS:
        found += [p for p in (data_dir / d).rglob("*") if p.is_file()]
    return sorted(
        p.relative_to(data_dir).as_posix()
        for p in found
        if not any(part.endswith((".tmp", ".part")) for part in p.relative_to(data_dir).parts)
    )


def ssh() -> list[str]:
    host = personal("GLEISATLAS_HOST", "Server address")
    if not re.fullmatch(r"[A-Za-z0-9.:-]+", host) or host.startswith("-"):
        die(f"not a host name or IP address: {host!r}")
    user = os.environ.get("GLEISATLAS_USER") or "gleisatlas"
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*", user):
        die(f"not a user name: {user!r}")
    key = os.environ.get("GLEISATLAS_SSH_KEY") or str(Path.home() / ".ssh" / "gleisatlas")
    return ["ssh", "-i", key, f"{user}@{host}"]


def remote(target: list[str], script: str) -> None:
    """Run a bash script on the server, from stdin, so nothing needs quoting for two shells."""
    if subprocess.run([*target, "bash", "-s"], input=script.encode(), cwd=ROOT).returncode:
        die("the commands on the server failed, output above")


def stream(target: list[str], tar_args: list[str], command: str) -> None:
    """Pipe `tar -c` on this machine into `command` on the server."""
    tar = subprocess.Popen(["tar", "-c", "-f", "-", *tar_args], stdout=subprocess.PIPE, cwd=ROOT)
    assert tar.stdout is not None
    ssh_ = subprocess.Popen([*target, command], stdin=tar.stdout, cwd=ROOT)
    tar.stdout.close()  # ssh holds the pipe now, so tar notices when ssh stops early
    if ssh_.wait() or tar.wait():
        die("the upload failed, output above")


WAIT_FOR_API = """for i in $(seq 60); do
    curl -fsS -m 10 -o /dev/null http://127.0.0.1:8000/datenstand && break
    [ "$i" -lt 60 ] || { echo "the API did not answer within 3 minutes" >&2; exit 1; }
    sleep 3
done
echo "the API answers"
"""


def activate_script(sha: str) -> str:
    """Make the uploaded release live, then keep the newest releases and their images. A sha
    already on the server keeps its folder, which may be live or hold a running job."""
    return f"""set -eu
cd {SRV}
if [ -d releases/{sha} ]; then
    echo "release {sha} is already on the server: kept, the new upload dropped"
    rm -rf releases/{sha}.new
else
    mv releases/{sha}.new releases/{sha}
    # the containers run as the owner of the data, whoever deploys
    printf 'IMAGE=%s\\nTAG=%s\\nAPP_UID=%s\\nAPP_GID=%s\\n' {IMAGE} {sha} \\
        "$(stat -c %u {SRV})" "$(stat -c %g {SRV})" > releases/{sha}/.env
fi
old=$(readlink current || true)
if [ "$old" != releases/{sha} ]; then
    if [ -n "$old" ]; then ln -sfn "$old" previous; fi
    ln -sfn releases/{sha} current
fi
cd current
docker compose pull --quiet
docker compose up -d
{WAIT_FOR_API}cd {SRV}/releases
live=" $(readlink ../current) $(readlink ../previous || true) "
ls -1t | grep -v '\\.new$' | tail -n +{KEEP + 1} | while read -r r; do
    case "$live" in *" releases/$r "*) ;; *) echo "removing release $r"; rm -rf "$r" ;; esac
done
kept=" $(ls -1 | tr '\\n' ' ') "
docker image ls --format '{{{{.Tag}}}}' {IMAGE} | while read -r t; do
    case "$kept" in *" $t "*) ;; *) docker image rm {IMAGE}:"$t" || true ;; esac
done
docker image prune -f
"""


def rollback_script() -> str:
    return f"""set -eu
cd {SRV}
prev=$(readlink previous || true)
if [ -z "$prev" ] || [ ! -d "$prev" ]; then
    echo "there is no previous release to roll back to" >&2
    exit 1
fi
cur=$(readlink current)
ln -sfn "$prev" current
ln -sfn "$cur" previous
echo "current: $prev, previous: $cur"
cd current
docker compose up -d
{WAIT_FOR_API}"""


def stage_release(out: Path) -> None:
    """The release folder: the built site, the server files and the generated headers."""
    shutil.copytree(
        ROOT / "frontend" / "dist",
        out / "site",
        ignore=shutil.ignore_patterns("staticwebapp.config.json"),
    )
    for name in RELEASE_FILES:
        shutil.copy(ROOT / "server" / name, out / name)
    config = (ROOT / "frontend" / "public" / "staticwebapp.config.json").read_text("utf-8")
    try:
        headers = headers_caddy(config)
    except ValueError as e:
        die(str(e))
    (out / "headers.caddy").write_text(headers, encoding="utf-8", newline="\n")


def deploy() -> None:
    total = DEPLOY_STEPS
    step(1, total, "Preflight")
    for tool in ("ssh", "tar", "git", NPM):
        if shutil.which(tool) is None:
            die(f"{tool} is not on PATH")
    if run(["git", "status", "--porcelain"], capture=True):
        die(
            "the working tree is not clean: commit first. The image is CI's build of the pushed "
            "commit, the site and the server files come from the working tree, so all must be "
            "the same commit"
        )
    sha = run(["git", "rev-parse", "HEAD"], capture=True)
    found = image_platforms(IMAGE, sha)
    if "linux/arm64" not in found:
        die(
            f"{IMAGE}:{sha} has no linux/arm64 image on GHCR (found: {sorted(found) or 'none'}).\n"
            "Push HEAD and wait for the CI job `image`, or check that the package is public."
        )
    local_env = ROOT / "frontend" / ".env.production.local"
    text = local_env.read_text("utf-8") if local_env.exists() else ""
    if missing := missing_impressum(dict(os.environ), text):
        die(f"the Impressum keys are empty: {', '.join(missing)} (frontend/.env.production.local)")
    target = ssh()
    print(f"release {sha} to {target[-1]}")

    step(2, total, "Build the frontend for the API under /api")
    run([NPM, "--prefix", "frontend", "run", "build"], env={"VITE_API_URL": "/api"})

    step(3, total, "Upload the release")
    with tempfile.TemporaryDirectory(prefix="gleisatlas-release-") as tmp:
        stage_release(Path(tmp))
        new = f"{SRV}/releases/{sha}.new"
        stream(target, ["-C", tmp, "."], f"rm -rf {new} && mkdir -p {new} && tar -x -C {new}")

    step(4, total, "Switch to the release, start it and keep the last three")
    remote(target, activate_script(sha))

    step(5, total, "Done")
    print("live: https://gleisatlas.de (a rollback: uv run python scripts/server.py rollback)")


def rollback() -> None:
    step(1, 1, "Switch back to the previous release")
    remote(ssh(), rollback_script())


def data() -> None:
    step(1, 2, "Preflight")
    data_dir = ROOT / "data"
    files = data_files(data_dir) if data_dir.is_dir() else []
    if not files:
        die("data/ is empty: build it with `uv run python -m pipeline.update`")
    size = sum((data_dir / f).stat().st_size for f in files)
    target = ssh()
    print(f"sending {len(files)} files, {size / 1e9:.1f} GB, to {target[-1]}:{SRV}/data")

    step(2, 2, "Stream data/ to the server")
    fd, listing = tempfile.mkstemp(prefix="gleisatlas-files-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(f"{name}\n" for name in files))
        stream(target, ["-C", str(data_dir), "-T", listing], f"tar -x -C {SRV}/data")
    finally:
        os.remove(listing)
    print("Done.")


def main(argv: list[str]) -> int:
    getattr(sys.stdout, "reconfigure", lambda **_: None)(errors="replace")  # cp1252 consoles
    parser = argparse.ArgumentParser(description="Deploy Gleisatlas to its own server.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("deploy", help="build the site, upload it as a release and start HEAD's image")
    sub.add_parser("rollback", help="switch back to the previous release (site and image)")
    sub.add_parser("data", help="send data/ without raw/ to the server (the first fill)")
    {"deploy": deploy, "rollback": rollback, "data": data}[parser.parse_args(argv).command]()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
