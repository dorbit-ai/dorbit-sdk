"""Check the SDK distribution against the reviewed client file list."""

import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

MODULES = {"__init__", "_http", "_project", "_inputs", "_objects", "client", "runs", "serving", "ssh"}
PACKAGE = {f"dorbit/{name}.py" for name in MODULES}
SCHEMA = "openapi/gpu-lease.openapi.yaml"
SOURCE_FILES = {
    ".github/workflows/test.yml",
    ".gitignore",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "LICENSE",
    "MANAGED_RUNS.md",
    "MANAGED_INPUTS.md",
    "MANAGED_RECOVERY.md",
    "MANAGED_DEBUG.md",
    "MANAGED_OUTPUTS.md",
    "tests/test_objects.py",
    "MANAGED_RUNS_REFERENCE.md",
    "README.md",
    "SECURITY.md",
    "examples/gpu.py",
    "examples/large_inputs.py",
    "examples/serving-endpoint.md",
    "examples/ssh-image/Dockerfile",
    "examples/ssh-image/sshd_config",
    "examples/ssh-image/start.py",
    "examples/training-image/Dockerfile",
    "examples/training-image/Dockerfile.dockerignore",
    "examples/training-image/README.md",
    "examples/training-image/requirements.txt",
    "examples/training-image/verify.py",
    "examples/training-project/.dorbitignore",
    "examples/training-project/train.py",
    "examples/training_batch.py",
    "pyproject.toml",
    "scripts/check_package.py",
    "tests/conftest.py",
    "tests/test_client.py",
    "tests/test_runs.py",
    "tests/test_managed_recovery.py",
    "tests/test_inputs.py",
    "tests/test_serving.py",
    "tests/test_ssh.py",
    "tests/test_training_batch.py",
}


def check(actual, allowed, required):
    missing = required - actual
    unexpected = actual - allowed
    if missing or unexpected:
        raise SystemExit(f"Missing {sorted(missing)}, unexpected {sorted(unexpected)}")


def main(directory):
    wheel, = directory.glob("*.whl")
    source, = directory.glob("*.tar.gz")
    metadata = wheel.name.split("-py3-")[0] + ".dist-info/"
    payload = PACKAGE | {"dorbit/" + SCHEMA}
    with zipfile.ZipFile(wheel) as archive:
        files = {n for n in archive.namelist() if not n.endswith("/")}
        check(files, payload | {metadata + name for name in (
            "LICENSE", "licenses/LICENSE", "RECORD", "METADATA", "WHEEL"
        )}, payload | {metadata + "METADATA", metadata + "RECORD"})
        for name in payload:
            path = Path(SCHEMA if name.endswith(".yaml") else "src/" + name)
            if archive.read(name) != path.read_bytes():
                raise SystemExit(f"Wheel content differs from {path}")

    root = source.name.removesuffix(".tar.gz")
    expected = {"src/" + name for name in PACKAGE} | {SCHEMA, "PKG-INFO"} | SOURCE_FILES
    with tarfile.open(source) as archive:
        files = set()
        for member in archive:
            if member.isdir():
                continue
            path = PurePosixPath(member.name)
            if not member.isfile() or ".." in path.parts or path.parts[0] != root:
                raise SystemExit(f"Unexpected source entry {path}")
            relative = path.relative_to(root).as_posix()
            if relative in files or relative not in expected:
                raise SystemExit(f"Unexpected source entry {relative}")
            files.add(relative)
            if relative != "PKG-INFO" and archive.extractfile(member).read() != Path(relative).read_bytes():
                raise SystemExit(f"Source content differs from {relative}")
        check(files, expected, expected)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
