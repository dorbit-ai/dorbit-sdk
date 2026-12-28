"""Local project snapshots and portable, relative run paths."""

import os
import re
import stat
import warnings
from dataclasses import dataclass
from pathlib import Path

from pathspec import GitIgnoreSpec

_MAX_FILES = 4096
_MAX_BYTES = 64 << 30
_IGNORE = (".gitignore", ".dorbitignore")
_PRIVATE = {
    *_IGNORE,
    ".git",
    ".cache",
    ".local",
    ".private",
    ".credentials",
    ".secrets",
    "secrets",
    "credentials",
    ".auth",
    ".vault",
    ".npm",
    ".pki",
    ".password-store",
    "private",
    ".ipynb_checkpoints",
    ".terraform",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "__pycache__",
    ".tox",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".idea",
    ".vscode",
    ".dorbit",
    ".dorbit-run",
    ".ssh",
    ".gnupg",
    ".aws",
    ".azure",
    ".gcloud",
    ".config",
    ".docker",
    ".kube",
    ".netrc",
    ".pgpass",
    ".s3cfg",
    ".boto",
    "gcp-key.json",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".bash_history",
    ".zsh_history",
    ".direnv",
    ".envrc",
    "auth.json",
    "kubeconfig",
    "pip.conf",
    "pip.ini",
    ".htpasswd",
    ".ds_store",
}
_SECRET = re.compile(
    r"^id_(?:rsa|ed25519|dsa|ecdsa)|\.tfstate(?:\.|$)|"
    r"(^|[._-])(secrets?|credentials?|private[-_]?key|passwords?|tokens?|"
    r"service[-_]?account|api[-_]?key)([._-]|$)|\.(pem|key|p12|pfx|jks|keystore)$"
)


def _private(name):
    # Standard tokenizer files contain vocabulary metadata, not login tokens.
    if name in {"special_tokens_map.json", "added_tokens.json"}:
        return False
    name = name.casefold()
    return (
        name in _PRIVATE
        or (name.startswith(".env") or name.endswith(".env"))
        or bool(_SECRET.search(name))
    )


def safe_path(name):
    """Reject ambiguous separators, normalization, and Windows device aliases."""
    if (
        not isinstance(name, str)
        or len(name) > 256
        or not re.fullmatch(r"[a-zA-Z0-9_.+/-]+", name)
    ):
        raise ValueError(f"Expected a portable relative file path: {name!r}")
    for part in name.split("/"):
        if (
            not part
            or part.endswith(".")
            or re.fullmatch(r"(?i)(con|nul|aux|prn|com[1-9]|lpt[1-9])(\..*)?", part)
        ):
            raise ValueError(f"Unsafe relative file path: {name!r}")
    return name


@dataclass(frozen=True)
class LocalFile:
    path: Path
    meta: os.stat_result

    @property
    def size(self):
        return self.meta.st_size

    def _check(self, current):
        fields = ("st_dev", "st_ino", "st_ctime_ns", "st_mtime_ns", "st_size")
        if not stat.S_ISREG(current.st_mode) or any(
            getattr(self.meta, field) != getattr(current, field) for field in fields
        ):
            raise ValueError("Project changed during snapshot")

    def blocks(self, block_size):
        if self.path.resolve(strict=True) != self.path:
            raise ValueError("Project path changed to a symlink")
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(os.open(self.path, flags), "rb") as f:
            self._check(os.fstat(f.fileno()))
            left = self.size
            while left:
                data = f.read(min(block_size, left))
                if not data:
                    raise ValueError("Project changed during snapshot")
                left -= len(data)
                yield data
            if f.read(1):
                raise ValueError("Project changed during snapshot")
            self._check(os.fstat(f.fileno()))
            self._check(self.path.lstat())


def _read(path, limit):
    if path.resolve(strict=True) != path:
        raise ValueError("Project path changed to a symlink")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError(
                f"Project file exceeds the remaining allowance: {path.name}"
            )
        data = f.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError("Project changed during snapshot")
        return data


def _entry_rules(lines):
    """Match the entry being visited. The walk itself prunes ignored parents."""
    # Pathspec normally propagates a directory match to every descendant.
    # Tag the final component so !*/ only reopens directories, never their files.
    # Colons cannot occur in portable project names.
    for line in lines:
        if not line.endswith("\\ "):
            line = line.rstrip()
        if line in ("", "/", "!") or line.startswith("#"):
            continue
        directory = line.endswith("/")
        pattern = line.removesuffix("/")
        if pattern.endswith("/**"):
            pattern += "/*"
        yield pattern + (":d" if directory else ":?")


def _walk(folder, excluded, prefix="", rules=((), ())):
    # Explicit Dorbit rules take precedence over Git defaults at any depth.
    git, dorbit = rules
    for name in _IGNORE:
        path = folder / name
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            raise ValueError(f"Use a regular file for {name}, without symlinks")
        lines = _read(path, 1024 * 1024).decode("utf-8-sig").splitlines()
        rule = (prefix, GitIgnoreSpec.from_lines(_entry_rules(lines)))
        if name == ".gitignore":
            git += (rule,)
        else:
            dorbit += (rule,)
    for child in sorted(folder.iterdir()):
        mode = child.lstat().st_mode
        is_dir = stat.S_ISDIR(mode)
        name = prefix + child.name + ("/" if is_dir else "")
        if _private(child.name) or not (is_dir or stat.S_ISREG(mode)):
            if excluded is None and stat.S_ISREG(mode) and child.suffix == ".py":
                warnings.warn(
                    "A Python file was excluded by the private filename rules. "
                    "Check runs.preview_files(project) before submitting.",
                    UserWarning,
                    stacklevel=2,
                )
            if excluded is not None:
                excluded.append(name)
            continue
        entry = prefix + child.name + (":d" if is_dir else ":f")
        for base, spec in reversed(git + dorbit):
            ignored = spec.check_file(entry[len(base) :]).include
            if ignored is not None:
                break
        else:
            ignored = False
        if ignored:
            if excluded is not None:
                excluded.append(name)
            continue
        if is_dir:
            yield from _walk(child, excluded, name, (git, dorbit))
        else:
            yield safe_path(name), child


def snapshot(project, inputs, *, excluded=None):
    """Record regular files without reading their contents into memory."""
    root = Path(project)
    if not str(project) or root.is_symlink() or not root.is_dir():
        raise ValueError("project must be an existing directory, not a symlink")
    root = root.resolve(strict=True)
    if root.name.casefold() in _PRIVATE:
        raise ValueError("Private directory cannot be a project root")
    files = {}
    remaining = _MAX_BYTES
    for name, data in (inputs or {}).items():
        safe_path(name)
        if not isinstance(data, bytes):
            raise TypeError("Pass input files as {relative_path: bytes}")
        if any(_private(part) for part in name.split("/")):
            raise ValueError(f"Private project input path: {name!r}")
        remaining -= len(data)
        files[name] = data
    if remaining < 0 or len(files) > _MAX_FILES:
        raise ValueError("Project exceeds 4096 files or 64 GiB")
    for name, path in _walk(root, excluded):
        if name in files:
            raise ValueError(f"Duplicate project input: {name}")
        if len(files) >= _MAX_FILES:
            raise ValueError("Project exceeds 4096 files")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > remaining:
            raise ValueError(f"Project file exceeds the remaining allowance: {name}")
        files[name] = LocalFile(path, info)
        remaining -= info.st_size
    for name in files:
        parts = name.split("/")
        if any("/".join(parts[:i]) in files for i in range(1, len(parts))):
            raise ValueError("Project file and directory paths overlap")
    return files
