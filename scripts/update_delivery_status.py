#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def resolve_manifest_path(data_root: Path, latest: Dict[str, Any]) -> Path:
    """Resolve the latest manifest, re-rooting a stale absolute path.

    Run records store absolute paths. If the data root moved (e.g. the Obsidian
    vault relocated from iCloud to Nutstore), latest-run.json can still name the
    old location. Fall back to the canonical data_root/run-records/<day>/<run_id>
    path instead of failing.
    """
    recorded = Path(str(latest.get("manifest") or ""))
    if str(recorded) and recorded.exists():
        return recorded
    day = str(latest.get("day") or "").strip()
    run_id = str(latest.get("run_id") or "").strip()
    if day and run_id:
        canonical = data_root / "run-records" / day / f"{run_id}.json"
        if canonical.exists():
            return canonical
    return recorded


def main() -> None:
    default_data_root = os.path.expanduser(os.environ.get("RSS_BREW_DATA_ROOT") or "~/rss-brew-data")
    ap = argparse.ArgumentParser(description="Update RSS-Brew delivery state without mutating pipeline state")
    ap.add_argument("--data-root", default=default_data_root)
    ap.add_argument("--status", required=True, choices=["sent", "failed", "pending"])
    ap.add_argument("--message", default="")
    args = ap.parse_args()

    data_root = Path(args.data_root)
    latest = read_json(data_root / "run-records" / "latest-run.json", {})
    manifest_path = resolve_manifest_path(data_root, latest if isinstance(latest, dict) else {})
    if not manifest_path.exists():
        raise SystemExit("No latest manifest found")

    manifest: Dict[str, Any] = read_json(manifest_path, {})
    if not isinstance(manifest, dict):
        raise SystemExit("Invalid manifest")

    # Keep pipeline state unchanged; delivery is tracked separately.
    manifest["delivery_status"] = args.status
    manifest["delivery_updated_at"] = datetime.now(timezone.utc).isoformat()
    if args.message:
        manifest["delivery_note"] = args.message
    write_json(manifest_path, manifest)

    delivery_state_path = data_root / "run-records" / manifest.get("day", "unknown") / "delivery-state.json"
    write_json(
        delivery_state_path,
        {
            "day": manifest.get("day"),
            "run_id": manifest.get("run_id"),
            "pipeline_status": manifest.get("status"),
            "delivery_status": manifest.get("delivery_status"),
            "updated_at": manifest.get("delivery_updated_at"),
            "note": manifest.get("delivery_note", ""),
        },
    )

    print(f"[delivery] updated {manifest_path} -> {args.status}")


if __name__ == "__main__":
    main()
