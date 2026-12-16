import L from 'leaflet';

type TileRequest = {signal: AbortSignal; load: () => Promise<void>};

// Leave room for workspace requests on HTTP/1 connections.
const pending: TileRequest[] = [];
let loading = 0;

function loadNextTiles() {
  while (loading < 4 && pending.length) {
    const request = pending.shift()!;
    if (request.signal.aborted) continue;
    loading++;
    void request.load().finally(() => {loading--; loadNextTiles();});
  }
}

export class AnalysisTiles extends L.GridLayer {
  private requests = new WeakMap<HTMLElement, AbortController>();

  constructor(private template: string, options: L.GridLayerOptions) {
    super(options);
    this.on('tileunload', ({tile}: L.TileEvent) => this.requests.get(tile)?.abort());
  }

  createTile(coords: L.Coords, done: L.DoneCallback): HTMLElement {
    const tile = document.createElement('img');
    tile.alt = '';
    tile.decoding = 'async';
    const request = new AbortController();
    this.requests.set(tile, request);
    pending.push({signal: request.signal, load: async () => {
      let imageUrl: string | undefined;
      try {
        const signal = AbortSignal.any([request.signal, AbortSignal.timeout(25_000)]);
        const url = L.Util.template(this.template, {x: coords.x, y: coords.y, z: coords.z});
        const response = await fetch(url, {signal});
        if (!response.ok) throw new Error(`Tile HTTP ${response.status}`);
        imageUrl = URL.createObjectURL(await response.blob());
        if (request.signal.aborted) return;
        tile.src = imageUrl;
        await tile.decode();
        if (!request.signal.aborted) done(undefined, tile);
      } catch (error) {
        if (!request.signal.aborted) done(error instanceof Error ? error : new Error(String(error)), tile);
      } finally {
        if (imageUrl) URL.revokeObjectURL(imageUrl);
        this.requests.delete(tile);
      }
    }});
    loadNextTiles();
    return tile;
  }
}
