"""Built-in and user-added local GGUF models for CodeChat."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from paths import data_root, is_network_path, resolve_llm_root


BUILTIN_IDS = ("ornith-uncensored", "unbound-v2")
_ID_RE = re.compile(r"[^a-z0-9._-]+")


def catalog_path() -> Path:
    return data_root() / "models.json"


def list_models() -> List[Dict[str, Any]]:
    return [_public_row(record) for record in _all_records()]


def get_model(model_id: str) -> Dict[str, Any]:
    wanted = str(model_id or "").strip()
    for record in _all_records():
        if record["id"] == wanted:
            return dict(record)
    raise KeyError(f"Unknown model: {wanted}")


def add_model(path, label: Optional[str] = None, mmproj=None) -> Dict[str, Any]:
    model_path = _require_local_gguf(path, "Model")
    proj_path = _require_local_gguf(mmproj, "Vision projector") if mmproj else None
    records = _read_user_records()
    existing_ids = {item["id"] for item in _builtin_records()} | {item["id"] for item in records}
    model_id = _unique_id(_slug(label or model_path.stem), existing_ids)
    row = {
        "id": model_id,
        "label": (label or model_path.stem).strip() or model_path.stem,
        "path": str(model_path),
        "mmproj": str(proj_path) if proj_path else None,
    }
    records.append(row)
    _write_user_records(records)
    return _public_row(_user_record(row))


def remove_model(model_id: str) -> None:
    wanted = str(model_id or "").strip()
    if wanted in BUILTIN_IDS:
        raise ValueError(f"Built-in model {wanted} cannot be removed")
    records = _read_user_records()
    kept = [item for item in records if item.get("id") != wanted]
    if len(kept) == len(records):
        raise KeyError(f"Unknown model: {wanted}")
    _write_user_records(kept)


def catalog_paths() -> List[Path]:
    paths = []
    for record in _all_records():
        paths.append(Path(record["path"]))
        if record.get("mmproj"):
            paths.append(Path(record["mmproj"]))
    return paths


def find_by_file(path: Path) -> Optional[Dict[str, Any]]:
    target = _normalize_existing(path)
    if target is None:
        return None
    for record in _all_records():
        candidate = _normalize_existing(Path(record["path"]))
        if candidate is not None and _same_file(candidate, target):
            return dict(record)
    return None


def _all_records() -> List[Dict[str, Any]]:
    rows = _builtin_records()
    seen = {row["id"] for row in rows}
    for item in _read_user_records():
        record = _user_record(item)
        if record["id"] in seen:
            continue
        rows.append(record)
        seen.add(record["id"])
    return rows


def _builtin_records() -> List[Dict[str, Any]]:
    llm_root = resolve_llm_root()
    return [
        {
            "id": "ornith-uncensored",
            "label": "Ornith",
            "alias": "ornith-uncensored",
            "path": str(Path(os.getenv(
                "ORNITH_MODEL_PATH",
                str(llm_root / "models" / "ornith-1.5-9b-uncensored" / "Ornith-1.5-9B-Uncensored-Q4_K_M.gguf"),
            ))),
            "kind": "dense",
            "mmproj": str(Path(os.getenv(
                "ORNITH_MMPROJ_PATH",
                str(llm_root / "models" / "ornith-1.5-9b-uncensored" / "mmproj-Ornith-1.5-9B-BF16.gguf"),
            ))),
            "builtin": True,
            "available": Path(os.getenv(
                "ORNITH_MODEL_PATH",
                str(llm_root / "models" / "ornith-1.5-9b-uncensored" / "Ornith-1.5-9B-Uncensored-Q4_K_M.gguf"),
            )).is_file(),
        },
        {
            "id": "unbound-v2",
            "label": "Qwen4",
            "alias": "unbound-v2",
            "path": str(Path(os.getenv(
                "LLAMA_MODEL_PATH",
                str(llm_root / "models" / "unbound-iq4xs" / "IQ4_XS" / "Qwen4-35B-A3B-Unbound-IQ4_XS-00001-of-00002.gguf"),
            ))),
            "kind": "qwen4-moe",
            "mmproj": str(Path(os.getenv(
                "QWEN4_MMPROJ_PATH",
                str(llm_root / "models" / "unbound-iq4xs" / "mmproj-Q8_0.gguf"),
            ))),
            "builtin": True,
            "available": Path(os.getenv(
                "LLAMA_MODEL_PATH",
                str(llm_root / "models" / "unbound-iq4xs" / "IQ4_XS" / "Qwen4-35B-A3B-Unbound-IQ4_XS-00001-of-00002.gguf"),
            )).is_file(),
        },
    ]


def _user_record(item: Dict[str, Any]) -> Dict[str, Any]:
    path = Path(str(item.get("path") or ""))
    mmproj = item.get("mmproj")
    return {
        "id": str(item.get("id") or ""),
        "label": str(item.get("label") or path.stem or item.get("id") or "model"),
        "alias": str(item.get("id") or ""),
        "path": str(path),
        "kind": "dense",
        "mmproj": str(mmproj) if mmproj else None,
        "builtin": False,
        "available": path.is_file(),
    }


def _public_row(record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": record["id"],
        "label": record["label"],
        "path": record["path"],
        "mmproj": record.get("mmproj"),
        "available": bool(record.get("available")),
        "builtin": bool(record.get("builtin")),
    }


def _read_user_records() -> List[Dict[str, Any]]:
    path = catalog_path()
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = payload.get("models") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return []
    cleaned = []
    for item in rows:
        if isinstance(item, dict) and item.get("id") and item.get("path"):
            cleaned.append(item)
    return cleaned


def _write_user_records(records: List[Dict[str, Any]]) -> None:
    path = catalog_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"models": records}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _require_local_gguf(path, kind: str) -> Path:
    raw = str(path or "").strip()
    if not raw:
        raise ValueError(f"{kind} path is required")
    if _is_network_path(raw):
        raise ValueError(f"{kind} path must be a local file, not a network share: {raw}")
    candidate = Path(raw).expanduser()
    if not candidate.is_file():
        raise ValueError(f"{kind} file not found: {candidate}")
    resolved = candidate.resolve()
    if _is_network_path(str(resolved)):
        raise ValueError(f"{kind} path must be a local file, not a network share: {resolved}")
    if resolved.suffix.lower() != ".gguf":
        raise ValueError(f"{kind} must be a .gguf file: {resolved}")
    return resolved


def _is_network_path(raw: str) -> bool:
    return is_network_path(raw)


def _normalize_existing(path: Path) -> Optional[Path]:
    try:
        if path.is_file():
            return path.resolve()
    except OSError:
        return None
    return None


def _same_file(left: Path, right: Path) -> bool:
    if os.name == "nt":
        return os.path.normcase(str(left)) == os.path.normcase(str(right))
    return left == right


def _slug(value: str) -> str:
    slug = _ID_RE.sub("-", str(value or "").strip().lower()).strip("-._")
    return slug or "model"


def _unique_id(base: str, existing: set) -> str:
    if base not in existing:
        return base
    index = 2
    while f"{base}-{index}" in existing:
        index += 1
    return f"{base}-{index}"
