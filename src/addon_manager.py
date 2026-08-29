"""AddonManager: install .mcaddon/.mcpack add-ons into a server's world.

An .mcaddon is a zip containing one or more packs; an .mcpack is a zip
containing a single pack. Each pack has a manifest.json whose module types
say whether it is a behavior pack or a resource pack. Installing means:

  1. extract the pack into <server>/behavior_packs/ or <server>/resource_packs/
  2. register its uuid + version in the world's world_behavior_packs.json /
     world_resource_packs.json (this is what activates it for the world)

The dedicated server only reads these files at startup, so a running server
must be restarted for changes to take effect.
"""

from __future__ import annotations

import io
import json
import logging
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from src.server_instance import ServerInstance

logger = logging.getLogger(__name__)

# manifest module types → pack kind. "world_template" and "skin_pack" exist
# in the wild but cannot be used by a dedicated server world.
_BEHAVIOR_MODULE_TYPES = {"data", "script", "javascript"}
_RESOURCE_MODULE_TYPES = {"resources", "client_data"}

_PACK_DIRS = {"behavior": "behavior_packs", "resource": "resource_packs"}
_WORLD_PACK_FILES = {
    "behavior": "world_behavior_packs.json",
    "resource": "world_resource_packs.json",
}

_DEFAULT_LEVEL_NAME = "Bedrock level"
_MAX_NESTED_DEPTH = 3


@dataclass
class Pack:
    """One pack parsed out of an add-on archive."""

    uuid: str
    version: list[int]
    name: str
    kind: str  # "behavior" | "resource"
    zip_prefix: str = ""  # directory prefix of this pack inside its archive
    members: list[str] = field(default_factory=list)


class AddonError(Exception):
    """A problem with the add-on file or the server's pack state."""


class AddonManager:
    # --- Public API ---

    def install(self, server: ServerInstance, addon_path: Path) -> list[dict]:
        """Install every pack in an .mcaddon/.mcpack file. Returns per-pack results."""
        if not zipfile.is_zipfile(addon_path):
            raise AddonError(f"{addon_path} is not a zip archive (.mcaddon/.mcpack)")

        results: list[dict] = []
        with zipfile.ZipFile(addon_path) as zf:
            self._install_from_zip(server, zf, results, depth=0)
        if not results:
            raise AddonError(
                "No installable packs found: the archive contains no manifest.json "
                "for a behavior or resource pack"
            )
        return results

    def list_addons(self, server: ServerInstance) -> list[dict]:
        """Packs registered in the world's pack files, with names resolved from disk."""
        packs_on_disk = self._scan_pack_dirs(server)
        rows: list[dict] = []
        for kind in ("behavior", "resource"):
            for entry in self._read_world_packs(server, kind):
                pack_id = entry.get("pack_id", "")
                on_disk = packs_on_disk.get(pack_id)
                rows.append({
                    "pack_id": pack_id,
                    "version": entry.get("version", []),
                    "type": kind,
                    "name": on_disk["name"] if on_disk else "(pack files missing)",
                    "directory": on_disk["directory"] if on_disk else "",
                })
        return rows

    def remove(self, server: ServerInstance, identifier: str) -> dict:
        """Unregister a pack (by uuid or name) from the world and delete its files."""
        matches = [
            row for row in self.list_addons(server)
            if identifier == row["pack_id"] or identifier.lower() == row["name"].lower()
        ]
        if not matches:
            raise AddonError(
                f"No installed add-on matches '{identifier}'. "
                "Use 'bedmin addon list' to see installed packs."
            )
        if len(matches) > 1 and identifier != matches[0]["pack_id"]:
            ids = ", ".join(f"{m['pack_id']} ({m['type']})" for m in matches)
            raise AddonError(
                f"'{identifier}' matches more than one pack ({ids}); remove by uuid instead."
            )

        removed = matches[0]
        self._unregister_pack(server, removed["type"], removed["pack_id"])
        if removed["directory"]:
            pack_dir = Path(removed["directory"])
            base = (server.path / _PACK_DIRS[removed["type"]]).resolve()
            if base in pack_dir.resolve().parents:
                shutil.rmtree(pack_dir, ignore_errors=True)
        logger.info(
            "Removed %s pack '%s' (%s) from server '%s'",
            removed["type"], removed["name"], removed["pack_id"], server.name,
        )
        return removed

    # --- Archive parsing ---

    def _install_from_zip(
        self, server: ServerInstance, zf: zipfile.ZipFile, results: list[dict], depth: int
    ) -> None:
        names = zf.namelist()

        for pack in self._find_packs(zf, names):
            results.append(self._install_pack(server, zf, pack))

        # .mcaddon files often hold nested .mcpack zips rather than plain dirs
        if depth >= _MAX_NESTED_DEPTH:
            return
        for member in names:
            if member.lower().endswith((".mcpack", ".mcaddon", ".zip")):
                data = zf.read(member)
                if not zipfile.is_zipfile(io.BytesIO(data)):
                    continue
                with zipfile.ZipFile(io.BytesIO(data)) as nested:
                    self._install_from_zip(server, nested, results, depth + 1)

    def _find_packs(self, zf: zipfile.ZipFile, names: list[str]) -> list[Pack]:
        """Parse each directory in the archive that directly contains a manifest.json."""
        manifest_dirs = [
            m[: -len("manifest.json")]
            for m in names
            if m.lower().endswith("manifest.json") and "__macosx" not in m.lower()
        ]
        # A manifest nested inside another pack's tree isn't a separate pack
        manifest_dirs = [
            d for d in manifest_dirs
            if not any(d != other and d.startswith(other) for other in manifest_dirs)
        ]

        packs: list[Pack] = []
        for prefix in manifest_dirs:
            try:
                manifest = _parse_manifest(zf.read(prefix + "manifest.json"))
            except (KeyError, ValueError) as exc:
                logger.warning("Skipping unreadable manifest under '%s': %s", prefix, exc)
                continue
            kind = _pack_kind(manifest)
            if kind is None:
                logger.warning(
                    "Skipping pack '%s': not a behavior or resource pack "
                    "(dedicated servers cannot use skin packs or world templates)",
                    manifest.get("name") or prefix or "?",
                )
                continue
            packs.append(Pack(
                uuid=manifest["uuid"],
                version=manifest["version"],
                name=manifest["name"],
                kind=kind,
                zip_prefix=prefix,
                members=[n for n in names if n.startswith(prefix) and not n.endswith("/")],
            ))
        return packs

    # --- Installation ---

    def _install_pack(self, server: ServerInstance, zf: zipfile.ZipFile, pack: Pack) -> dict:
        dest = self._pack_destination(server, pack)
        replaced = dest.exists()
        if replaced:
            shutil.rmtree(dest)
        dest.mkdir(parents=True)

        for member in pack.members:
            relative = member[len(pack.zip_prefix):]
            target = dest / relative
            # zip-slip guard: refuse members that escape the pack directory
            if not target.resolve().is_relative_to(dest.resolve()):
                raise AddonError(f"Archive member escapes pack directory: {member!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(member))

        self._register_pack(server, pack)
        logger.info(
            "Installed %s pack '%s' v%s into %s",
            pack.kind, pack.name, ".".join(map(str, pack.version)), dest,
        )
        return {
            "name": pack.name,
            "pack_id": pack.uuid,
            "version": pack.version,
            "type": pack.kind,
            "directory": str(dest),
            "replaced": replaced,
        }

    def _pack_destination(self, server: ServerInstance, pack: Pack) -> Path:
        """Directory to extract into: reuse the dir already holding this uuid,
        else a sanitized pack name (suffixed if a different pack owns that name)."""
        base = server.path / _PACK_DIRS[pack.kind]
        existing = self._scan_pack_dirs(server).get(pack.uuid)
        if existing and existing["kind"] == pack.kind:
            return Path(existing["directory"])

        safe = re.sub(r"[^A-Za-z0-9._ -]+", "_", pack.name).strip(" .") or pack.uuid
        dest = base / safe
        if dest.exists():
            dest = base / f"{safe}-{pack.uuid[:8]}"
        return dest

    # --- World pack registration ---

    def world_dir(self, server: ServerInstance) -> Path:
        return server.path / "worlds" / self._level_name(server)

    def _level_name(self, server: ServerInstance) -> str:
        try:
            for line in server.server_properties.read_text().splitlines():
                if line.startswith("level-name="):
                    return line.split("=", 1)[1].strip() or _DEFAULT_LEVEL_NAME
        except OSError:
            pass
        return _DEFAULT_LEVEL_NAME

    def _world_packs_file(self, server: ServerInstance, kind: str) -> Path:
        return self.world_dir(server) / _WORLD_PACK_FILES[kind]

    def _read_world_packs(self, server: ServerInstance, kind: str) -> list[dict]:
        path = self._world_packs_file(server, kind)
        try:
            data = json.loads(path.read_text())
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _register_pack(self, server: ServerInstance, pack: Pack) -> None:
        entries = self._read_world_packs(server, pack.kind)
        for entry in entries:
            if entry.get("pack_id") == pack.uuid:
                entry["version"] = pack.version
                break
        else:
            entries.append({"pack_id": pack.uuid, "version": pack.version})
        path = self._world_packs_file(server, pack.kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entries, indent=2) + "\n")

    def _unregister_pack(self, server: ServerInstance, kind: str, pack_id: str) -> None:
        entries = [
            e for e in self._read_world_packs(server, kind) if e.get("pack_id") != pack_id
        ]
        self._world_packs_file(server, kind).write_text(json.dumps(entries, indent=2) + "\n")

    # --- Disk scanning ---

    def _scan_pack_dirs(self, server: ServerInstance) -> dict[str, dict]:
        """Map pack uuid → {name, directory, kind} for every pack on disk."""
        found: dict[str, dict] = {}
        for kind, dirname in _PACK_DIRS.items():
            base = server.path / dirname
            if not base.is_dir():
                continue
            for pack_dir in base.iterdir():
                manifest_path = pack_dir / "manifest.json"
                if not manifest_path.is_file():
                    continue
                try:
                    manifest = _parse_manifest(manifest_path.read_bytes())
                except (KeyError, ValueError, OSError):
                    continue
                found[manifest["uuid"]] = {
                    "name": manifest["name"],
                    "directory": str(pack_dir),
                    "kind": kind,
                }
        return found


# --- Manifest helpers ---

def _parse_manifest(raw: bytes) -> dict:
    """Return {uuid, version, name, modules} from manifest.json bytes.

    Manifests in the wild often carry a BOM, // comments, or trailing commas,
    so fall back to a lenient parse before giving up.
    """
    text = raw.decode("utf-8-sig", errors="replace")
    try:
        data = json.loads(text)
    except ValueError:
        cleaned = re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE)
        cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
        data = json.loads(cleaned)  # raises ValueError if still broken

    header = data.get("header") or {}
    uuid = header.get("uuid")
    if not uuid or not isinstance(uuid, str):
        raise KeyError("manifest header has no uuid")
    return {
        "uuid": uuid.lower(),
        "version": _coerce_version(header.get("version")),
        "name": _clean_pack_name(header.get("name") or uuid),
        "modules": data.get("modules") or [],
    }


def _pack_kind(manifest: dict) -> str | None:
    types = {
        str(m.get("type", "")).lower()
        for m in manifest["modules"]
        if isinstance(m, dict)
    }
    if types & _BEHAVIOR_MODULE_TYPES:
        return "behavior"
    if types & _RESOURCE_MODULE_TYPES:
        return "resource"
    return None


def _coerce_version(value) -> list[int]:
    """Normalize a manifest version ([1,2,3] or "1.2.3") to the 3-int list
    that world_*_packs.json requires."""
    parts: list[int] = []
    if isinstance(value, list):
        parts = [int(v) for v in value if isinstance(v, (int, float))]
    elif isinstance(value, str):
        for chunk in value.split("."):
            digits = re.match(r"\d+", chunk.strip())
            if not digits:
                break
            parts.append(int(digits.group()))
    parts = (parts + [0, 0, 0])[:3]
    return parts if any(parts) else [1, 0, 0]


def _clean_pack_name(name: str) -> str:
    """Strip Minecraft formatting codes (§x) and localization placeholders."""
    cleaned = re.sub(r"§.", "", name).strip()
    return cleaned or name
