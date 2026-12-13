"""黄果短剧站的公开接口：分类列表、剧目详情、封面与单品播放地址。

站上只有这三类地址答得出剧目、集号与播放凭据，响应形状与站点声明不符就报错——
拿兜底值把站点的改版读成「本轮没有更新」，是这类采集器最容易犯且最难发现的错。
分类编号、目录名与站点根地址是内容数据，放在 `resources/huangguo.json`。

剧目的稳定身份是站内整数编号：目录名写成 `标题 [HG-编号]`，与既有库的落盘形状一致。
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

from .page_cache import Site
from .settings_file import PROJECT_ROOT

CATALOG = json.loads((PROJECT_ROOT / "resources" / "huangguo.json").read_text(encoding="utf-8"))
DEFAULT_SITE = CATALOG["site"]
CATEGORY_FOLDERS = {row["id"]: row["folder"] for row in CATALOG["categories"]}
CATEGORY_IDS = tuple(CATEGORY_FOLDERS)

#: 站方分类页固定按 new 排序、一页 100 条；分页声明与这个值不符就是结构变了。
LIST_SIZE = 100
MAX_LIST_PAGES = 10000
MAX_EPISODES = 20000

_UNSAFE_NAME = re.compile(r'[\x00-\x1f\\/:*?"<>|]')


@dataclass
class Episode:
    number: int
    title: str = ""
    duration: int = 0


@dataclass
class Drama:
    """一部剧：身份、标题、完结状态与源站集号。"""

    id: int
    category: str
    title: str
    finished: bool
    episodes: list[Episode]
    description: str = ""
    cover_url: str = ""
    tags: list[str] = field(default_factory=list)

    @property
    def numbers(self) -> list[int]:
        return [episode.number for episode in self.episodes]


def parse_business_metadata(data: dict) -> dict:
    """评分、计数与作者：只收类型对得上的字段，其他字段不进库。"""
    meta = {}
    for key in ("score", "is_original", "is_hot", "created_at", "new_at", "last_ep_at", "total_episodes"):
        if key not in data:
            continue
        value = data[key]
        if key == "score":
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError("score is not a finite number")
            meta[key] = float(value) if value is not None else None
        elif key == "created_at":
            if not isinstance(value, str):
                raise ValueError("created_at is not text")
            meta[key] = value
        elif type(value) is not int:
            raise ValueError(f"{key} is not an integer")
        else:
            meta[key] = value
    author = data.get("author")
    if author is not None:
        if not isinstance(author, dict):
            raise ValueError("author is not an object")
        if "id" in author:
            if type(author["id"]) is not int:
                raise ValueError("author id is not an integer")
            meta["author_id"] = str(author["id"])
        if "name" in author:
            if not isinstance(author["name"], str):
                raise ValueError("author name is not text")
            meta["author_name"] = author["name"]
    counts = data.get("counts", {})
    if not isinstance(counts, dict):
        raise ValueError("counts is not an object")
    for source, flat in (("hot", "hot"), ("like", "like_count"),
                         ("collect", "collect_count"), ("comment", "comment_count")):
        if source in counts or flat in data:
            value = counts[source] if source in counts else data[flat]
            if type(value) is not int:
                raise ValueError(f"{source} count is not an integer")
            meta[source] = value
    return meta


def parse_detail(video_id: int, category: str, data: dict) -> Drama:
    """详情响应；集号必须从 1 连续、与 `episode_count` 一致。"""
    if not isinstance(data, dict) or type(data.get("id")) is not int or data["id"] != video_id:
        raise ValueError(f"detail id does not match {video_id}")
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"detail {video_id} has no title")
    episodes = data.get("episodes")
    if type(data.get("is_finished")) is not bool or not isinstance(episodes, list):
        raise ValueError(f"detail {video_id} has no episodes/is_finished")
    if not episodes:
        raise ValueError(f"detail {video_id} returned an empty episode list")
    if "episode_count" in data and (type(data["episode_count"]) is not int
                                    or data["episode_count"] != len(episodes)):
        raise ValueError(f"detail {video_id} declares another count than its episode list")
    parsed, seen = [], set()
    for item in episodes:
        if not isinstance(item, dict) or type(item.get("ep_num")) is not int or item["ep_num"] < 1:
            raise ValueError(f"detail {video_id} has an invalid episode number")
        if item["ep_num"] in seen:
            raise ValueError(f"detail {video_id} repeats episode {item['ep_num']}")
        seen.add(item["ep_num"])
        title_text, duration = "", 0
        if "title" in item:
            if not isinstance(item["title"], str):
                raise ValueError(f"detail {video_id} episode title is not text")
            title_text = item["title"]
        if "duration" in item:
            if type(item["duration"]) is not int or item["duration"] < 0:
                raise ValueError(f"detail {video_id} episode duration is invalid")
            duration = item["duration"]
        parsed.append(Episode(item["ep_num"], title_text, duration))
    if len(seen) > MAX_EPISODES:
        raise ValueError(f"detail {video_id} lists too many episodes")
    description = data.get("description", "")
    tags = data.get("tags", [])
    if not isinstance(description, str):
        raise ValueError(f"detail {video_id} description is not text")
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError(f"detail {video_id} tags are not text")
    return Drama(id=video_id, category=category, title=title.strip(),
                 finished=data["is_finished"], episodes=sorted(parsed, key=lambda e: e.number),
                 description=description.strip(), tags=[tag.strip() for tag in tags if tag.strip()])


def safe_folder_name(title: str) -> str:
    """目录名去掉 Windows 非法字符；空标题是源站的错，不当空目录落盘。"""
    name = _UNSAFE_NAME.sub("_", title).strip(" .")
    if not name:
        raise ValueError("title cannot form a folder name")
    return name[:65]


def folder_name(drama: Drama) -> str:
    return f"{safe_folder_name(drama.title)} [HG-{drama.id}]"


def episode_name(number: int) -> str:
    if type(number) is not int or number < 1:
        raise ValueError("episode number must be a positive integer")
    return f"S01E{number:03d}.mp4"


class HuangguoClient:
    """黄果的 JSON 接口。取页节流、重试与缓存都在传入的 `Site` 上。"""

    def __init__(self, site: Site, base_url: str = DEFAULT_SITE):
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.query or parts.fragment:
            raise ValueError("site must be a plain http(s) root url")
        self.site = site
        self.base_url = base_url.rstrip("/")
        self.listings: dict[tuple[str, int], dict] = {}
        #: 目录条目按编号留一份，用来在不问详情的情况下判断集数是否变化。
        self.items: dict[int, dict] = {}

    def json_payload(self, path: str, *, method: str = "GET", payload: dict | None = None):
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        raw = self.site.request(method, self.base_url + path, body=body, headers=headers)
        try:
            document = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError(f"{method} {path} did not return json: {error}") from None
        if not isinstance(document, dict) or type(document.get("status")) is not int:
            raise ValueError(f"{method} {path} has no integer status")
        if document["status"] != 1:
            message = document.get("msg")
            raise ValueError(f"{method} {path} rejected with status {document['status']}: "
                             f"{str(message)[:300] if message else 'no reason given'}")
        data = document.get("data")
        if not isinstance(data, dict):
            raise ValueError(f"{method} {path} data is not an object")
        return data

    def category_page(self, category: str, page: int = 1) -> tuple[list[int], int]:
        """一页目录的剧目编号与本分类总页数。"""
        if category not in CATEGORY_FOLDERS:
            raise ValueError(f"unknown category {category}")
        if type(page) is not int or page < 1 or page > MAX_LIST_PAGES:
            raise ValueError("page out of range")
        data = self.json_payload(f"/api/videos/category/{category}?"
                                 + urlencode({"sort": "new", "page": page, "size": LIST_SIZE}))
        items, paging = data.get("items"), data.get("pagination")
        if not isinstance(items, list) or not isinstance(paging, dict):
            raise ValueError("category response has no items/pagination")
        total, pages, size = paging.get("total"), paging.get("pages"), paging.get("size")
        if type(paging.get("page")) is not int or paging["page"] != page or type(pages) is not int:
            raise ValueError("category pagination does not echo the page")
        if type(total) is not int or total < 0 or type(size) is not int or size != LIST_SIZE:
            raise ValueError("category pagination total/size is invalid")
        if not 0 <= pages <= MAX_LIST_PAGES or pages != (total + size - 1) // size:
            raise ValueError("category pagination page count is inconsistent")
        if (total == 0 and page != 1) or (total > 0 and not 1 <= page <= pages):
            raise ValueError("category page is beyond the declared range")
        expected = min(size, max(0, total - (page - 1) * size))
        if len(items) != expected:
            raise ValueError("category page length does not match the declared total")
        ids = []
        for item in items:
            if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] < 1:
                raise ValueError("category item has no usable id")
            if type(item.get("episode_count")) is not int or item["episode_count"] < 0:
                raise ValueError("category item has no usable episode_count")
            if type(item.get("is_finished")) is not bool:
                raise ValueError("category item has no usable is_finished")
            ids.append(item["id"])
            self.items[item["id"]] = item
        if len(set(ids)) != len(ids):
            raise ValueError("category page repeats an id")
        self.listings[(category, page)] = paging
        return ids, pages

    def detail(self, video_id: int, category: str) -> Drama:
        return parse_detail(video_id, category, self.json_payload(f"/api/videos/{video_id}"))

    def cover_url(self, video_id: int) -> str:
        data = self.json_payload("/api/media/covers", method="POST",
                                 payload={"items": [{"type": "video", "id": video_id}]})
        covers = data.get("covers")
        url = covers.get(f"video:{video_id}") if isinstance(covers, dict) else None
        if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https") \
                or not urlsplit(url).hostname:
            raise ValueError(f"cover api has no usable url for {video_id}")
        return url

    def playback_url(self, video_id: int, number: int) -> str:
        """正式主流地址；预览与旧字段不是同一条流，不拿它们兜底。"""
        data = self.json_payload(f"/api/videos/{video_id}/episodes/{number}/playback",
                                 method="POST", payload={})
        streams = data.get("streams")
        url = streams.get("main") if isinstance(streams, dict) else None
        if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https") \
                or not urlsplit(url).hostname:
            raise ValueError(f"playback api has no usable url for {video_id} episode {number}")
        return url
