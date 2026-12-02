from __future__ import annotations

from difflib import SequenceMatcher
import logging
from pathlib import Path
import re
from typing import Any, Dict, Iterable
from urllib.parse import urlparse

from .utils.paths import normalize_input_path, normalize_model_path
from .utils.scan import extract_urls, iter_string_leaves

MODEL_EXTS = {".safetensors", ".ckpt", ".pt", ".pth", ".onnx"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\((https?://[^)]+)\)")
TRAILING_URL_CHARS = ")]},.'\">"
CATALOG_KEYS = {"models", "available_models", "model_list", "choices"}
CATALOG_DICT_KEYS = {"name", "title", "path", "url", "directory"}
SKIP_LOG_LIMIT = 20

logger = logging.getLogger(__name__)


def _match_extension(value: str, exts: Iterable[str]) -> bool:
    lowered = value.lower()
    if "://" in lowered:
        lowered = urlparse(lowered).path
    else:
        lowered = lowered.split("?")[0].split("#")[0]
    return any(lowered.endswith(ext) for ext in exts)


def _basename_from_url(url: str) -> str:
    parsed = urlparse(url)
    return Path(parsed.path).name


def _clean_url(url: str) -> str:
    cleaned = url.strip()
    while cleaned and cleaned[-1] in TRAILING_URL_CHARS:
        cleaned = cleaned[:-1]
    return cleaned


def _append_unique(items: list[str], seen: set[str], value: str) -> None:
    if value and value not in seen:
        items.append(value)
        seen.add(value)


def _extract_urls(strings: Iterable[str]) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for item in strings:
        for match in MARKDOWN_LINK_RE.findall(item):
            cleaned = _clean_url(match)
            _append_unique(urls, seen, cleaned)
        for match in extract_urls([item]):
            cleaned = _clean_url(match)
            _append_unique(urls, seen, cleaned)
    return urls


def _similar_model_name(expected: str, candidate: str) -> float:
    expected_stem = Path(expected).stem.lower()
    candidate_stem = Path(candidate).stem.lower()
    if expected_stem in candidate_stem or candidate_stem in expected_stem:
        return 1.0
    return SequenceMatcher(None, expected_stem, candidate_stem).ratio()


def _path_to_str(path: tuple[Any, ...]) -> str:
    if not path:
        return "$"
    parts: list[str] = []
    for part in path:
        if isinstance(part, int):
            parts.append(f"[{part}]")
        else:
            if not parts:
                parts.append(str(part))
            else:
                parts.append(f".{part}")
    return "".join(parts)


def _looks_like_model_catalog(value: Any) -> bool:
    if not isinstance(value, list) or len(value) <= 1:
        return False
    if not all(isinstance(item, dict) for item in value):
        return False
    for item in value:
        if not any(key in item for key in CATALOG_DICT_KEYS):
            return False
        candidates = []
        for key in ("name", "title", "path"):
            candidate = item.get(key)
            if isinstance(candidate, str):
                candidates.append(candidate)
        url = item.get("url")
        if isinstance(url, str):
            candidates.append(url)
        if any(_match_extension(candidate, MODEL_EXTS) for candidate in candidates):
            return True
    return False


def analyze_workflow(workflow: Dict[str, Any]) -> Dict[str, Any]:
    nodes = workflow.get("nodes", []) or []
    custom_nodes: list[dict[str, Any]] = []
    seen_custom = set()
    model_entries: list[dict[str, Any]] = []

    for node in nodes:
        node_type = node.get("type")
        props = node.get("properties") or {}
        models = props.get("models") or []
        cnr_id = props.get("cnr_id")
        aux_id = props.get("aux_id")
        ref = props.get("ver")

        for model in models:
            if isinstance(model, dict):
                model_entries.append(
                    {
                        "name": model.get("name"),
                        "url": model.get("url"),
                        "directory": model.get("directory"),
                    }
                )

        if cnr_id and cnr_id != "comfy-core":
            key = ("cnr", cnr_id)
            if key not in seen_custom:
                custom_nodes.append(
                    {
                        "source_kind": "cnr",
                        "cnr_id": cnr_id,
                        "ref": ref,
                        "node_type": node_type,
                    }
                )
                seen_custom.add(key)
        elif aux_id:
            key = ("aux", aux_id)
            if key not in seen_custom:
                custom_nodes.append(
                    {
                        "source_kind": "aux",
                        "aux_id": aux_id,
                        "ref": ref,
                        "node_type": node_type,
                    }
                )
                seen_custom.add(key)

    skipped_catalog_entries = 0
    skipped_catalog_logged = 0

    def should_skip_path(path: tuple[Any, ...], value: Any) -> bool:
        nonlocal skipped_catalog_entries, skipped_catalog_logged
        reason = None
        if path and isinstance(path[-1], str):
            key = path[-1]
            if key == "models" and len(path) >= 2 and path[-2] == "properties":
                reason = "catalog key 'models' under properties"
            elif key in CATALOG_KEYS - {"models"}:
                reason = f"catalog key '{key}'"
        if reason is None and _looks_like_model_catalog(value):
            reason = "catalog-like list"
        if reason:
            skipped_catalog_entries += 1
            if skipped_catalog_logged < SKIP_LOG_LIMIT:
                logger.debug(
                    "Skipping catalog entries at %s: %s",
                    _path_to_str(path),
                    reason,
                )
                skipped_catalog_logged += 1
            return True
        return False

    string_values: list[str] = []
    string_traces: list[tuple[str, tuple[Any, ...]]] = []
    for item, path in iter_string_leaves(
        workflow,
        collect_trace=True,
        skip_paths=should_skip_path,
    ):
        string_values.append(item)
        string_traces.append((item, path))

    artifacts: list[str] = []
    seen_artifacts: set[str] = set()
    artifact_sources: dict[str, list[str]] = {}
    for item, path in string_traces:
        if _match_extension(item, MODEL_EXTS):
            normalized = normalize_model_path(item)
            if not normalized:
                continue
            _append_unique(artifacts, seen_artifacts, normalized)
            artifact_sources.setdefault(normalized, []).append(_path_to_str(path))
    artifacts = sorted(artifacts)
    inputs: list[str] = []
    for item in string_values:
        if _match_extension(item, VIDEO_EXTS) or _match_extension(item, IMAGE_EXTS):
            normalized = normalize_input_path(item)
            if normalized:
                inputs.append(normalized)
    inputs = sorted(set(inputs))

    urls = _extract_urls(string_values)
    for entry in model_entries:
        url = entry.get("url")
        if isinstance(url, str):
            urls.append(_clean_url(url))
    seen_urls: set[str] = set()
    artifact_urls: list[str] = []
    for url in urls:
        if _match_extension(url, MODEL_EXTS):
            _append_unique(artifact_urls, seen_urls, url)

    artifacts_set = set(artifacts)
    artifact_by_basename: dict[str, list[str]] = {}
    for item in artifacts:
        artifact_by_basename.setdefault(Path(item).name, []).append(item)
    matched_urls: dict[str, str] = {}
    url_by_basename: dict[str, str] = {}
    for url in artifact_urls:
        basename = _basename_from_url(url)
        if basename:
            url_by_basename.setdefault(basename, url)
            if basename in artifacts_set:
                matched_urls[basename] = url
            elif basename in artifact_by_basename and len(artifact_by_basename[basename]) == 1:
                matched_urls[artifact_by_basename[basename][0]] = url

    artifact_directory_map: dict[str, str] = {}
    for entry in model_entries:
        name = entry.get("name")
        url = entry.get("url")
        directory = entry.get("directory")
        if isinstance(name, str) and isinstance(url, str):
            matched_urls.setdefault(name, url)
            matched_urls.setdefault(_basename_from_url(url), url)
        if isinstance(name, str) and isinstance(directory, str):
            artifact_directory_map[name] = directory

    system_deps: list[str] = []
    system_deps_detail: list[dict[str, str]] = []
    has_video_input = any(_match_extension(item, VIDEO_EXTS) for item in string_values)
    has_vhs = any(
        (node.get("type") or "").startswith("VHS_") for node in nodes
    )
    has_video_helper = any(
        entry.get("cnr_id") == "comfyui-videohelpersuite" or entry.get("aux_id") == "comfyui-videohelpersuite"
        for entry in custom_nodes
    )
    if has_video_input or has_vhs or has_video_helper:
        system_deps.append("ffmpeg")
        reasons = []
        if has_video_input:
            reasons.append("video input detected")
        if has_vhs:
            reasons.append("VHS_ node detected")
        if has_video_helper:
            reasons.append("VideoHelperSuite node detected")
        system_deps_detail.append({"name": "ffmpeg", "reason": ", ".join(reasons)})

    issues: list[dict[str, Any]] = []
    issue_keys: set[tuple[str, str, str]] = set()
    for artifact in artifacts:
        url = matched_urls.get(artifact)
        if url:
            url_basename = _basename_from_url(url)
            if url_basename and url_basename != artifact:
                score = _similar_model_name(artifact, url_basename)
                if score >= 0.65:
                    key = ("FILENAME_MISMATCH", artifact, url_basename)
                    if key not in issue_keys:
                        issues.append(
                            {
                                "code": "FILENAME_MISMATCH",
                                "severity": "warn",
                                "detail": (
                                    f"expected {artifact} but URL basename is {url_basename}"
                                ),
                                "suggestions": [
                                    "Rename file to expected name.",
                                    "Update workflow node to use URL basename.",
                                ],
                            }
                        )
                        issue_keys.add(key)
            continue

        best_match = None
        best_score = 0.0
        for basename, candidate_url in url_by_basename.items():
            score = _similar_model_name(artifact, basename)
            if score > best_score:
                best_score = score
                best_match = (basename, candidate_url)
        if best_match and best_score >= 0.65:
            basename, candidate_url = best_match
            matched_urls[artifact] = candidate_url
            key = ("FILENAME_MISMATCH", artifact, basename)
            if key not in issue_keys:
                issues.append(
                    {
                        "code": "FILENAME_MISMATCH",
                        "severity": "warn",
                        "detail": f"expected {artifact} but URL basename is {basename}",
                        "suggestions": [
                            "Rename file to expected name.",
                            "Update workflow node to use URL basename.",
                        ],
                    }
                )
                issue_keys.add(key)
        else:
            key = ("MODEL_URL_MISSING", artifact, "")
            if key not in issue_keys:
                issues.append(
                    {
                        "code": "MODEL_URL_MISSING",
                        "severity": "info",
                        "detail": f"No URL found for artifact {artifact}",
                    }
                )
                issue_keys.add(key)

    report = {
        "custom_nodes": custom_nodes,
        "artifacts": artifacts,
        "artifact_urls": artifact_urls,
        "inputs": inputs,
        "system_deps": system_deps,
        "system_deps_detail": system_deps_detail,
        "issues": issues,
        "stats": {
            "custom_nodes": len(custom_nodes),
            "artifacts": len(artifacts),
            "inputs": len(inputs),
            "artifact_urls": len(artifact_urls),
            "skipped_catalog_entries": skipped_catalog_entries,
        },
        "artifact_sources": artifact_sources,
    }

    report["artifact_url_map"] = matched_urls
    if artifact_directory_map:
        report["artifact_directory_map"] = artifact_directory_map

    return report
