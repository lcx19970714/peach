"""黄果剧目的采集与集下载：按缺集把站上的剧补齐到媒体根，资料写成本地边车。

一轮采集分三步，每步都只看磁盘与站上此刻的事实，不留中间状态文件：

1. **发现**：翻分类目录，得到编号、集数与完结状态。目录声明与磁盘上的集数一致、
   且仍未见完结标记的剧，本轮不问详情——省的是请求，不是正确性。
2. **缺集**：详情里的源集号减去磁盘上 `S01E###.mp4` 的集号。源站少给的集号保留原
   文件，不删本地已有成品。
3. **补齐**：逐集取播放地址、流式落成 `.part`、校验 MP4 容器后原子改名。

资料（封面、简介、每集 NFO）走本地边车，由 Peach 的入库流程读成标题、系列与标签，
采集器自己不写账本。目录名沿用 `<标题> [HG-<编号>]`：既有库就是这个形状。
"""
from __future__ import annotations

import re
import subprocess
import xml.sax.saxutils as saxutils
from dataclasses import dataclass, field
from pathlib import Path

from .fsutil import atomic_path, atomic_write_bytes, atomic_write_text
from .huangguo_site import (
    CATALOG, CATEGORY_FOLDERS, Drama, HuangguoClient, folder_name,
)
from .user_agent import USER_AGENT

EPISODE_FILE = re.compile(r"^S01E(\d{3,})\.(mp4|mkv|webm)$", re.IGNORECASE)
SIDECARS = CATALOG["sidecars"]


@dataclass
class DramaPlan:
    """一部剧在本机的位置与差额。"""

    drama: Drama
    folder: Path
    present: list[int] = field(default_factory=list)

    @property
    def missing(self) -> list[int]:
        have = set(self.present)
        return [number for number in self.drama.numbers if number not in have]

    @property
    def stale(self) -> bool:
        """源站还有本机没有的集号要补。"""
        return bool(self.missing)


def on_disk(folder: Path) -> dict[int, Path]:
    """已落盘的集号到文件；别的命名不猜，只认 `S01E###`。"""
    if not folder.is_dir():
        return {}
    found = {}
    for entry in folder.iterdir():
        match = EPISODE_FILE.match(entry.name)
        if match is not None and entry.is_file():
            found[int(match.group(1))] = entry
    return found


def plan(drama: Drama, root: Path) -> DramaPlan:
    folder = root / CATEGORY_FOLDERS[drama.category] / folder_name(drama)
    return DramaPlan(drama, folder, sorted(on_disk(folder)))


def needs_detail(listing: dict | None, present: int) -> bool:
    """目录条目就够判断时不必问详情：声明的集数与磁盘上已落盘的集数一致，本轮没有缺集。"""
    if not isinstance(listing, dict):
        return True
    count = listing.get("episode_count")
    return type(count) is not int or count != present


def discover(client: HuangguoClient, root: Path, categories, *, max_pages: int | None = None):
    """按分类翻页，产出需要补集的 `DramaPlan`；返回 (计划列表, 统计)。"""
    plans, stats = [], {"scanned": 0, "details": 0, "complete": 0, "failed": 0}
    seen = {}
    for category in categories:
        page, pages = 1, 1
        while page <= pages:
            ids, pages = client.category_page(category, page)
            if max_pages is not None and page > max_pages:
                break
            for video_id in ids:
                if video_id in seen:
                    raise ValueError(f"drama {video_id} appears in two categories")
                seen[video_id] = category
                stats["scanned"] += 1
                listing = client.items.get(video_id)
                try:
                    present = sorted(on_disk(_folder_for(root, category, listing, video_id)))
                except ValueError as error:
                    stats["failed"] += 1
                    stats.setdefault("errors", []).append(f"{video_id}: {error}")
                    continue
                if not needs_detail(listing, len(present)):
                    stats["complete"] += 1
                    continue
                try:
                    drama = client.detail(video_id, category)
                except Exception as error:  # noqa: BLE001 - 单剧失败不打断整轮
                    stats["failed"] += 1
                    stats.setdefault("errors", []).append(f"{video_id}: {error}")
                    continue
                stats["details"] += 1
                item = plan(drama, root)
                if item.stale:
                    plans.append(item)
                else:
                    stats["complete"] += 1
            page += 1
    return plans, stats


def _folder_for(root: Path, category: str, listing: dict | None, video_id: int) -> Path:
    """目录条目没有标题时无法定位已有目录，只能报出来等下一轮。"""
    title = (listing or {}).get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"category item {video_id} has no title")
    from .huangguo_site import safe_folder_name

    return root / CATEGORY_FOLDERS[category] / f"{safe_folder_name(title)} [HG-{video_id}]"


def ffmpeg_command(ffmpeg: Path, url: str, target: Path, referer: str, proxy: str = "") -> list[str]:
    """HLS 清单 → mp4：只重封装，不重编码。

    签名地址带 `auth_key`，过期即失效；`Referer` 与 UA 要和取播放地址时一致。
    FFmpeg 不读系统代理，Peach 设了代理就显式传给它。
    """
    headers = f"User-Agent: {USER_AGENT}\r\nReferer: {referer}\r\n"
    command = [str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    if proxy:
        command += ["-http_proxy", proxy]
    command += ["-headers", headers, "-i", url, "-c", "copy",
                "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart",
                "-f", "mp4", str(target)]
    return command


def _error_tail(stderr: bytes) -> str:
    """报错留一句人看得懂的；地址里的签名参数不进日志。"""
    text = stderr.decode("utf-8", "replace").strip()
    text = re.sub(r"\?[^\s\"']+", "", text)
    return text[-300:] or "no stderr"


def looks_like_mp4(path: Path) -> bool:
    """容器头校验：`ftyp` 在第 4 个字节起；截断或被换成错误页时这里就断。"""
    with path.open("rb") as handle:
        head = handle.read(12)
    return len(head) == 12 and head[4:8] == b"ftyp"


def download_episode(client: HuangguoClient, item: DramaPlan, number: int, ffmpeg: Path, *,
                     referer: str = "", timeout: float = 1800.0) -> Path:
    """取播放地址并落成 `S01E###.mp4`；`.part` 只有成功后才改名。"""
    target = item.folder / f"S01E{number:03d}.mp4"
    if target.is_file() and target.stat().st_size > 0:
        return target
    url = client.playback_url(item.drama.id, number)
    from .peach_proxy import client_options

    proxy = str(client_options().get("proxy", ""))
    target.parent.mkdir(parents=True, exist_ok=True)
    with atomic_path(target) as temporary:
        command = ffmpeg_command(ffmpeg, url, temporary, referer or client.base_url + "/", proxy)
        result = subprocess.run(command, capture_output=True, timeout=timeout)
        if result.returncode != 0:
            raise ValueError(f"ffmpeg exited {result.returncode}: {_error_tail(result.stderr)}")
        if not looks_like_mp4(temporary):
            raise ValueError(f"episode {number} of drama {item.drama.id} is not an mp4 container")
    return target


def episode_nfo(drama: Drama, episode_title: str, number: int) -> str:
    """每集一份 NFO：标题、系列、标签与海报都落在本地边车里。

    不写 `num` 与 `uniqueid`：`HG-19084` 这种写法与日本厂牌番号同形，写进去会让入库
    把这集当成一部 JAV 发行物去问来源链。
    """
    title = episode_title or SIDECARS["episode_title"].format(number=number)
    lines = ['<?xml version="1.0" encoding="utf-8" standalone="yes"?>', "<movie>",
             f"  <title>{saxutils.escape(title)}</title>",
             f"  <originaltitle>{saxutils.escape(drama.title)}</originaltitle>",
             f"  <set><name>{saxutils.escape(drama.title)}</name></set>",
             f"  <showtitle>{saxutils.escape(drama.title)}</showtitle>"]
    if drama.description:
        lines.append(f"  <plot>{saxutils.escape(drama.description)}</plot>")
    for tag in drama.tags:
        lines.append(f"  <genre>{saxutils.escape(tag)}</genre>")
    lines += [f"  <art><poster>{saxutils.escape(SIDECARS['poster'])}</poster></art>",
              "</movie>", ""]
    return "\n".join(lines)


def fetch_bytes(url: str, *, timeout: float = 30.0) -> bytes:
    """取一张封面；超过 16 MiB 或空文件名当场报错。"""
    from . import peach_proxy

    with peach_proxy.http_client(follow_redirects=True) as http:
        response = http.get(url, headers={"User-Agent": USER_AGENT, "Referer": ""},
                            timeout=timeout)
        if response.status_code != 200:
            raise ValueError(f"cover answered HTTP {response.status_code}")
        data = response.content
    if not data or len(data) > 16 << 20:
        raise ValueError("cover is empty or larger than 16 MiB")
    return data


def save_cover(item: DramaPlan, client: HuangguoClient, *, fetch=fetch_bytes) -> bool:
    """缺封面就按站上地址补一张；已有文件不动。"""
    target = item.folder / SIDECARS["cover"]
    if target.is_file() and target.stat().st_size > 0:
        return False
    item.folder.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(target, fetch(client.cover_url(item.drama.id)))
    return True


def write_sidecars(item: DramaPlan, *, client: HuangguoClient | None = None,
                   fetch=fetch_bytes) -> int:
    """封面、简介与每集 NFO；返回写出的 NFO 份数。

    给了 `client` 才补封面：迁移老库时站上可能已下架，只写手里有的资料。
    已有文件内容一致就不重写，重复跑没有副作用。
    """
    folder = item.folder
    folder.mkdir(parents=True, exist_ok=True)
    if client is not None:
        save_cover(item, client, fetch=fetch)
    plot = folder / SIDECARS["plot"]
    if item.drama.description and not plot.is_file():
        atomic_write_text(plot, f"{item.drama.title}\n\n{item.drama.description}\n")
    written = 0
    titles = {episode.number: episode.title for episode in item.drama.episodes}
    for number, video in sorted(on_disk(folder).items()):
        target = video.with_suffix(".nfo")
        text = episode_nfo(item.drama, titles.get(number, ""), number)
        if target.is_file() and target.read_text(encoding="utf-8") == text:
            continue
        atomic_write_text(target, text)
        written += 1
    return written
