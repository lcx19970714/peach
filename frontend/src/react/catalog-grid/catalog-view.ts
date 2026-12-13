import { useSyncExternalStore } from 'react';
import { appSettingsStore } from '../../appearance/settings';

/** 目录的这一屏怎么摆：逐张作品的卡片、逐张作品的列表，或按剧聚合一剧一张卡。 */
export type CatalogView = 'cards' | 'list' | 'series';
export function catalogView(): CatalogView {
  return appSettingsStore().value.catalogView;
}

export function setCatalogView(view: string) {
  const store = appSettingsStore();
  store.value.catalogView = view === 'list' ? 'list' : view === 'series' ? 'series' : 'cards';
  store.save();
}

export const useCatalogView = () => useSyncExternalStore(appSettingsStore().subscribe, catalogView, () => 'cards' as const);
