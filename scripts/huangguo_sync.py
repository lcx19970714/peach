#!/usr/bin/env python3
"""黄果短剧采集渠道的命令行入口：发现、下载缺集、写本地边车。

三种模式都不写账本：

- `discover` 只报本轮缺哪些剧的哪些集；
- `download` 取播放地址、流式落盘并校验容器；
- `sidecars` 把标题、系列、标签与海报写成 NFO，供 Peach 扫描读成资料。带
  `--from-db` 时读既有库的 `黄果数据库.sqlite3`，站上已下架的剧照样迁移。

落盘位置是 `<媒体根>/<分类目录>/<标题> [HG-<编号>]/S01E###.mp4`，与既有库一致；
媒体根加进 Peach 的媒体库后由入库流程接管。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from peach.config import GENERATED_DIR, TOOLS_DIR  # noqa: E402
from peach.ffmpeg import FFmpegResolver  # noqa: E402
from peach.huangguo_collect import (  # noqa: E402
    DramaPlan, discover, download_episode, on_disk, write_sidecars,
)
from peach.huangguo_site import (  # noqa: E402
    CATALOG, CATEGORY_FOLDERS, CATEGORY_IDS, DEFAULT_SITE, Drama, Episode, HuangguoClient,
)
from peach.page_cache import Site  # noqa: E402

LEGACY = CATALOG["legacy"]


def build_client(args) -> HuangguoClient:
    cache = Path(args.cache) if args.cache else GENERATED_DIR / "huangguo"
    cache.mkdir(parents=True, exist_ok=True)
    site = Site(cache, args.interval, 60.0)
    return HuangguoClient(site, args.site)


def chosen_categories(args) -> list[str]:
    categories = [value.strip() for value in args.categories.split(",") if value.strip()]
    unknown = [value for value in categories if value not in CATEGORY_FOLDERS]
    if unknown:
        raise SystemExit(f"unknown category: {', '.join(unknown)}")
    return categories


def report(plans) -> None:
    for item in plans:
        print(f"HG-{item.drama.id}\t{item.drama.title}\t{item.drama.category}\t"
              f"have={len(item.present)}\tmissing={item.missing}\t{item.folder}")
    print(json.dumps({"dramas": len(plans),
                      "episodes": sum(len(item.missing) for item in plans)}))


def run_discover(args) -> int:
    client = build_client(args)
    plans, stats = discover(client, Path(args.root), chosen_categories(args),
                            max_pages=args.max_pages)
    report(plans)
    print(json.dumps(stats, ensure_ascii=False))
    return 0


def ffmpeg_path() -> Path:
    choice = FFmpegResolver(TOOLS_DIR / "ffmpeg").ffmpeg()
    if choice is None:
        raise SystemExit("ffmpeg not found: install the bundled tools or set the ffmpeg path")
    return choice.path


def run_download(args) -> int:
    client = build_client(args)
    ffmpeg = ffmpeg_path()
    plans, stats = discover(client, Path(args.root), chosen_categories(args),
                            max_pages=args.max_pages)
    print(json.dumps(stats, ensure_ascii=False))
    done = failed = 0
    budget = args.limit if args.limit else None
    for item in plans:
        for number in item.missing:
            if budget is not None and done >= budget:
                print(json.dumps({"downloaded": done, "failed": failed, "stopped": "limit"}))
                return 0
            try:
                path = download_episode(client, item, number, ffmpeg)
            except Exception as error:  # noqa: BLE001 - 单集失败不打断整轮
                failed += 1
                print(f"HG-{item.drama.id} E{number} failed: {error}")
                continue
            done += 1
            print(f"HG-{item.drama.id} E{number} -> {path}")
        # 新下的集立刻带资料：只用 Peach 采集的剧也要有剧名、标签与封面。
        try:
            write_sidecars(item, client=client)
        except Exception as error:  # noqa: BLE001 - 资料失败不推翻已完成的集
            failed += 1
            print(f"HG-{item.drama.id} sidecars failed: {error}")
    print(json.dumps({"downloaded": done, "failed": failed}))
    return 0 if not failed else 1


def dramas_from_database(db_path: Path) -> list[tuple[Drama, Path]]:
    """既有多媒体库：剧目表给出标题、分类、简介与目录，标签表给出标签。

    列名与造句都写在 `resources/huangguo.json` 的 `legacy` 里：外部库的列名是数据，
    不是这个工具的界面文字；按下标取值，避免在这里再抄一遍中文字段名。
    """
    if not db_path.is_file():
        raise SystemExit(f"no such database: {db_path}")
    legacy = LEGACY
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        tags = {}
        for row in connection.execute(legacy["tag_sql"]):
            tags.setdefault(row[0], []).append(row[1])
        episodes = {}
        for row in connection.execute(legacy["episode_sql"]):
            episodes.setdefault(row[0], []).append(
                Episode(row[1], row[2] or "", row[3] or 0))
        result = []
        for row in connection.execute(legacy["drama_sql"]):
            if row[1] not in CATEGORY_FOLDERS:
                continue
            drama = Drama(id=row[0], category=row[1], title=row[2], finished=bool(row[3]),
                          episodes=sorted(episodes.get(row[0], []), key=lambda e: e.number),
                          description=row[4] or "", tags=sorted(tags.get(row[0], [])))
            result.append((drama, Path(row[5])))
        return result
    finally:
        connection.close()


def run_sidecars(args) -> int:
    written = dramas = 0
    if args.from_db:
        for drama, folder in dramas_from_database(Path(args.from_db)):
            if not folder.is_dir():
                print(f"HG-{drama.id} skipped: {folder} is not a directory")
                continue
            present = sorted(on_disk(folder))
            written += write_sidecars(DramaPlan(drama, folder, present))
            dramas += 1
    else:
        client = build_client(args)
        plans, stats = discover(client, Path(args.root), chosen_categories(args),
                                max_pages=args.max_pages)
        print(json.dumps(stats, ensure_ascii=False))
        for item in plans:
            written += write_sidecars(item, client=client)
            dramas += 1
    print(json.dumps({"dramas": dramas, "nfo": written}))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Huangguo short-drama channel")
    parser.add_argument("mode", choices=("discover", "download", "sidecars"))
    parser.add_argument("--root", default=r"D:\hg", help="media root holding category folders")
    parser.add_argument("--site", default=DEFAULT_SITE)
    parser.add_argument("--categories", default=",".join(CATEGORY_IDS))
    parser.add_argument("--cache", default="")
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--max-pages", type=int, default=None)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--from-db", default="")
    args = parser.parse_args(argv)
    if args.mode == "discover":
        return run_discover(args)
    if args.mode == "download":
        return run_download(args)
    return run_sidecars(args)


if __name__ == "__main__":
    raise SystemExit(main())
