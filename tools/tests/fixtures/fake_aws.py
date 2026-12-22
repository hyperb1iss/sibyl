"""An `aws` stand-in for the S3 calls the backup guide's hooks make.

Putting this script first on PATH lets a test run the documented upload and
fetch hooks unchanged. Each object is one file under ``FAKE_S3_ROOT``, in a
directory named for its bucket, with its percent-encoded key as the file
name. A key is an opaque string to S3, so ``prod//run`` and ``prod/run`` are
different objects here too, which a directory tree could not show.

Covered, with the AWS CLI's own output and exit codes:

- ``s3 ls s3://bucket/prefix`` lists one level, prints ``PRE name/`` for each
  common prefix, and exits 1 when a prefix matches nothing.
- ``s3 cp [--recursive] [--exclude name] source destination`` copies up or
  down. A recursive copy adds one slash to an S3 path that lacks it and never
  collapses the slashes already there. Copying a missing object exits 1.
- ``s3api list-objects-v2`` with ``--query Contents[0].Key --output text``
  prints ``None`` when nothing matches.

A bucket that does not exist exits 254, as any refused API call does. Any
other call exits 252, the CLI's usage error, so a test cannot pass on a
command this file only guesses at.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import NoReturn
from urllib.parse import quote, unquote

USAGE_ERROR = 252
SERVICE_ERROR = 254


def _say(line: str) -> None:
    sys.stdout.write(f"{line}\n")


def _fail(status: int, message: str) -> NoReturn:
    sys.stderr.write(f"{message}\n")
    raise SystemExit(status)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        _fail(USAGE_ERROR, f"fake aws: {message}")


def _split(uri: str) -> tuple[str, str]:
    bucket, _, key = uri.removeprefix("s3://").partition("/")
    return bucket, key


def _object(bucket: str, key: str, operation: str) -> Path:
    path = Path(os.environ["FAKE_S3_ROOT"]) / bucket
    if not bucket or not path.is_dir():
        _fail(
            SERVICE_ERROR,
            f"An error occurred (NoSuchBucket) when calling the {operation} operation:"
            " The specified bucket does not exist",
        )
    return path / quote(key, safe="") if key else path


def _keys(bucket: str, prefix: str) -> list[str]:
    names = (unquote(path.name) for path in _object(bucket, "", "ListObjectsV2").iterdir())
    return sorted((key for key in names if key.startswith(prefix)), key=str.encode)


def _ls(uri: str) -> int:
    bucket, prefix = _split(uri)
    folders: list[str] = []
    objects: list[str] = []
    for key in _keys(bucket, prefix):
        head, slash, _ = key[len(prefix) :].partition("/")
        name = f"{prefix}{head}".rpartition("/")[2]
        if not slash:
            size = _object(bucket, key, "ListObjectsV2").stat().st_size
            objects.append(f"2026-10-10 02:30:00 {size:>10} {name}")
        elif name not in folders:
            folders.append(name)
    for name in folders:
        _say(f"{'PRE':>30} {name}/")
    for line in objects:
        _say(line)
    return 1 if prefix and not folders and not objects else 0


def _upload(source: Path, uri: str) -> None:
    _object(*_split(uri), "PutObject").write_bytes(source.read_bytes())
    _say(f"upload: {source} to {uri}")


def _download(uri: str, destination: Path) -> None:
    bucket, key = _split(uri)
    source = _object(bucket, key, "HeadObject")
    if not source.is_file():
        _fail(
            1,
            "fatal error: An error occurred (404) when calling the HeadObject operation:"
            f' Key "{key}" does not exist',
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(source.read_bytes())
    _say(f"download: {uri} to {destination}")


def _cp(arguments: list[str]) -> int:
    parser = _Parser(allow_abbrev=False)
    parser.add_argument("--recursive", action="store_true")
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("source")
    parser.add_argument("destination")
    options = parser.parse_args(arguments)
    source, destination = options.source, options.destination
    uploading = destination.startswith("s3://")
    if uploading == source.startswith("s3://"):
        parser.error("cp goes one way between disk and S3")

    if not options.recursive:
        if uploading:
            _upload(Path(source), destination)
        else:
            _download(source, Path(destination))
        return 0
    remote = destination if uploading else source
    remote = remote if remote.endswith("/") else f"{remote}/"
    bucket, prefix = _split(remote)
    if uploading:
        files = sorted(path for path in Path(source).rglob("*") if path.is_file())
        names = [path.relative_to(source).as_posix() for path in files]
    else:
        names = [key[len(prefix) :] for key in _keys(bucket, prefix)]
    for name in names:
        if name in options.exclude:
            continue
        if uploading:
            _upload(Path(source) / name, f"{remote}{name}")
        else:
            _download(f"{remote}{name}", Path(destination) / name)
    return 0


def _list_objects(arguments: list[str]) -> int:
    parser = _Parser(allow_abbrev=False)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--max-keys", required=True, choices=["1"])
    parser.add_argument("--query", required=True, choices=["Contents[0].Key"])
    parser.add_argument("--output", required=True, choices=["text"])
    options = parser.parse_args(arguments)
    keys = _keys(options.bucket, options.prefix)
    _say(keys[0] if keys else "None")
    return 0


def main(argv: list[str]) -> int:
    match argv:
        case ["s3", "ls", uri] if uri.startswith("s3://"):
            return _ls(uri)
        case ["s3", "cp", *arguments]:
            return _cp(arguments)
        case ["s3api", "list-objects-v2", *arguments]:
            return _list_objects(arguments)
    _fail(USAGE_ERROR, f"fake aws: unsupported call {argv}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
