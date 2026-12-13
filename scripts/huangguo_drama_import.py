#!/usr/bin/env python3
"""把短剧库按「剧」导入账本：剧名、系列、标签与封面，一剧一行，不是一集一行。

判据只来自本机：目录名 `<剧名> [HG-<编号>]` 与同目录的 NFO／`封面.png`。写入走
`field_owners.write_owned_fields`（署名 `script:huangguo`），标签与系列实体按同一
来源记 `asset_entity`，封面走 `cover_artwork.install_cover`。默认只报计划；`--apply`
才写；`--revert` 按同一来源整批撤回。

标签落库时先过 `genre_taxonomy.map_genres`：词表里有的用规范名（`NTR` 写成
`绿帽NTR`），词表里没有的原样保留（`现代`、`职场`），不丢、不改写。
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from PIL import Image  # noqa: E402

from peach import content_words, settings_file  # noqa: E402
from peach.cover_artwork import install_cover  # noqa: E402
from peach.field_owners import write_owned_fields  # noqa: E402
from peach.genre_taxonomy import map_genres  # noqa: E402
from peach.library_nfo import read_nfo  # noqa: E402
from peach.western_artwork import artwork_key  # noqa: E402

SOURCE = "script:huangguo"
DRAMA_FOLDER = re.compile(r"^(?P<title>.+?)\s*\[HG-(?P<id>\d+)\]$")
COVER_NAME = content_words.COVER_FILENAME
MIN_SIDE = 200


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())


def drama_groups(connection) -> dict[tuple[str, str, str], list[dict]]:
    """按父目录分组，只认 `剧名 [HG-编号]` 的目录名。"""
    groups: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    rows = connection.execute(
        "SELECT id, path, code FROM asset WHERE medium='video' AND location='local' "
        "AND disposal IS NULL").fetchall()
    for asset_id, path, code in rows:
        folder = Path(path).parent
        match = DRAMA_FOLDER.match(folder.name)
        if match is None:
            continue
        groups[(match.group("title").strip(), match.group("id"), str(folder))].append(
            {"id": asset_id, "path": Path(path), "code": code})
    return groups


def drama_tags(episodes: list[dict]) -> list[str]:
    """取第一份读得懂的 NFO；读不出的剧按无标签处理并计数，不猜。"""
    for episode in sorted(episodes, key=lambda item: item["path"].name):
        nfo = episode["path"].with_suffix(".nfo")
        if not nfo.is_file():
            continue
        try:
            payload, _ = read_nfo(nfo)
        except (OSError, ValueError):
            continue
        mapped, leftovers = map_genres(payload.get("local_tags") or [])
        return list(dict.fromkeys([*mapped, *leftovers]))
    return []


def ensure_entity(connection, kind: str, name: str, *, key: str | None = None) -> int:
    """实体按 `normalized_name` 唯一；剧名用 `剧名 [HG-编号]` 作键，同名不同剧不合并。"""
    stamp = now()
    normalized = (key or name).strip().lower()
    connection.execute(
        "INSERT OR IGNORE INTO entity(kind,canonical_name,normalized_name,metadata_json,created_at,updated_at)"
        " VALUES(?,?,?, '{}', ?, ?)", (kind, name, normalized, stamp, stamp))
    return connection.execute(
        "SELECT id FROM entity WHERE kind=? AND normalized_name=?", (kind, normalized)
    ).fetchone()[0]


def link(connection, asset_id: int, entity_id: int, role: str) -> None:
    stamp = now()
    connection.execute(
        "INSERT OR IGNORE INTO asset_entity(asset_id,entity_id,role,source,confidence,metadata_json,"
        "first_seen_at,last_seen_at) VALUES(?,?,?,?,1.0,'{}',?,?)",
        (asset_id, entity_id, role, SOURCE, stamp, stamp))


def cover_payload(png: Path) -> tuple[bytes, tuple[int, int]] | None:
    try:
        with Image.open(png) as image:
            image = image.convert("RGB")
            if min(image.size) < MIN_SIDE:
                return None
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=92)
            return buffer.getvalue(), image.size
    except (OSError, ValueError):
        return None


def apply_drama(connection, cover_root: Path, title: str, drama_id: str, folder: Path,
                episodes: list[dict]) -> dict:
    tags = drama_tags(episodes)
    ids = [episode["id"] for episode in episodes]
    write_owned_fields(connection, ids, {"catalog_title": title, "series": title}, SOURCE)
    series_id = ensure_entity(connection, "series", title)
    for asset_id in ids:
        link(connection, asset_id, series_id, "series")
    for tag in tags:
        tag_id = ensure_entity(connection, "tag", tag)
        for asset_id in ids:
            link(connection, asset_id, tag_id, "tag")
    cover = None
    first = min(episodes, key=lambda item: item["path"].name)
    source_png = folder / COVER_NAME
    if source_png.is_file():
        prepared = cover_payload(source_png)
        if prepared is not None:
            payload, size = prepared
            key = artwork_key(first["id"], first["code"])
            target = Path(cover_root) / f"{key}.jpg"
            if not target.is_file():
                install_cover(target, key, payload, size,
                              evidence={"source": SOURCE, "source_url": str(source_png),
                                        "watermarked": False})
                cover = key
    return {"title": title, "episodes": len(ids), "tags": tags, "cover": cover}


def revert(connection, cover_root: Path) -> dict:
    """按来源整批撤回：实体关系、真相字段（只撤本脚本写的）与封面整组。

    封面按账本里的资产键反推（`artwork_key`），不依赖边车：没有番号的短剧封面键是
    `ASSET-ID-<id>`，撤得回来也就算得清楚。
    """
    owners = {"catalog_title", "series"}
    targets: list[tuple[int, str | None]] = []
    for asset_id, code, raw in connection.execute(
            "SELECT id, code, field_owners FROM asset WHERE COALESCE(field_owners,'')<>''").fetchall():
        try:
            owned = json.loads(raw or "{}")
        except ValueError:
            continue
        if not any(owned.get(field) == SOURCE for field in owners):
            continue
        mine = {field for field in owners if owned.get(field) == SOURCE}
        connection.execute("UPDATE asset SET " + ", ".join(f"{field}=NULL" for field in mine)
                           + " WHERE id=?", (asset_id,))
        remaining = {field: value for field, value in owned.items() if field not in mine}
        connection.execute("UPDATE asset SET field_owners=? WHERE id=?",
                           (json.dumps(remaining), asset_id))
        targets.append((asset_id, code))
    orphan_ids = [row[0] for row in connection.execute(
        "SELECT DISTINCT entity_id FROM asset_entity WHERE source=?", (SOURCE,))]
    removed = connection.execute("DELETE FROM asset_entity WHERE source=?", (SOURCE,)).rowcount
    dropped = 0
    for entity_id in orphan_ids:
        still = connection.execute("SELECT 1 FROM asset_entity WHERE entity_id=? LIMIT 1",
                                   (entity_id,)).fetchone()
        if still is None:
            dropped += connection.execute(
                "DELETE FROM entity WHERE id=? AND kind IN ('series','tag')", (entity_id,)).rowcount
    covers = 0
    for asset_id, code in targets:
        key = artwork_key(asset_id, code)
        for suffix in (".jpg", ".jpg.poster.json", ".jpg.face.json", ".jpg.scraping.json",
                       ".jpg.poster-crop.json", ".jpg.front.jpg"):
            path = Path(cover_root) / f"{key}{suffix}"
            if path.is_file():
                path.unlink()
                covers += 1
    return {"links_removed": removed, "assets_cleared": len(targets), "cover_files_removed": covers, "entities_dropped": dropped}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Import short-drama folders as series")
    parser.add_argument("--db", default="")
    parser.add_argument("--covers", default="")
    parser.add_argument("--root", default=r"D:\hg")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--revert", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args(argv)

    config = settings_file.active()
    db = Path(args.db) if args.db else config.directory("database") / "ledger.db"
    cover_root = Path(args.covers) if args.covers else config.directory("generated") / "covers"
    connection = sqlite3.connect(db, timeout=30)
    try:
        if args.revert:
            print("revert:", revert(connection, cover_root))
            connection.commit()
            return 0
        groups = drama_groups(connection)
        planned = sorted(groups.items())[: args.limit or None]
        total_episodes = sum(len(episodes) for _, episodes in planned)
        print(f"dramas={len(planned)} episodes={total_episodes} db={db}")
        if not args.apply:
            for (title, drama_id, folder), episodes in planned[:5]:
                print("  sample:", title, len(episodes), drama_tags(episodes))
            print("dry run: pass --apply to write")
            return 0
        tags_seen, covers = set(), 0
        for (title, drama_id, folder), episodes in planned:
            result = apply_drama(connection, cover_root, title, drama_id, Path(folder), episodes)
            tags_seen.update(result["tags"])
            covers += 1 if result["cover"] else 0
        connection.commit()
        print(f"applied dramas={len(planned)} distinct_tags={len(tags_seen)} covers={covers}")
        return 0
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())



