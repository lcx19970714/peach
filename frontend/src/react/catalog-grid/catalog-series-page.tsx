/* 目录的「按剧」一屏：一部剧一张卡，取 `/api/series`（`src/peach/web_catalog.py` 的 `q_series_items`）。
 *
 * 卡上是这部剧的封面、剧名、标签，和两个数字：看到第几集、一共几集。整张卡接着看你在的那一集，
 * 右下角的播放键是它的下一集。这一格读的是播放记录（心跳），点开详情看一眼再退出来不会让它往前走。
 * 封面只有一集装了，服务端按剧挑一张给所有集共用。
 *
 * 筛选与排序照目录那一套走同一个查询串（`catalogParams`）：筛的是集，一部剧留下几集卡上就是几集。
 *
 * 续页与目录同一套判据：哨兵接近视口底部就取下一页，失败留一条可重试的说明，之后只有手动才再试。 */
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { useInfiniteQuery } from '@tanstack/react-query';
import { coverUrl } from '@peach/card-art';
import { requestErrorMessage } from '@peach/legacy/core';
import { activityStatusHtml, LOAD_MORE_STATUS } from '@peach/legacy/ui';

import { apiGet } from '../../api';
import { Button } from '@/components/base/buttons/button';
import { LOAD_MORE_MARGIN, RetryNote } from '../components/grid-reveal';
import { SkeletonContent } from '../components/skeleton-content';
import { EmptyStateView } from '../components/empty-state';
import { CardTags, Icon } from '../components/card-meta';
import { spriteGlyph } from '../components/sprite-glyph';
import { interfaceLanguage, t } from '../../i18n';
import { catalogParams } from './catalog-grid';
import type { CatalogGridProps, MediaItem } from './types';

/** 一页几张剧卡：三列屏上正好铺满三行。 */
const SERIES_BATCH = 36;

const PLAY = spriteGlyph('skip-forward');

/** `/api/series` 的一集。`number` 是文件名里 SxxEyy 的集号，认不出来是 0。 */
export interface SeriesEpisode {
  id: number;
  name: string;
  number: number;
}

/** `/api/series` 的一部剧：`id` 是你看到的那一集（一集都没看是首集），`position` 是第几集（0 = 还没看），
 *  `next` 是它的下一集。 */
export interface SeriesRow {
  id: number | null;
  series_id: number;
  name: string;
  episodes: number;
  position: number;
  next: SeriesEpisode | null;
  size: number;
  last_played: string | number | null;
  updated_at: string | null;
  has_cover: boolean;
  cover_key: string;
  cover_version: string;
  tags: string[];
}

interface SeriesPage { total: number; items: SeriesRow[] }

/** 剧目的最近更新时间：库里最新一集的入库时刻，按当前界面语言的本地时间写。 */
export function seriesUpdatedText(value: string | null | undefined): string {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return new Intl.DateTimeFormat(interfaceLanguage, {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(date);
}

/** 一页的地址：目录的筛选、排序与种子原样带过去，只有翻页那两项是这一屏自己的。 */
const seriesUrl = (filters: Record<string, string>, offset: number) => {
  const query = new URLSearchParams(catalogParams(filters, false));
  query.set('limit', String(SERIES_BATCH));
  query.set('offset', String(offset));
  return `/api/series?${query}`;
};

export function CatalogSeriesPage(props: CatalogGridProps) {
  const filters = props.filters || {};
  const params = catalogParams(filters, false);
  const revision = props.revision || 0;
  const result = useInfiniteQuery({
    queryKey: ['catalog-series', params, revision],
    queryFn: ({ pageParam, signal }) => apiGet<SeriesPage>(seriesUrl(filters, pageParam), signal),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((count, page) => count + page.items.length, 0);
      return loaded < (last.total || 0) ? loaded : undefined;
    },
  });
  const rows = useMemo(() => result.data?.pages.flatMap((page) => page.items) || [], [result.data]);
  const total = Number(result.data?.pages[0]?.total ?? rows.length);

  /* 一次取数落定就告诉壳一次：壳里 `await` 这次重读的调用方据此放行。 */
  const settled = useRef<number | null>(null);
  useEffect(() => {
    if (result.isPending || settled.current === revision) return;
    settled.current = revision;
    props.settled?.(revision);
  }, [result.isPending, revision]);

  /* 读数排到微任务里报，同目录网格：壳画读数会顺带重排页头。 */
  useEffect(() => {
    if (!result.data) return undefined;
    let live = true;
    queueMicrotask(() => { if (live) props.onCount?.(total, rows.length) });
    return () => { live = false };
  }, [result.data, total, rows.length]);
  useEffect(() => { if (result.isError) props.onCountFailed?.() }, [result.isError]);

  const open = useCallback((row: SeriesRow, anchor: HTMLElement) => {
    if (row.id != null) props.actions.open({ id: row.id } as MediaItem, anchor);
  }, [props.actions]);
  /* 播放键是「下一集」：你在第几集那张卡的下一集，没有下一集就不出这枚键。 */
  const playNext = useCallback((row: SeriesRow, anchor: HTMLElement) => {
    const id = row.next?.id;
    if (id != null) props.actions.open({ id } as MediaItem, anchor);
  }, [props.actions]);

  const body = () => {
    if (!result.data) {
      return <RetryNote message={requestErrorMessage(result.error)} onRetry={() => void result.refetch()} />;
    }
    if (!rows.length) {
      /* 这一屏数的是剧，不是文件：一部都没有时给的是「清掉筛选再看看」，不是「馆藏还空着」。 */
      const empty = props.empty?.({ trash: false, libraryEmpty: false });
      return <div data-media-empty="">{empty ? <EmptyStateView content={empty} /> : null}</div>;
    }
    return (
      <>
        <div data-media-grid="" data-series-grid="">
          {rows.map((row) => <SeriesCard key={row.series_id} row={row} tagLabel={props.helpers.tagLabel}
            onOpen={open} onPlayNext={playNext} />)}
        </div>
        {result.hasNextPage
          ? <SeriesMore key={result.data.pages.length} load={async () => {
            const next = await result.fetchNextPage();
            if (next.isFetchNextPageError) throw next.error;
          }} enabled={() => props.canLoadMore?.() !== false} />
          : null}
      </>
    );
  };

  return (
    <div data-media-body="" aria-busy={result.isFetching && !result.isFetchingNextPage}>
      <SkeletonContent pending={result.isPending} skeletonHtml={props.skeletonHtml}>
        {body()}
      </SkeletonContent>
    </div>
  );
}

/** 一张剧卡：封面左下角是「看到第几集 / 一共几集」，右下角是下一集的播放键；标题下面一行标签。
 *  点整张卡接着看你在的那一集，点播放键跳到下一集。 */
function SeriesCard({ row, tagLabel, onOpen, onPlayNext }: {
  row: SeriesRow; tagLabel(tag: string): string;
  onOpen(row: SeriesRow, anchor: HTMLElement): void;
  onPlayNext(row: SeriesRow, anchor: HTMLElement): void;
}) {
  const card = useRef<HTMLElement | null>(null);
  const cover = row.has_cover ? coverUrl({ cover_key: row.cover_key, cover_version: row.cover_version }, 2) : '';
  const open = () => { if (card.current) onOpen(row, card.current) };
  const updated = seriesUpdatedText(row.updated_at);
  return (
    <article ref={card} data-media-card="" data-series-card="" onClick={open}>
      <Button variant="ghost" data-media-open="" aria-label={row.name} onClick={open} />
      <div data-media-pic="" style={{ '--card-ratio': '3 / 4' } as CSSProperties}>
        {cover ? <img src={cover} alt="" loading="lazy" /> : null}
        <span data-series-count="" aria-hidden="true">{row.position} / {row.episodes}</span>
        {row.next ? (
          <Button variant="ghost" data-series-play="" aria-label={t('catalog:wallControls.nextVideo')}
            title={t('catalog:wallControls.nextVideo')}
            onClick={(event) => { event.stopPropagation(); onPlayNext(row, card.current!) }}>
            <PLAY className="size-4" />
          </Button>
        ) : null}
      </div>
      <div data-media-meta="">
        <div data-media-text="">
          <span data-media-title="" title={row.name}>{row.name}</span>
          <div data-media-byline="" data-series-meta="">
            <span data-media-facts="" data-series-facts="">
              <span data-series-episodes=""><Icon name="film" />{t('catalog:catalogList.episodeCount', { total: row.episodes })}</span>
              {updated
                ? <time data-series-updated="" dateTime={row.updated_at || undefined} title={t('catalog:catalogList.lastUpdated')}>
                  <Icon name="calendar" />{t('catalog:catalogList.updatedAt', { time: updated })}
                </time>
                : null}
            </span>
          </div>
          {row.tags.length ? <CardTags tags={row.tags} label={tagLabel} readOnly /> : null}
        </div>
      </div>
    </article>
  );
}

/** 续页哨兵。失败状态不跨页：这一页没接上就停在这里，留一条重试。 */
function SeriesMore({ load, enabled }: { load: () => Promise<void>; enabled(): boolean }) {
  const node = useRef<HTMLDivElement | null>(null);
  const observer = useRef<IntersectionObserver | null>(null);
  const busy = useRef(false);
  const failed = useRef(false);
  const [state, setState] = useState<{ busy: boolean; error: string }>({ busy: false, error: '' });
  const latest = useRef({ load, enabled });
  latest.current = { load, enabled };
  const run = useCallback(async (manual: boolean) => {
    const el = node.current;
    if (busy.current || !el?.isConnected || el.closest('[inert]') || (!manual && failed.current) || !latest.current.enabled()) return;
    busy.current = true;
    failed.current = false;
    setState({ busy: true, error: '' });
    try {
      await latest.current.load();
      if (node.current) setState({ busy: false, error: '' });
    } catch (error) {
      failed.current = true;
      if (node.current) setState({ busy: false, error: requestErrorMessage(error) });
    } finally {
      busy.current = false;
    }
    /* 这一趟没接上新页时哨兵不会重挂，而一直待在视口里的哨兵不会再收到相交通知。 */
    const watching = observer.current;
    if (!failed.current && watching && node.current?.isConnected) {
      watching.unobserve(node.current);
      watching.observe(node.current);
    }
  }, []);
  const attach = useCallback((el: HTMLDivElement | null) => { node.current = el }, []);
  useEffect(() => {
    const el = node.current;
    if (!el) return undefined;
    const watching = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) void run(false);
    }, { rootMargin: LOAD_MORE_MARGIN });
    observer.current = watching;
    watching.observe(el);
    return () => { watching.disconnect(); observer.current = null };
  }, [run]);
  return (
    <>
      <div ref={attach} data-load-more="" hidden={Boolean(state.error)} aria-busy={state.busy || undefined}
        onClick={() => void run(true)}
        dangerouslySetInnerHTML={{ __html: state.error ? '' : activityStatusHtml('linear-dots', LOAD_MORE_STATUS) }} />
      {state.error ? <RetryNote message={state.error} onRetry={() => void run(true)} /> : null}
    </>
  );
}
