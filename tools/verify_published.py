#!/usr/bin/env python3
"""Download a published ternguard release only after matching local artifact hashes."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.request
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlparse

RETRIES = 8
RETRY_WAIT = 15
FILE_HOSTS = {
    "https://pypi.org/simple/": "files.pythonhosted.org",
    "https://test.pypi.org/simple/": "test-files.pythonhosted.org",
}


class VerificationError(RuntimeError):
    pass


def index_json_url(index: str, version: str) -> str:
    if index not in FILE_HOSTS:
        raise VerificationError("--index must be https://pypi.org/simple/ or https://test.pypi.org/simple/")
    return f"https://{urlparse(index).hostname}/pypi/ternguard/{version}/json"


def fetch(url: str, opener) -> bytes:
    try:
        with opener(url, timeout=30) as response:
            return response.read()
    except (OSError, HTTPException) as exc:
        raise VerificationError(f"Could not fetch {url}: {exc}") from exc


def local_artifacts(dist: Path, version: str) -> dict[str, Path]:
    prefix = f"ternguard-{version}"
    wheels = sorted(dist.glob(prefix + "-*.whl"))
    sdists = sorted(dist.glob(prefix + ".tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise VerificationError(f"Expected exactly one {prefix} wheel and sdist in {dist}")
    return {wheels[0].name: wheels[0], sdists[0].name: sdists[0]}


def verify(index: str, version: str, dist: Path, output: Path, *, attempts: int = RETRIES,
           wait: int = RETRY_WAIT, opener=urllib.request.urlopen) -> list[Path]:
    expected = local_artifacts(dist, version)
    metadata_url = index_json_url(index, version)
    for attempt in range(attempts):
        try:
            metadata = json.loads(fetch(metadata_url, opener))
            files = {item["filename"]: item for item in metadata["urls"]}
            missing = expected.keys() - files.keys()
            if missing:
                raise VerificationError(f"Published version is missing exact artifact {sorted(missing)[0]}")
            break
        except (VerificationError, ValueError, KeyError, TypeError) as exc:
            if attempt + 1 == attempts:
                raise VerificationError(f"Published metadata unavailable or incomplete: {exc}") from exc
            time.sleep(wait)

    selected: dict[str, bytes] = {}
    for filename, local_path in expected.items():
        published = files[filename]
        digest = hashlib.sha256(local_path.read_bytes()).hexdigest()
        if published.get("digests", {}).get("sha256") != digest:
            raise VerificationError(f"Published SHA256 does not match local artifact {filename}")
        url = published.get("url")
        file_host = FILE_HOSTS[index]
        if not isinstance(url, str) or urlparse(url).scheme != "https" or urlparse(url).hostname != file_host:
            raise VerificationError(f"Published artifact URL is invalid for {filename}")
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                data = fetch(url, opener)
                if hashlib.sha256(data).hexdigest() == digest:
                    selected[filename] = data
                    break
                last_error = VerificationError(f"Downloaded SHA256 does not match local artifact {filename}")
            except VerificationError as exc:
                last_error = exc
            if attempt + 1 < attempts:
                time.sleep(wait)
        else:
            raise VerificationError(f"Could not verify {filename}: {last_error}")

    output.mkdir(parents=True, exist_ok=True)
    written = []
    for filename, data in selected.items():
        path = output / filename
        path.write_bytes(data)
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        paths = verify(args.index, args.version, args.dist, args.output)
    except (OSError, VerificationError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    for path in paths:
        print(f"Verified {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
