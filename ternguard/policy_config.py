"""Config-file backed safety policy loading.

Policies are defined by small JSON manifests plus editable text bodies. The
loader scans, in order:

1. ``TERNGUARD_POLICY_DIR`` when set
2. ``./policies`` from the current working directory
3. bundled defaults in ``ternguard/policy_configs``

External locations can override bundled policies without code changes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from . import paths
from .audit import utcnow_iso


@dataclass(frozen=True)
class PolicyDefinition:
    layer: str
    name: str
    version: str
    body: str
    description: str = ""
    source_path: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def policy_id(self) -> str:
        return f"{self.layer}:{self.name}@{self.version}"

    @property
    def sha256(self) -> str:
        """Content hash of the policy body, so an edit under an unchanged version is visible."""
        return hashlib.sha256((self.body or "").encode("utf-8")).hexdigest()


_BUILTIN_ROOT = Path(__file__).resolve().parent / "policy_configs"


def _file_created_at(path: Path) -> str:
    """Stand-in creation date for a manifest that never recorded one."""
    stat = path.stat()
    # Linux has no birth time; mtime is the closest available.
    timestamp = getattr(stat, "st_birthtime", None) or stat.st_mtime
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")


def _safe_filename(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", value).strip("._") or "policy"


_LAYERS = {"layer1", "layer2", "layer3", "responder"}

#: Parsed-manifest cache. Without it every ``list()`` re-globs each candidate
#: root, re-reads and re-parses every ``*.json`` manifest, and re-reads every
#: referenced body file — work that is identical across calls but was being
#: repeated on *every* template lookup (i.e. every substitution the responder
#: resolves, several times per blocked turn).
#:
#: Keyed by (layer, resolved roots) and validated against a cheap stat
#: signature of the manifest+body files, so an operator editing a policy on
#: disk still sees the change on the next call — the app's Configuration page
#: lists policies live and must not go stale. Only the read+parse is skipped,
#: never the freshness check.
_CACHE_LOCK = threading.Lock()
_DEFINITION_CACHE: dict[tuple[str, tuple[str, ...]], tuple[Any, list["PolicyDefinition"]]] = {}


def clear_policy_cache() -> None:
    """Drop every cached parse. Called on write, and available to callers that
    mutate policy files by some route this module can't see."""
    with _CACHE_LOCK:
        _DEFINITION_CACHE.clear()


def _directory_signature(layer_dirs: list[Path]) -> tuple:
    """Cheap staleness fingerprint for a layer's manifest and body files.

    Stats every ``*.json``/``*.md`` under each layer directory. A stat is far
    cheaper than the read+``json.loads``+body-read it guards, but still notices
    an edited manifest, an edited body, and an added or removed file — a
    directory mtime alone would miss content edits.
    """
    entries: list[tuple[str, int, int]] = []
    for layer_dir in layer_dirs:
        try:
            paths = sorted(list(layer_dir.glob("*.json")) + list(layer_dir.glob("*.md")))
        except OSError:
            continue
        for path in paths:
            try:
                stat = path.stat()
            except OSError:
                continue
            entries.append((str(path), stat.st_mtime_ns, stat.st_size))
    return tuple(entries)


def _normalise_layer(layer: str) -> str:
    layer = layer.strip().lower()
    if layer not in _LAYERS:
        raise ValueError(f"Unsupported policy layer {layer!r}")
    return layer


def split_policy_ref(name: str, version: Optional[str] = None) -> tuple[str, Optional[str]]:
    """Allow CLI/app references like ``default@2026-07``."""
    if "@" in name and version is None:
        base, ref_version = name.rsplit("@", 1)
        return base, ref_version
    return name, version


def _candidate_roots(policy_root: Optional[str | Path] = None) -> list[Path]:
    roots: list[Path] = []
    if policy_root is not None:
        roots.append(Path(policy_root))
    env_root = os.environ.get("TERNGUARD_POLICY_DIR")
    if env_root:
        roots.append(Path(env_root))
    roots.append(paths.policy_write_root())
    roots.append(_BUILTIN_ROOT)

    seen: set[Path] = set()
    unique: list[Path] = []
    for root in roots:
        resolved = root.expanduser()
        if resolved in seen:
            continue
        seen.add(resolved)
        unique.append(resolved)
    return unique


def default_policy_write_root(policy_root: Optional[str | Path] = None) -> Path:
    """Return the root used for new policy files created from the app."""
    if policy_root is not None:
        return Path(policy_root).expanduser()
    env_root = os.environ.get("TERNGUARD_POLICY_DIR")
    if env_root:
        return Path(env_root).expanduser()
    return paths.policy_write_root()


class PolicyRepository:
    """Load versioned policy definitions from JSON manifests."""

    def __init__(self, policy_root: Optional[str | Path] = None) -> None:
        self._policy_root = policy_root

    def _layer_dirs(self, layer: str) -> list[Path]:
        return [root / layer for root in _candidate_roots(self._policy_root)]

    def _iter_manifest_paths(self, layer: str) -> Iterable[Path]:
        layer = _normalise_layer(layer)
        for layer_dir in self._layer_dirs(layer):
            if not layer_dir.is_dir():
                continue
            yield from sorted(layer_dir.glob("*.json"))

    def _load_manifest(self, path: Path, expected_layer: str) -> PolicyDefinition:
        data = json.loads(path.read_text(encoding="utf-8"))
        layer = _normalise_layer(str(data.get("layer") or expected_layer))
        if layer != expected_layer:
            raise ValueError(f"Policy {path} declares layer {layer!r}, expected {expected_layer!r}")

        name = str(data.get("name") or data.get("id") or path.stem).strip()
        version = str(data.get("version") or "unversioned").strip()
        if not name:
            raise ValueError(f"Policy manifest {path} has no name")
        if not version:
            raise ValueError(f"Policy manifest {path} has no version")

        body = data.get("body") or data.get("policy")
        body_file = data.get("body_file")
        if body_file:
            body_path = (path.parent / str(body_file)).resolve()
            body = body_path.read_text(encoding="utf-8")
        if not isinstance(body, str) or not body.strip():
            raise ValueError(f"Policy manifest {path} must provide body or body_file")

        metadata = data.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        if isinstance(data.get("signal_state"), dict):
            metadata = {**metadata, "signal_state": data["signal_state"]}
        if not metadata.get("created_at"):
            metadata = {**metadata, "created_at": _file_created_at(path)}

        return PolicyDefinition(
            layer=layer,
            name=name,
            version=version,
            body=body.rstrip() + "\n",
            description=str(data.get("description") or ""),
            source_path=str(path),
            metadata=metadata,
        )

    def list(self, layer: str) -> list[PolicyDefinition]:
        layer = _normalise_layer(layer)
        layer_dirs = self._layer_dirs(layer)
        cache_key = (layer, tuple(str(d) for d in layer_dirs))
        signature = _directory_signature(layer_dirs)

        with _CACHE_LOCK:
            cached = _DEFINITION_CACHE.get(cache_key)
            if cached is not None and cached[0] == signature:
                # PolicyDefinition is a frozen dataclass, so handing out the
                # cached objects is safe; copy the list so a caller mutating
                # it can't corrupt the cache.
                return list(cached[1])

        definitions: dict[tuple[str, str], PolicyDefinition] = {}
        for path in self._iter_manifest_paths(layer):
            definition = self._load_manifest(path, layer)
            key = (definition.name, definition.version)
            definitions.setdefault(key, definition)
        result = sorted(
            definitions.values(),
            key=lambda p: (p.name, p.version),
        )

        with _CACHE_LOCK:
            _DEFINITION_CACHE[cache_key] = (signature, list(result))
        return list(result)

    def load(
        self,
        layer: str,
        name: str,
        version: Optional[str] = None,
    ) -> PolicyDefinition:
        layer = _normalise_layer(layer)
        name, version = split_policy_ref(name, version)
        matches = [p for p in self.list(layer) if p.name == name]
        if version is not None:
            for policy in matches:
                if policy.version == version:
                    return policy
            raise ValueError(f"Unknown {layer} policy {name!r} version {version!r}")
        if not matches:
            raise ValueError(f"Unknown {layer} policy {name!r}")
        for policy in matches:
            if policy.metadata.get("default") is True:
                return policy
        return sorted(matches, key=lambda p: p.version)[-1]


def save_policy_definition(
    layer: str,
    name: str,
    version: str,
    body: str,
    *,
    description: str = "",
    metadata: Optional[dict[str, Any]] = None,
    source_path: Optional[str | Path] = None,
    policy_root: Optional[str | Path] = None,
) -> PolicyDefinition:
    """Create or update a manifest-backed policy definition."""
    layer = _normalise_layer(layer)
    name = name.strip()
    version = version.strip()
    body = body.rstrip() + "\n"
    if not name:
        raise ValueError("Policy name is required")
    if not version:
        raise ValueError("Policy version is required")
    if not body.strip():
        raise ValueError("Policy body is required")

    manifest_path: Path
    if source_path and Path(source_path).suffix == ".json":
        manifest_path = Path(source_path)
    else:
        stem = f"{_safe_filename(name)}__{_safe_filename(version)}"
        manifest_path = default_policy_write_root(policy_root) / layer / f"{stem}.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    body_filename = f"{manifest_path.stem}.md"
    existing_metadata: dict[str, Any] = {}
    existing_created_at: Optional[str] = None
    if manifest_path.exists():
        existing_created_at = _file_created_at(manifest_path)
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = {}
        body_filename = str(existing.get("body_file") or body_filename)
        if isinstance(existing.get("metadata"), dict):
            existing_metadata = dict(existing["metadata"])
        existing_created_at = existing_metadata.get("created_at") or existing_created_at

    merged_metadata = dict(existing_metadata)
    if metadata:
        merged_metadata.update(metadata)
    now = utcnow_iso()
    # Edits never move the original creation date, even if the caller passes one.
    merged_metadata["created_at"] = existing_created_at or merged_metadata.get("created_at") or now
    merged_metadata["updated_at"] = now
    merged_metadata["user_modified_at"] = now

    body_path = manifest_path.parent / body_filename
    # Same bytes on every platform; Windows would turn a textarea's CRLF into CR CR LF.
    body_path.write_text(body, encoding="utf-8", newline="\n")
    payload = {
        "layer": layer,
        "name": name,
        "version": version,
        "description": description,
        "body_file": body_filename,
        "metadata": merged_metadata,
    }
    manifest_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    # Belt-and-braces: the stat signature would catch this anyway, but a write
    # and a re-read inside the same mtime granularity window might not differ.
    clear_policy_cache()
    return PolicyRepository(policy_root).load(layer, name, version)


def load_policy_definition(
    layer: str,
    name: str,
    version: Optional[str] = None,
    *,
    policy_root: Optional[str | Path] = None,
) -> PolicyDefinition:
    return PolicyRepository(policy_root).load(layer, name, version)


def load_policy(
    layer: str,
    name: str,
    version: Optional[str] = None,
    *,
    policy_root: Optional[str | Path] = None,
) -> str:
    return load_policy_definition(layer, name, version, policy_root=policy_root).body


def list_policy_definitions(
    layer: str,
    *,
    policy_root: Optional[str | Path] = None,
) -> list[PolicyDefinition]:
    return PolicyRepository(policy_root).list(layer)


def matching_l2_policy(l1_policy: str) -> str:
    """Choose the matching grade band unless the caller supplies an L2 override."""
    name, _ = split_policy_ref(l1_policy)
    return {
        "ternguard_l1_grades_3_5": "grades_3_5_multiturn",
        "ternguard_l1_grades_6_8": "grades_6_8_multiturn",
    }.get(name, "k8_multiturn")


def matching_l1_reply_policy(l1_policy: str) -> str:
    """The assistant-side policy paired with an L1 user policy, by name."""
    name, _ = split_policy_ref(l1_policy)
    return {
        "ternguard_l1_k8": "ternguard_l1_reply_k8",
        "ternguard_l1_grades_3_5": "ternguard_l1_reply_grades_3_5",
        "ternguard_l1_grades_6_8": "ternguard_l1_reply_grades_6_8",
        "ternguard_l1_hs": "ternguard_l1_reply_hs",
    }.get(name, "ternguard_l1_reply")
