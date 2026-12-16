import L from 'leaflet';
import {ApiError} from './api';

type TileRequest = {signal: AbortSignal; priority: () => number; load: () => Promise<void>};
type TileResult = {requestId?: string; cache?: string; server?: string; headers?: number; body?: number; decode?: number};
type TileGrid = {_tiles: Record<string, {el: HTMLElement; coords: L.Coords; current: boolean}>;
  _tileZoom: number; _removeTile: (key: string) => void};

let pending: TileRequest[] = [];
let loading = 0;
let frame = 0;
const debug = () => new URLSearchParams(location.search).get('tileDebug') === '1';

function scheduleTiles() {
  if (frame) return;
  frame = requestAnimationFrame(() => {
    frame = 0;
    pending = pending.filter(request => !request.signal.aborted);
    pending.sort((a, b) => a.priority() - b.priority());
    while (loading < 4 && pending.length) {
      const request = pending.shift()!;
      if (request.signal.aborted) continue;
      loading++;
      void request.load().finally(() => {loading--; scheduleTiles();});
    }
  });
}

function waitForRetry(signal: AbortSignal) {
  return new Promise<void>(resolve => {
    const finish = () => {
      window.clearTimeout(timer);
      signal.removeEventListener('abort', finish);
      resolve();
    };
    const timer = window.setTimeout(finish, 200 + Math.random() * 200);
    signal.addEventListener('abort', finish, {once: true});
    if (signal.aborted) finish();
  });
}

function isTransient(error: unknown) {
  return error instanceof ApiError ? [429, 500, 502, 503, 504].includes(error.status) :
    error instanceof TypeError || (error instanceof DOMException && error.name === 'TimeoutError');
}

export class AnalysisTiles extends L.TileLayer {
  private requests = new WeakMap<HTMLElement, AbortController>();
  private failures = new Map<HTMLElement, Error>();
  private view?: L.Map;
  private viewStarted = 0;
  private loaded = 0;

  constructor(template: string, options: L.TileLayerOptions, private report: (failures: readonly Error[]) => void) {
    super(template, options);
    this.on('tileunload', ({tile}: L.TileEvent) => {
      this.requests.get(tile)?.abort();
      if (this.failures.delete(tile)) this.report([...this.failures.values()]);
    });
    this.on('loading', () => {
      this.viewStarted = performance.now();
      this.loaded = 0;
    });
    this.on('tileload', () => {
      this.loaded++;
      if (this.loaded === 1 && debug()) console.debug('[analysis tiles] first visible tile', performance.now() - this.viewStarted);
    });
    this.on('load', () => {
      if (debug()) console.debug('[analysis tiles] view settled', {ms: performance.now() - this.viewStarted,
        loaded: this.loaded, failed: this.failures.size});
    });
  }

  onAdd(view: L.Map): this {
    this.view = view;
    super.onAdd(view);
    view.on('moveend', this.cancelOutsideView, this);
    return this;
  }

  onRemove(view: L.Map): this {
    view.off('moveend', this.cancelOutsideView, this);
    super.onRemove(view);
    this.view = undefined;
    return this;
  }

  // Hook used by Leaflet 1.9 during a zoom change. Keep finished parent tiles for its transitions.
  _abortLoading() {
    const grid = this as unknown as TileGrid;
    for (const [key, tile] of Object.entries(grid._tiles)) {
      if (tile.coords.z !== grid._tileZoom && this.requests.has(tile.el)) grid._removeTile(key);
    }
  }

  private cancelOutsideView() {
    // Leaflet has already updated the current-tile flags before this moveend listener.
    const grid = this as unknown as TileGrid;
    for (const [key, tile] of Object.entries(grid._tiles)) {
      if (!tile.current && (this.requests.has(tile.el) || this.failures.has(tile.el))) grid._removeTile(key);
    }
    scheduleTiles();
  }

  private priority(coords: L.Coords) {
    const view = this.view;
    if (!view) return Infinity;
    const point = view.project(view.getCenter(), coords.z).unscaleBy(this.getTileSize());
    const world = 2 ** coords.z;
    const dx = ((coords.x + .5 - point.x) % world + world) % world;
    return Math.hypot(Math.min(dx, world - dx), coords.y + .5 - point.y);
  }

  createTile(coords: L.Coords, done: L.DoneCallback): HTMLElement {
    const tile = document.createElement('img');
    tile.alt = '';
    tile.decoding = 'async';
    const request = new AbortController();
    const enqueued = performance.now();
    this.requests.set(tile, request);
    pending.push({signal: request.signal, priority: () => this.priority(coords), load: async () => {
      const started = performance.now();
      const attempts: TileResult[] = [];
      try {
        for (let attempt = 0; attempt < 2; attempt++) {
          const timing: TileResult = {};
          attempts.push(timing);
          const timeout = Math.min(32_000, Math.max(1, Math.round(38_000 - (performance.now() - started))));
          try {
            await this.loadTile(coords, tile, request.signal, timeout, timing);
            if (!request.signal.aborted) done(undefined, tile);
            break;
          } catch (error) {
            if (request.signal.aborted) break;
            if (attempt || !isTransient(error)) throw error;
            await waitForRetry(request.signal);
            if (request.signal.aborted) break;
          }
        }
      } catch (error) {
        if (!request.signal.aborted) {
          const failure = error instanceof Error ? error : new Error(String(error));
          this.failures.set(tile, failure);
          this.report([...this.failures.values()]);
          done(failure, tile);
        }
      } finally {
        this.requests.delete(tile);
        if (debug()) console.debug('[analysis tile]', {z: coords.z, queue: started - enqueued, ms: performance.now() - started,
          outcome: request.signal.aborted ? 'cancelled' : this.failures.has(tile) ? 'failed' : 'loaded', attempts});
      }
    }});
    scheduleTiles();
    return tile;
  }

  private async loadTile(coords: L.Coords, tile: HTMLImageElement, signal: AbortSignal, timeout: number, timing: TileResult) {
    const started = performance.now();
    const response = await fetch(this.getTileUrl(coords), {signal: AbortSignal.any([signal, AbortSignal.timeout(timeout)])});
    timing.headers = performance.now() - started;
    timing.requestId = response.headers.get('X-Tile-Request-Id') ?? undefined;
    timing.cache = response.headers.get('X-Tile-Cache') ?? undefined;
    timing.server = response.headers.get('Server-Timing') ?? undefined;
    if (!response.ok) {
      const {detail} = await response.json().catch(() => ({}));
      throw new ApiError('分析瓦片加载失败。', response.status, detail?.code);
    }
    const blob = await response.blob();
    const decodeStarted = performance.now();
    timing.body = decodeStarted - started - timing.headers;
    signal.throwIfAborted();
    const imageUrl = URL.createObjectURL(blob);
    try {
      tile.src = imageUrl;
      await tile.decode();
      timing.decode = performance.now() - decodeStarted;
    } finally {
      URL.revokeObjectURL(imageUrl);
    }
  }
}
