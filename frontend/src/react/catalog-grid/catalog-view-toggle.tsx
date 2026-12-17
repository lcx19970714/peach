import type { ReactNode } from 'react';
import { Radio } from 'react-aria-components';
import { RiLayoutGridLine, RiListUnordered } from '@remixicon/react';
import { SEGMENTED_GLASS_TRACK, SEGMENT_GLASS } from '../components/segmented';
import { GlassSegmentGroup } from '../components/glass-segments';
import { spriteGlyph } from '../components/sprite-glyph';
import { setCatalogView, useCatalogView } from './catalog-view';
import { t } from '../../i18n';

const SERIES_GLYPH = spriteGlyph('file-stack');

/** 下排显示工具顺序与馆藏一致：卡片尺寸、卡片／列表、按剧、文件夹。 */
export function CatalogDisplayControls({ cardLayout, folders, series }:
{ cardLayout?: ReactNode; folders?: ReactNode; series?: boolean }) {
  const view = useCatalogView();
  return <>{shownView(view, series) === 'cards' ? cardLayout : null}<CatalogViewToggle series={series} />{folders}</>;
}

/** 按剧只在摆得出这一档的屏上算一档：其余屏存的是按剧，画的仍是卡片，开关也就照卡片显示。 */
const shownView = (view: string, series?: boolean) => (series || view !== 'series' ? view : 'cards');

/** `series` 只在那几屏真有按剧的取数时摆出来（首页的目录）；其余屏照旧两档。 */
export function CatalogViewToggle({ series }: { series?: boolean }) {
  const value = shownView(useCatalogView(), series);
  return <GlassSegmentGroup aria-label={t('catalog:catalogList.viewMode')} orientation="horizontal" value={value} onChange={setCatalogView}
    data-entity-layout="" className={SEGMENTED_GLASS_TRACK}>
    <Radio value="cards" aria-label={t('catalog:catalogList.viewCards')} className={SEGMENT_GLASS} data-glass-segment="">
      <span title={t('catalog:catalogList.viewCards')} className="flex size-full items-center justify-center"><RiLayoutGridLine aria-hidden="true" className="size-4" /></span>
    </Radio>
    <Radio value="list" aria-label={t('catalog:catalogList.viewList')} className={SEGMENT_GLASS} data-glass-segment="">
      <span title={t('catalog:catalogList.viewList')} className="flex size-full items-center justify-center"><RiListUnordered aria-hidden="true" className="size-4" /></span>
    </Radio>
    {series ? (
      <Radio value="series" aria-label={t('catalog:shared.series')} className={SEGMENT_GLASS} data-glass-segment="">
        <span title={t('catalog:shared.series')} className="flex size-full items-center justify-center"><SERIES_GLYPH className="size-4" /></span>
      </Radio>
    ) : null}
  </GlassSegmentGroup>;
}
