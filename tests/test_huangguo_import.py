"""短剧目录的自动并剧：登记新集（推送发现与全量扫描两条路径）时把集并进它那部剧。

判据是目录名 `<剧名> [HG-<编号>]`：新集一落盘就写剧名、系列与 NFO 标签，不必再手工跑
导入脚本。数据库路径前缀用 `R:\\media`、挂载表指向临时目录，两个平台都能跑。
"""
from __future__ import annotations

import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path

from peach import huangguo_import, scan
from support.ledger import fresh_ledger

DECLARED = {"local": ("R:\\media",)}
DRAMA = "金枝玉叶 [HG-19084]"


class DramaImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.media = self.root / "media"
        self.media.mkdir()
        self.db = fresh_ledger(self.root)
        self.mounts = {"local": (str(self.media),)}

    def put(self, relative: str) -> str:
        path = self.media.joinpath(*relative.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"0" * 10)
        return "R:\\media\\" + relative.replace("/", "\\")

    def ingest(self, path):
        return scan.ingest_path(self.db, "local", path, declared_roots=DECLARED,
                                mounts=self.mounts, windows=False)

    def scan_all(self):
        with redirect_stdout(io.StringIO()):
            return scan.scan_location(self.db, "local", "R:\\media", declared_roots=DECLARED,
                                      mounts=self.mounts, windows=False)

    def query(self, sql, params=()):
        with closing(sqlite3.connect(self.db)) as connection:
            return connection.execute(sql, params).fetchall()

    def series_links(self):
        return self.query("SELECT asset_id,entity_id FROM asset_entity WHERE role='series' ORDER BY asset_id")

    def test_a_new_episode_joins_its_drama(self):
        self.ingest(self.put(f"短剧/{DRAMA}/S01E001.mp4"))
        self.assertEqual(self.query("SELECT DISTINCT catalog_title,series FROM asset"),
                         [("金枝玉叶", "金枝玉叶")])
        self.assertEqual(self.query("SELECT kind,canonical_name FROM entity"), [("series", "金枝玉叶")])
        self.assertEqual(len(self.series_links()), 1)

    def test_a_later_episode_joins_the_same_drama(self):
        self.ingest(self.put(f"短剧/{DRAMA}/S01E001.mp4"))
        first = self.series_links()
        self.ingest(self.put(f"短剧/{DRAMA}/S01E002.mp4"))
        links = self.series_links()
        self.assertEqual(len(links), 2)
        self.assertEqual({entity for _asset, entity in links}, {first[0][1]}, "同一部剧只建一个系列实体")

    def test_registering_the_same_file_twice_links_once(self):
        path = self.put(f"短剧/{DRAMA}/S01E001.mp4")
        self.ingest(path)
        self.ingest(path)
        self.assertEqual(len(self.series_links()), 1)

    def test_a_folder_without_the_drama_naming_is_left_alone(self):
        self.ingest(self.put("短剧/没有编号的剧/S01E001.mp4"))
        self.assertEqual(self.query("SELECT catalog_title,series FROM asset"), [(None, None)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM asset_entity")[0][0], 0)

    def test_a_full_scan_registers_the_drama_too(self):
        self.put(f"短剧/{DRAMA}/S01E001.mp4")
        self.put(f"短剧/{DRAMA}/S01E002.mp4")
        self.scan_all()
        self.assertEqual(len(self.series_links()), 2)

    def test_a_name_the_user_wrote_is_kept(self):
        first = self.put(f"短剧/{DRAMA}/S01E001.mp4")
        self.ingest(first)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("UPDATE asset SET catalog_title='我改的名字',"
                               " field_owners='{\"catalog_title\": \"user:manual\"}'")
        self.ingest(self.put(f"短剧/{DRAMA}/S01E002.mp4"))
        self.assertEqual(self.query("SELECT catalog_title FROM asset WHERE path=?", (first,)),
                         [("我改的名字",)], "用户自己写的剧名不被自动写入覆盖")
        self.assertEqual(self.query("SELECT COUNT(*) FROM asset WHERE catalog_title='金枝玉叶'")[0][0], 1)

    def test_listed_groups_the_episodes_of_a_drama(self):
        self.ingest(self.put(f"短剧/{DRAMA}/S01E001.mp4"))
        self.ingest(self.put(f"短剧/{DRAMA}/S01E002.mp4"))
        with closing(sqlite3.connect(self.db)) as connection:
            dramas = huangguo_import.listed(connection)
        self.assertEqual([(drama.title, drama.drama_id, len(drama.episodes)) for drama in dramas],
                         [("金枝玉叶", "19084", 2)])

    def test_tags_are_read_from_the_nfo_next_to_an_episode(self):
        episode = self.media / "短剧" / DRAMA / "S01E001.mp4"
        episode.parent.mkdir(parents=True)
        episode.write_bytes(b"0" * 10)
        episode.with_suffix(".nfo").write_text(
            '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n'
            "<movie><title>第一集</title><genre>校园</genre></movie>\n", encoding="utf-8")
        self.assertEqual(huangguo_import.drama_tags([episode]), ["校园"])

    def test_writing_the_drama_twice_does_not_duplicate_tags(self):
        self.ingest(self.put(f"短剧/{DRAMA}/S01E001.mp4"))
        with closing(sqlite3.connect(self.db)) as connection, connection:
            drama = huangguo_import.listed(connection)[0]
            huangguo_import.apply_drama(connection, drama, tags=["校园"])
            huangguo_import.apply_drama(connection, drama, tags=["校园"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM asset_entity WHERE role='tag'")[0][0], 1)


if __name__ == "__main__":
    unittest.main()
