#!/usr/bin/env python3
"""把短剧库按「剧」导入账本：剧名、系列、标签与封面，一剧一行，不是一集一行。

判据与登记新集时的自动并剧是同一份（`peach.huangguo_import`）：目录名
`<剧名> [HG-<编号>]` 与同目录的 NFO／`封面.png`。写入走
`field_owners.write_owned_fields`（署名 `script:huangguo`），标签与系列实体按同一来源记
`asset_entity`，封面走 `cover_artwork.install_cover`。默认只报计划；`--apply` 才写；
`--revert` 按同一来源整批撤回。
"""
from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from PIL import Image  # noqa: E402

from peach import content_words, huangguo_import, settings_file  # noqa: E402
from peach.cover_artwork import install_cover  # noqa: E402
from peach.western_artwork import artwork_key  # noqa: E402

SOURCE = huangguo_import.SOURCE
COVER_NAME = content_words.COVER_FILENAME
MIN_SIDE = 200


def install_cover_for(cover_root: Path, drama: huangguo_import.Drama) -> str:
    """同目录的 `封面.png` 装成这部剧的封面；已有封面不动。"""
    first_id, first_path, first_code = min(drama.episodes, key=lambda item: Path(item[1]).name)
    source_png = Path(drama.folder) / COVER_NAME
    if not source_png.is_file():
        return ""
    try:
        with Image.open(source_png) as image:
            image = image.convert("RGB")
            if min(image.size) < MIN_SIDE:
                return ""
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=92)
            payload, size = buffer.getvalue(), image.size
    except (OSError, ValueError):
        return ""
    key = artwork_key(first_id, first_code)
    target = Path(cover_root) / f"{key}.jpg"
    if target.is_file():
        return ""
    install_cover(target, key, payload, size,
                  evidence={"source": SOURCE, "source_url": str(source_png), "watermarked": False})
    return key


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
        connection.execute("UPDATE asset SET field_owners=? WHERE id=?", (json.dumps(remaining), asset_id))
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
        dramas = huangguo_import.listed(connection)[: args.limit or None]
        print(f"dramas={len(dramas)} episodes={sum(len(drama.episodes) for drama in dramas)} db={db}")
        if not args.apply:
            for drama in dramas[:5]:
                print("  sample:", drama.title, len(drama.episodes),
                      huangguo_import.drama_tags(huangguo_import.episode_paths(drama)))
            print("dry run: pass --apply to write")
            return 0
        tags_seen, covers = set(), 0
        for drama in dramas:
            tags = huangguo_import.drama_tags(huangguo_import.episode_paths(drama))
            huangguo_import.apply_drama(connection, drama, tags)
            tags_seen.update(tags)
            covers += 1 if install_cover_for(cover_root, drama) else 0
        connection.commit()
        print(f"applied dramas={len(dramas)} distinct_tags={len(tags_seen)} covers={covers}")
        return 0
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
