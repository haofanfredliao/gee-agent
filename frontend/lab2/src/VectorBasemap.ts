import type L from 'leaflet';
import {maplibreGL} from '@maplibre/maplibre-gl-leaflet';
import {setWorkerUrl, type MapSourceDataEvent} from 'maplibre-gl';
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url';
import 'maplibre-gl/dist/maplibre-gl.css';

export type VectorStyle = 'liberty' | 'dark';

const credit = '<a href="https://openfreemap.org/">OpenFreeMap</a> © <a href="https://openmaptiles.org/">OpenMapTiles</a> · '
  + 'Data © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';

export function addVectorBasemap(view: L.Map, style: VectorStyle, onUnavailable: () => void, onReady: () => void) {
  setWorkerUrl(workerUrl);
  const layer = maplibreGL({style: `https://tiles.openfreemap.org/styles/${style}`, interactive: false,
    minZoom: 0, attributionControl: {customAttribution: credit}});
  try {
    layer.addTo(view);
  } catch (error) {
    // The adapter can append its container before WebGL initialization fails.
    if (!layer.getMaplibreMap()) layer.onRemove = function () {this.getContainer()?.remove(); return this;};
    layer.remove();
    throw error;
  }
  const map = layer.getMaplibreMap();
  const deadline = window.setTimeout(onUnavailable, 12000);
  const onSource = (event: MapSourceDataEvent) => {
    if (event.source.type !== 'vector' || event.tile?.state !== 'loaded') return;
    window.clearTimeout(deadline);
    map.off('sourcedata', onSource);
    onReady();
  };
  map.on('sourcedata', onSource);
  return () => {
    window.clearTimeout(deadline);
    map.off('sourcedata', onSource);
    layer.remove();
  };
}
