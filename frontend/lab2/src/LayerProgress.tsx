import {useEffect, useId, useRef, useState} from 'react';
import type {TileEvent, TileLayer} from 'leaflet';
import {IconButton} from './Icon';

export type LayerProgress = {
  title: string;
  preparing: boolean;
  finished: boolean;
  loadedTiles: number;
  failedTiles: number;
  totalTiles: number;
};

export function preparation(title: string, outcome?: 'complete' | 'failed'): LayerProgress {
  return {title, preparing: !outcome, finished: Boolean(outcome), loadedTiles: 0,
    failedTiles: outcome === 'failed' ? 1 : 0, totalTiles: 0};
}

export function trackTiles(layer: TileLayer, title: string, report: (progress: LayerProgress) => void) {
  const tiles = new Map<HTMLElement, 'pending' | 'loaded' | 'failed'>();
  let finished = false;
  let scheduled = false;
  let started = false;
  function publish() {
    if (scheduled) return;
    scheduled = true;
    queueMicrotask(() => {
      scheduled = false;
      let loadedTiles = 0, failedTiles = 0;
      for (const state of tiles.values()) {
        if (state === 'loaded') loadedTiles++;
        if (state === 'failed') failedTiles++;
      }
      report({title, preparing: false, finished, loadedTiles, failedTiles, totalTiles: tiles.size});
    });
  }
  layer.on('loading', () => {
    tiles.clear();
    started = true;
    finished = false;
    publish();
  });
  layer.on('tileloadstart', ({tile}: TileEvent) => {finished = false; tiles.set(tile, 'pending'); publish();});
  layer.on('tileload', ({tile}: TileEvent) => {if (tiles.has(tile)) {tiles.set(tile, 'loaded'); publish();}});
  layer.on('tileerror', ({tile}: TileEvent) => {if (tiles.has(tile)) {tiles.set(tile, 'failed'); publish();}});
  layer.on('tileunload', ({tile}: TileEvent) => {
    if (!finished && tiles.delete(tile)) {
      if (!tiles.size) finished = true;
      publish();
    }
  });
  layer.on('load', () => {finished = true; publish();});
  return () => {if (!started) report(preparation(title, 'complete'));};
}

function processed(layer: LayerProgress) {
  return layer.finished ? Math.max(1, layer.totalTiles) : layer.loadedTiles + layer.failedTiles;
}

function percent(done: number, total: number) {
  return done >= total ? 100 : Math.floor(done * 100 / total);
}

function Track({layer}: {layer: LayerProgress}) {
  const value = percent(processed(layer), Math.max(1, layer.totalTiles));
  return <span className="layer-progress-track" data-preparing={layer.preparing}
    data-tone={layer.failedTiles ? 'warning' : layer.finished ? 'success' : 'active'}>
    <i style={{width: layer.preparing ? undefined : `${value}%`}} />
  </span>;
}

export function LayerProgressPopover({layers}: {layers: ReadonlyMap<string, LayerProgress>}) {
  const entries = [...layers.entries()];
  const active = entries.filter(([, layer]) => !layer.finished).length;
  const finished = entries.length > 0 && active === 0;
  const hasFailures = entries.some(([, layer]) => layer.failedTiles > 0);
  const overall = percent(entries.reduce((sum, [, layer]) => sum + processed(layer), 0),
    entries.reduce((sum, [, layer]) => sum + Math.max(1, layer.totalTiles), 0));
  const [pinned, setPinned] = useState(false);
  const [hovered, setHovered] = useState(false);
  const [expired, setExpired] = useState(false);
  const previouslyFinished = useRef(false);
  const closeTimer = useRef<number | undefined>(undefined);
  const panelId = useId();
  const expanded = pinned || hovered;

  useEffect(() => {
    if (previouslyFinished.current && !finished) {
      setPinned(false);
      setHovered(false);
    }
    previouslyFinished.current = finished;
    setExpired(false);
    if (!finished || pinned) return;
    const timer = window.setTimeout(() => {
      setExpired(true);
      setHovered(false);
    }, 2000);
    return () => window.clearTimeout(timer);
  }, [finished, pinned]);
  useEffect(() => () => window.clearTimeout(closeTimer.current), []);

  const indeterminate = active > 0 && entries.every(([, layer]) => layer.preparing);
  const visible = entries.length > 0 && !expired;
  return <div className="layer-progress" data-visible={visible} inert={!visible}
    onPointerEnter={event => {
      if (event.pointerType === 'touch') return;
      window.clearTimeout(closeTimer.current);
      setHovered(true);
    }}
    onPointerLeave={() => {
      window.clearTimeout(closeTimer.current);
      closeTimer.current = window.setTimeout(() => setHovered(false), 150);
    }}
    onKeyDown={event => {
      if (event.key === 'Escape' && expanded) {
        event.stopPropagation();
        setPinned(false);
        setHovered(false);
      }
    }}>
    <button type="button" className="layer-progress-pill surface" aria-expanded={expanded}
      aria-controls={panelId} aria-label={pinned ? '取消固定图层加载详情' : '固定图层加载详情'}
      data-tone={finished ? hasFailures ? 'warning' : 'success' : 'active'}
      onClick={() => {if (pinned) setHovered(false); setPinned(!pinned);}}>
      <span className={finished ? 'layer-progress-indicator' : 'layer-progress-indicator spinning'} aria-hidden="true">
        {finished && (hasFailures ? '!' : '✓')}
      </span>
      <strong>{indeterminate ? '计算中…' : `${overall}%`}</strong>
      {entries.length > 1 && <small>{entries.length}层</small>}
      <span className="layer-progress-stack" aria-hidden="true">
        {entries.map(([id, layer]) => <Track key={id} layer={layer} />)}
      </span>
    </button>
    <div className="layer-progress-popover" id={panelId} data-expanded={expanded} inert={!expanded}>
      <section className="layer-progress-card surface" aria-label="图层加载进度">
        <header>
          <div><strong>图层加载进度</strong><small>
            {active ? `${active} 个图层加载中` : hasFailures ? '加载结束，部分请求失败' : '全部完成'}
          </small></div>
          <IconButton name={pinned ? 'lock' : 'unlock'} label={pinned ? '取消固定详情' : '固定详情'}
            aria-pressed={pinned} onClick={() => {if (pinned) setHovered(false); setPinned(!pinned);}} />
        </header>
        <ul>
          {entries.map(([id, layer]) => <li key={id}>
            <div className="layer-progress-label">
              <strong title={layer.title}>{layer.title}</strong>
              <small>{layer.preparing ? '计算中…' : `${percent(processed(layer), Math.max(1, layer.totalTiles))}%`}</small>
            </div>
            <div role="progressbar" aria-label={layer.title}
              aria-valuenow={layer.preparing ? undefined : percent(processed(layer), Math.max(1, layer.totalTiles))}>
              <Track layer={layer} />
            </div>
            {!layer.preparing && <div className="layer-progress-detail">
              {layer.totalTiles > 0 ? `${layer.loadedTiles} / ${layer.totalTiles} 瓦片` : layer.failedTiles ? '获取图层失败' : '已就绪'}
              {layer.totalTiles > 0 && layer.failedTiles > 0 && <span>{layer.failedTiles} 失败</span>}
            </div>}
          </li>)}
        </ul>
      </section>
    </div>
  </div>;
}
