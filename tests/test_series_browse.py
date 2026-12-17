"""按剧浏览（`/api/series`、`/api/series-summary`）：看过几集的判据、筛选、排序与剧卡的资料。

短剧一部剧几十集，目录的「系列」一档与详情的「第几集」都读这两个接口，所以「看过」只认
一处（`played_through`）：开播过并且有一条心跳。只看 `play_count`，点开就走的集也算看过，
按「下一集」连点几下整部剧就全绿了。
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from peach import web_contract as rm_web
from peach.web_catalog import played_through, q_series_items, q_series_summary
from support.ledger import fresh_ledger

KIND = '金枝玉叶'
OTHER = '与君长歌'


def episode(conn, ident, series, number, *, plays=0, last_played=None, title=KIND,
            tags=(), size=10, first_seen='2026-01-01'):
    conn.execute(
        "INSERT INTO asset(id,location,path,name,medium,size,play_count,last_played,"
        "catalog_title,first_seen) VALUES(?,?,?,?,'video',?,?,?,?,?)",
        (ident, '115', fr'B:\短剧\{title}\S01E{number:03d}.mp4', f'S01E{number:03d}.mp4',
         size, plays, last_played, title, first_seen))
    conn.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source) VALUES(?,?,'series','test')",
                 (ident, series))
    for tag in tags:
        conn.execute("INSERT OR IGNORE INTO entity(kind,canonical_name,normalized_name,created_at,updated_at) "
                     "VALUES('tag',?,?, 't','t')", (tag, tag))
        tag_id = conn.execute("SELECT id FROM entity WHERE kind='tag' AND canonical_name=?", (tag,)).fetchone()[0]
        conn.execute("INSERT OR IGNORE INTO asset_entity(asset_id,entity_id,role,source) "
                     "VALUES(?,?,'tag','test')", (ident, tag_id))


class SeriesBrowseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = str(fresh_ledger(self.tmp.name))
        self.path = path
        conn = sqlite3.connect(path)
        for ident, name in ((1, KIND), (2, OTHER)):
            conn.execute("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
                         "VALUES(?, 'series', ?, ?, 't','t')", (ident, name, name))
        # 第一集真的放了一分钟，第二集只是点开就走：后者不算看过。
        episode(conn, 101, 1, 1, plays=1, last_played='1797000000.0', tags=('校园', '甜宠'))
        episode(conn, 102, 1, 2, plays=1, last_played=None, tags=('校园',))
        episode(conn, 103, 1, 3, tags=('校园',))
        episode(conn, 104, 2, 1, title=OTHER, tags=('古装',))
        conn.commit()
        conn.close()
        self.contract = rm_web.WebContract(Path(path))

    def browse(self, **args):
        return q_series_items(self.contract, {'count': '0', 'limit': '50', **args})

    def test_a_click_without_a_heartbeat_is_not_a_position(self):
        self.assertTrue(played_through(1, '1797000000.0'))
        self.assertFalse(played_through(1, None))
        self.assertFalse(played_through(0, '1797000000.0'))

    def test_the_card_reads_which_episode_you_are_on(self):
        row = next(item for item in self.browse()['items'] if item['series_id'] == 1)
        self.assertEqual((row['episodes'], row['position']), (3, 1))
        self.assertEqual(row['id'], 101, '整张卡接着看你在的那一集')
        self.assertEqual(row['next']['id'], 102, '播放键是它的下一集')

    def test_a_drama_you_never_played_starts_at_the_first_episode(self):
        row = next(item for item in self.browse()['items'] if item['series_id'] == 2)
        self.assertEqual((row['episodes'], row['position']), (1, 0))
        self.assertEqual(row['id'], 104)
        self.assertEqual(row['next']['id'], 104)

    def test_the_last_episode_has_no_next(self):
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE asset SET play_count=1, last_played='1797999999.0' WHERE id=103")
        conn.commit()
        conn.close()
        row = next(item for item in self.browse()['items'] if item['series_id'] == 1)
        self.assertEqual((row['position'], row['id'], row['next']), (3, 103, None))

    def test_the_name_comes_from_the_drama_not_the_file(self):
        row = next(item for item in self.browse()['items'] if item['series_id'] == 1)
        self.assertEqual(row['name'], KIND)

    def test_the_card_carries_the_tags(self):
        row = next(item for item in self.browse()['items'] if item['series_id'] == 1)
        self.assertIn('校园', row['tags'])

    def test_a_tag_filter_narrows_the_episodes_not_the_dramas(self):
        page = self.browse(tag='古装')
        self.assertEqual(page['total'], 1, '只留下有这一集的剧')
        self.assertEqual(page['items'][0]['series_id'], 2)

    def test_a_search_matches_the_episode_title(self):
        page = self.browse(q='金枝玉叶')
        self.assertEqual([item['series_id'] for item in page['items']], [1])

    def test_a_sort_key_narrows_nothing(self):
        names = [item['name'] for item in self.browse(sort='size', dir='asc')['items']]
        self.assertEqual(names, [OTHER, KIND])

    def test_the_updated_time_is_the_newest_episode_and_sorts_the_cards(self):
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE asset SET first_seen='2026-01-02T03:04:05Z' WHERE id=101")
        conn.execute("UPDATE asset SET first_seen='2026-01-03T04:05:06Z' WHERE id=102")
        conn.execute("UPDATE asset SET first_seen='2026-01-04T05:06:07Z' WHERE id=104")
        conn.commit()
        conn.close()
        page = self.browse(sort='new', dir='desc')
        self.assertEqual([item['series_id'] for item in page['items']], [2, 1])
        self.assertEqual([item['updated_at'] for item in page['items']],
                         ['2026-01-04T05:06:07Z', '2026-01-03T04:05:06Z'])

    def test_the_detail_reads_the_same_position(self):
        summary = q_series_summary(self.contract, {'name': KIND})
        self.assertEqual((summary['total'], summary['position'], summary['at']), (3, 1, 101))
        self.assertEqual([item['number'] for item in summary['episodes']], [1, 2, 3])


if __name__ == '__main__':
    unittest.main()
