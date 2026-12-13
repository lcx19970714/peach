<!-- translated-from: docs/zh-CN/guide/HUANGGUO.md sha256:ba89fd1487a3 -->

# Huangguo short-drama channel

**English** · [简体中文](../zh-CN/guide/HUANGGUO.md)

This page is for people who keep a short-drama library in Peach: the collector fills the missing episodes of a series into a media folder, and Peach scans them into the ledger. Short dramas have no magnet and no release code, so this is not a download channel — a download channel says where a magnet is sent, while a short-drama library needs a collector that completes a whole series.

The site address, category folder names and sidecar file names live in `resources/huangguo.json`. The default categories are short drama and animated drama, and the layout matches an existing library: `<title> [HG-<id>]/` with `S01E###.mp4` per episode.

## Before you start

- Media root: the folder that holds the category folders, `D:\hg` by default.
- FFmpeg: the site serves HLS playlists, and the collector remuxes them without re-encoding. The command fails outright when Peach cannot find FFmpeg instead of falling back to another path.
- Disk: one episode is usually 30–350 MB.

## Three modes

```bash
# Report which episodes are missing; no downloads
python scripts/huangguo_sync.py discover --root D:\hg

# Fetch playback urls and fill the gaps; --limit caps one run
python scripts/huangguo_sync.py download --root D:\hg --limit 5

# Write sidecars only (NFO, plot); no downloads
python scripts/huangguo_sync.py sidecars --root D:\hg
```

`discover` and `download` walk the site catalogue: 100 items per page, comparing the declared episode count with the files on disk. The detail request happens only when the difference is not zero.

Re-running is safe: episodes already on disk are skipped instead of downloaded again, episodes the site added are found and filled, and `download` writes the NFO, plot and cover for that title once the run is done, so a library filled only by Peach still carries its metadata.

## Living beside an existing collector

Folder names, episode names, covers and plot files use the same conventions as an existing collector (`<title> [HG-<id>]/`, `S01E###.mp4`, `封面.png`, `简介.txt`), so both can write into the same media root:

- Peach reads what the existing collector downloaded; an episode it adds later joins its drama when Peach registers it.
- The existing collector writes no NFO; run `sidecars` once to add tags from what is on disk.

## Migrating an existing library

The site also drops old titles, so an existing library does not have to ask the site again:

```bash
python scripts/huangguo_sync.py sidecars --root D:\hg --from-db D:\hg\黄果数据库.sqlite3
```

It reads the legacy drama, episode and tag tables and writes one NFO beside every episode already on disk, plus the plot file when missing. Identical NFO files are left alone, so running it twice changes nothing.

## On the Peach side

1. Add `D:\hg` as a media library root.
2. Scan, or let Peach discover the new files. Each episode becomes an asset; registering it joins the drama named `<title> [HG-<id>]`: the title becomes its series, and tags come from the NFO beside the episode. Push discovery and a full scan both do this (`huangguo_import.attach`), so new episodes need no manual import run.
3. Browse or filter by series to see a whole title as one collection.

The cover is an image artifact and is not rebuilt on every registration: `scripts/huangguo_drama_import.py --apply` installs `封面.png` from the same folder as the drama cover (it only reports a plan by default); an existing cover is left alone.

`[HG-<id>]` is not read as a release code: it has the same shape as a Japanese studio code, and treating it as one would send every short drama down the JAV source chain and list it among JAV works. The rule lives in `catalog_rules.is_drama_tag`.

## Limits

- Playback urls are signed and expire; each download asks for a fresh one.
- The collector writes no ledger rows. It drops files and sidecars; metadata enters through Peach's scan and local NFO rules.
- No quality upgrade and no deduplication: a higher-quality re-release means deleting the old file and filling the gap again.
- Failed episodes get no cooldown and are retried next run; when everything fails, check FFmpeg, disk and network instead of re-running.
