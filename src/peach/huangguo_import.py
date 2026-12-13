"""短剧目录与账本的对照：按目录名把集并成一部剧，新集登记时与手工导入共用这一份。

判据只来自本机：目录名 `<剧名> [HG-<编号>]` 与同目录的 NFO。写入走
`field_owners.write_owned_fields`（署名 `script:huangguo`），系列与标签关系按同一来源记；
判错了按来源整批撤回（`scripts/huangguo_drama_import.py --revert`）。

`attach` 是登记新集时的入口（`scan.ingest_path` 与全量扫描）：只认这批资产的目录，
写剧名、系列与 NFO 标签，不碰封面——封面是图片产物，仍由手工导入安装。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from .field_owners import write_owned_fields
from .genre_taxonomy import map_genres
from .library_nfo import read_nfo

SOURCE = "script:huangguo"
DRAMA_FOLDER = re.compile(r"^(?P<title>.+?)\s*\[HG-(?P<id>\d+)\]$")


@dataclass(frozen=True)
class Drama:
    """一部剧在本机账本里的位置：剧名、站内编号、目录与已登记的集。"""

    title: str
    drama_id: str
    folder: str
    episodes: tuple[tuple[int, str, str | None], ...]

    @property
    def ids(self) -> list[int]:
        return [asset_id for asset_id, _path, _code in self.episodes]


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())


def drama_of(path: str) -> tuple[str, str, str] | None:
    """账本路径落在 `<剧名> [HG-<编号>]` 目录里就返回剧名、编号与目录。"""
    folder = PureWindowsPath(path).parent
    match = DRAMA_FOLDER.match(folder.name)
    if match is None:
        return None
    return match.group("title").strip(), match.group("id"), str(folder)


def ensure_entity(connection, kind: str, name: str) -> int:
    """实体按 `normalized_name` 唯一；同名不同剧不合并。"""
    stamp = now()
    normalized = name.strip().lower()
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


def episode_paths(drama: Drama) -> list[Path]:
    """这部剧本机上可读的集路径；只有 Windows 本机能直接按账本路径打开。"""
    return [Path(path) for _asset_id, path, _code in drama.episodes]


def drama_tags(episodes: list[Path]) -> list[str]:
    """取第一份读得懂的 NFO；读不出的剧按无标签处理，不猜。"""
    for path in sorted(episodes, key=lambda item: item.name):
        nfo = path.with_suffix(".nfo")
        if not nfo.is_file():
            continue
        try:
            payload, _ = read_nfo(nfo)
        except (OSError, ValueError):
            continue
        mapped, leftovers = map_genres(payload.get("local_tags") or [])
        return list(dict.fromkeys([*mapped, *leftovers]))
    return []


def apply_drama(connection, drama: Drama, tags: list[str] | None = None) -> None:
    """写剧名、系列与标签关系；重复跑没有副作用。

    `tags` 缺省时按账本路径读同目录 NFO；读不到就是没有标签。
    """
    ids = drama.ids
    write_owned_fields(connection, ids, {"catalog_title": drama.title, "series": drama.title}, SOURCE)
    series_id = ensure_entity(connection, "series", drama.title)
    for asset_id in ids:
        link(connection, asset_id, series_id, "series")
    for tag in drama_tags(episode_paths(drama)) if tags is None else tags:
        tag_id = ensure_entity(connection, "tag", tag)
        for asset_id in ids:
            link(connection, asset_id, tag_id, "tag")


def _grouped(rows) -> list[Drama]:
    found: dict[tuple[str, str, str], list[tuple[int, str, str | None]]] = {}
    for asset_id, path, code in rows:
        parsed = drama_of(path)
        if parsed is None:
            continue
        found.setdefault(parsed, []).append((asset_id, path, code))
    return [Drama(title, drama_id, folder, tuple(episodes))
            for (title, drama_id, folder), episodes in sorted(found.items())]


def listed(connection) -> list[Drama]:
    """账本里按目录名认得出的全部剧。"""
    rows = connection.execute(
        "SELECT id, path, code FROM asset WHERE medium='video' AND location='local' "
        "AND disposal IS NULL ORDER BY id").fetchall()
    return _grouped(rows)


def attach(connection, asset_ids) -> list[Drama]:
    """把给定的集并进它所在的那部剧，返回处理过的剧。

    登记新集时调这里：只认这批资产的目录，判据与手工导入是同一份。
    """
    wanted = sorted({int(asset_id) for asset_id in asset_ids})
    if not wanted:
        return []
    rows = []
    for start in range(0, len(wanted), 900):
        batch = wanted[start:start + 900]
        marks = ",".join("?" * len(batch))
        rows.extend(connection.execute(
            "SELECT id, path, code FROM asset WHERE medium='video' AND location='local' "
            f"AND disposal IS NULL AND id IN ({marks}) ORDER BY id", batch).fetchall())
    dramas = _grouped(rows)
    for drama in dramas:
        apply_drama(connection, drama)
    return dramas
