"""黄果采集渠道的站点解析、缺集计算与本地边车。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from peach.catalog_rules import is_jav_code, release_code_from_filename, release_code_from_text
from peach.huangguo_collect import (
    DramaPlan, discover, episode_nfo, needs_detail, on_disk, plan, save_cover, write_sidecars,
)
from peach.huangguo_site import (
    Drama, Episode, HuangguoClient, episode_name, folder_name, parse_detail, safe_folder_name,
)


def detail_payload(video_id=19084, episodes=3, finished=False, **extra):
    payload = {
        "id": video_id,
        "title": "全女职场",
        "is_finished": finished,
        "episode_count": episodes,
        "episodes": [{"ep_num": number, "title": f"第{number}集", "duration": 180 + number}
                     for number in range(1, episodes + 1)],
        "description": "简介正文",
        "tags": ["现代", "职场"],
        "score": 7.5,
        "author": {"id": 156291, "name": "黄果官方"},
        "counts": {"hot": 28388, "like": 40, "collect": 1309, "comment": 0},
    }
    payload.update(extra)
    return payload


class FakeSite:
    """按调用顺序回放预先写好的响应，并记下请求过的地址。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, body=None, headers=None):
        self.calls.append((method, url, body))
        if not self.responses:
            raise AssertionError(f"unexpected request: {method} {url}")
        response = self.responses.pop(0)
        return response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)


def listing(page=1, total=100, size=100, ids=None):
    ids = [1] if ids is None else ids
    return {"status": 1, "data": {
        "items": [{"id": value, "title": f"剧{value}", "episode_count": 3, "is_finished": False}
                  for value in ids],
        "pagination": {"page": page, "pages": (total + size - 1) // size,
                       "total": total, "size": size}}}


class DetailParsingTests(unittest.TestCase):
    def test_detail_keeps_source_order_and_metadata(self):
        drama = parse_detail(19084, "ai-duanju", detail_payload())
        self.assertEqual(drama.title, "全女职场")
        self.assertEqual(drama.numbers, [1, 2, 3])
        self.assertEqual(drama.tags, ["现代", "职场"])
        self.assertFalse(drama.finished)

    def test_id_mismatch_is_an_error(self):
        with self.assertRaises(ValueError):
            parse_detail(19085, "ai-duanju", detail_payload())

    def test_empty_episode_list_is_not_a_no_update_answer(self):
        with self.assertRaises(ValueError):
            parse_detail(19084, "ai-duanju", detail_payload(episodes=0))

    def test_repeated_episode_number_is_an_error(self):
        payload = detail_payload()
        payload["episodes"][2]["ep_num"] = 2
        with self.assertRaises(ValueError):
            parse_detail(19084, "ai-duanju", payload)

    def test_declared_count_must_match_the_list(self):
        payload = detail_payload()
        payload["episode_count"] = 9
        with self.assertRaises(ValueError):
            parse_detail(19084, "ai-duanju", payload)

    def test_tags_must_be_text(self):
        with self.assertRaises(ValueError):
            parse_detail(19084, "ai-duanju", detail_payload(tags=[1]))


class NamingTests(unittest.TestCase):
    def test_folder_name_matches_the_existing_library(self):
        drama = parse_detail(19084, "ai-duanju", detail_payload())
        self.assertEqual(folder_name(drama), "全女职场 [HG-19084]")

    def test_illegal_characters_are_replaced(self):
        self.assertEqual(safe_folder_name('a/b:c*?"d'), "a_b_c___d")

    def test_blank_title_is_an_error(self):
        with self.assertRaises(ValueError):
            safe_folder_name(" . ")

    def test_episode_name_is_three_digits(self):
        self.assertEqual(episode_name(7), "S01E007.mp4")
        with self.assertRaises(ValueError):
            episode_name(0)


class CategoryPageTests(unittest.TestCase):
    def test_page_is_returned_with_its_declared_size(self):
        site = FakeSite([listing(ids=[11, 12, 13], total=3)])
        client = HuangguoClient(site, "https://example.test")
        ids, pages = client.category_page("ai-duanju", 1)
        self.assertEqual((ids, pages), ([11, 12, 13], 1))
        self.assertIn("size=100", site.calls[0][1])

    def test_length_must_match_the_declared_total(self):
        site = FakeSite([listing(ids=[11], total=5)])
        client = HuangguoClient(site, "https://example.test")
        with self.assertRaises(ValueError):
            client.category_page("ai-duanju", 1)

    def test_page_echo_must_agree(self):
        broken = listing(ids=[11], total=1)
        broken["data"]["pagination"]["page"] = 2
        client = HuangguoClient(FakeSite([broken]), "https://example.test")
        with self.assertRaises(ValueError):
            client.category_page("ai-duanju", 1)

    def test_unknown_category_is_refused_before_any_request(self):
        site = FakeSite([])
        client = HuangguoClient(site, "https://example.test")
        with self.assertRaises(ValueError):
            client.category_page("nope", 1)
        self.assertEqual(site.calls, [])

    def test_base_url_must_be_a_plain_root(self):
        with self.assertRaises(ValueError):
            HuangguoClient(FakeSite([]), "https://example.test/api?x=1")


class DiskCoverageTests(unittest.TestCase):
    def test_existing_episodes_are_read_from_the_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "S01E001.mp4").write_bytes(b"x")
            (folder / "S01E003.mp4").write_bytes(b"x")
            (folder / "notes.txt").write_text("x", encoding="utf-8")
            self.assertEqual(sorted(on_disk(folder)), [1, 3])

    def test_missing_episodes_are_the_difference(self):
        drama = parse_detail(19084, "ai-duanju", detail_payload())
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "短剧" / folder_name(drama)
            folder.mkdir(parents=True)
            (folder / "S01E001.mp4").write_bytes(b"x")
            item = DramaPlan(drama, folder, sorted(on_disk(folder)))
            self.assertEqual(item.missing, [2, 3])
            self.assertTrue(item.stale)

    def test_a_complete_listing_skips_the_detail_request(self):
        self.assertFalse(needs_detail({"episode_count": 3, "is_finished": False}, 3))
        self.assertTrue(needs_detail({"episode_count": 3, "is_finished": False}, 2))
        # 完结标记不决定要不要问详情：缺的是集号，不是状态。
        self.assertFalse(needs_detail({"episode_count": 3, "is_finished": True}, 3))
        self.assertTrue(needs_detail(None, 3))

    def test_plan_places_the_folder_under_its_category(self):
        drama = parse_detail(19084, "ai-manju", detail_payload())
        item = plan(drama, Path("D:/hg"))
        self.assertEqual(item.folder.parent.name, "漫剧")


class SidecarTests(unittest.TestCase):
    def test_nfo_carries_series_tags_and_art_without_a_code(self):
        drama = Drama(19084, "ai-duanju", "全女职场", False,
                      [Episode(1, "第1集", 180)], description="简介", tags=["现代", "职场"])
        text = episode_nfo(drama, "第1集", 1)
        self.assertIn("<showtitle>全女职场</showtitle>", text)
        self.assertIn("<genre>现代</genre>", text)
        self.assertIn("<poster>封面.png</poster>", text)
        # `HG-19084` 与日本厂牌番号同形，写进 NFO 会被当成一部 JAV 去问来源链。
        self.assertNotIn("HG-19084", text)

    def test_sidecars_write_one_nfo_per_episode(self):
        drama = Drama(19084, "ai-duanju", "全女职场", False,
                      [Episode(1, "第1集", 180), Episode(2, "第2集", 200)],
                      description="简介", tags=["现代"])
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "S01E001.mp4").write_bytes(b"x")
            (folder / "S01E002.mp4").write_bytes(b"x")
            self.assertEqual(write_sidecars(DramaPlan(drama, folder, [1, 2])), 2)
            self.assertTrue((folder / "S01E001.nfo").is_file())
            self.assertTrue((folder / "简介.txt").is_file())
            # 第二遍没有新内容，不重写。
            self.assertEqual(write_sidecars(DramaPlan(drama, folder, [1, 2])), 0)


class DramaIdentityTests(unittest.TestCase):
    """`[HG-编号]` 是短剧渠道的剧目标记，不是发行物番号。"""

    def test_drama_tag_is_not_a_release_code(self):
        self.assertIsNone(release_code_from_filename("全女职场 [HG-19084]"))
        self.assertIsNone(release_code_from_filename("26岁女房东 [HG-11859]"))
        self.assertIsNone(release_code_from_text("全女职场 [HG-19084]"))
        self.assertIsNone(release_code_from_filename("S01E001.mp4"))

    def test_drama_code_shape_is_not_a_jav_code(self):
        self.assertFalse(is_jav_code("HG-19084"))

    def test_real_codes_still_parse(self):
        self.assertEqual(release_code_from_filename("MEYD-911.mp4"), "MEYD-911")
        self.assertTrue(is_jav_code("MEYD-911"))
        self.assertTrue(is_jav_code("FC2-PPV-43768"))


class FakeClient:
    """采集器要的那几个方法；记录问过哪些详情，用来证明「不重复问」。"""

    base_url = "https://example.test"

    def __init__(self, listing_ids, details, page_count=1):
        self.items, self.details, self.detail_calls = {}, details, []
        self.pages = {("ai-duanju", 1): (list(listing_ids), page_count)}

    def category_page(self, category, page=1):
        ids, pages = self.pages[(category, page)]
        return ids, pages

    def detail(self, video_id, category):
        self.detail_calls.append(video_id)
        return self.details[video_id]

    def cover_url(self, video_id):
        return f"https://example.test/cover/{video_id}.jpg"


def drama(video_id=19084, title="全女职场", episodes=3):
    return Drama(video_id, "ai-duanju", title, False,
                 [Episode(number, "", 100) for number in range(1, episodes + 1)],
                 description="简介", tags=["现代"])


def listing_item(video_id=19084, title="全女职场", episodes=3):
    return {"id": video_id, "title": title, "episode_count": episodes, "is_finished": False}


class IncrementalCollectionTests(unittest.TestCase):
    """重复采集只补差额：已落盘的集不再下载，站上新增的集会被发现。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.folder = self.root / "短剧" / "全女职场 [HG-19084]"
        self.folder.mkdir(parents=True)
        for number in (1, 2, 3):
            (self.folder / f"S01E{number:03d}.mp4").write_bytes(b"x")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)

    def test_complete_drama_needs_no_detail_request(self):
        client = FakeClient([19084], {19084: drama()})
        client.items[19084] = listing_item()
        plans, stats = discover(client, self.root, ["ai-duanju"])
        self.assertEqual(plans, [])
        self.assertEqual(client.detail_calls, [])
        self.assertEqual(stats["complete"], 1)

    def test_a_new_episode_on_the_site_becomes_a_plan(self):
        client = FakeClient([19084], {19084: drama(episodes=4)})
        client.items[19084] = listing_item(episodes=4)
        plans, _ = discover(client, self.root, ["ai-duanju"])
        self.assertEqual([item.missing for item in plans], [[4]])

    def test_second_pass_after_the_download_finds_nothing(self):
        client = FakeClient([19084], {19084: drama(episodes=4)})
        client.items[19084] = listing_item(episodes=4)
        plans, _ = discover(client, self.root, ["ai-duanju"])
        self.assertEqual([item.missing for item in plans], [[4]])
        (self.folder / "S01E004.mp4").write_bytes(b"x")
        again, _ = discover(client, self.root, ["ai-duanju"])
        self.assertEqual(again, [])

    def test_existing_file_is_not_downloaded_again(self):
        item = DramaPlan(drama(episodes=4), self.folder, sorted(on_disk(self.folder)))
        self.assertEqual(item.missing, [4])
        before = (self.folder / "S01E001.mp4").stat().st_mtime_ns
        # 已存在的集直接返回原文件，不碰内容。
        from peach.huangguo_collect import download_episode
        path = download_episode(FakeClient([], {}), item, 1, Path("ffmpeg"))
        self.assertEqual(path, self.folder / "S01E001.mp4")
        self.assertEqual(path.stat().st_mtime_ns, before)

    def test_a_folder_written_by_the_old_script_is_recognised(self):
        """老脚本的落盘形状与这里一致：目录名、封面、简介、集名都不用转换。"""
        old_drama = drama(episodes=3)
        self.assertEqual(folder_name(old_drama), self.folder.name)
        self.assertEqual(sorted(on_disk(self.folder)), [1, 2, 3])
        self.assertEqual(plan(old_drama, self.root).folder, self.folder)

    def test_cover_is_fetched_only_when_missing(self):
        item = DramaPlan(drama(), self.folder, [1, 2, 3])
        self.assertTrue(write_sidecars(item, client=FakeClient([], {}),
                                      fetch=lambda url: b"cover-bytes") > 0)
        self.assertTrue((self.folder / "封面.png").is_file())
        # 已有封面不再取一次。
        self.assertFalse(save_cover(item, FakeClient([], {}), fetch=lambda url: b"other"))


if __name__ == "__main__":
    unittest.main()
