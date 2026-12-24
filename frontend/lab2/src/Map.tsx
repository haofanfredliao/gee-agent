import {useEffect, useRef} from 'react';
import L from 'leaflet';
import {AnalysisTiles} from './AnalysisTiles';
import {trackTiles, type LayerProgress} from './LayerProgress';
import {ApiError, type AnalysisSource, type Bbox, type DrawingLayer, type GeometryInput, type MapLayer, type Position} from './api';
import {drawingColor} from './drawings';
import '@geoman-io/leaflet-geoman-free';
import '@geoman-io/leaflet-geoman-free/dist/leaflet-geoman.css';
import 'leaflet/dist/leaflet.css';
export type MapMode = 'navigate' | 'inspect' | 'edit' | 'move' | GeometryInput['type'];
const drawModes = {point: 'Marker', line: 'Line', polygon: 'Polygon', rectangle: 'Rectangle'} as const;
function outlineStyle(color: string): L.PathOptions {
  return {color, fillColor: color, weight: 3, fillOpacity: .055, className: 'drawing-path'};
}
function isDrawMode(mode: MapMode): mode is keyof typeof drawModes {
  return Object.hasOwn(drawModes, mode);
}
export const basemapOptions = [
  {key: 'light', name: 'CARTO 浅色'},
  {key: 'liberty', name: 'OpenFreeMap 经典街道'},
  {key: 'street', name: 'OSM 街道'},
  {key: 'satellite', name: 'Esri 卫星影像'},
  {key: 'dark', name: 'OpenFreeMap 深色'},
] as const;
export type BaseMap = typeof basemapOptions[number]['key'];
export const basemapKey = 'gee-workbench-basemap';
export function preferredBasemap(): BaseMap {
  try {
    const saved = localStorage.getItem(basemapKey);
    return basemapOptions.find(item => item.key === saved)?.key ?? basemapOptions[0].key;
  } catch { /* Browser storage can be unavailable. */ }
  return basemapOptions[0].key;
}

interface Props {
  base: BaseMap;
  cartoBasemapUrl?: string | null;
  layers: MapLayer[];
  mode: MapMode;
  draft: GeometryInput | null;
  drawings: DrawingLayer[];
  drawingTarget: string;
  selectedFeature: string;
  onPick: (source: AnalysisSource) => void;
  onFeature: (layerId: string, featureId: string) => void;
  onEdit: (layerId: string, featureId: string, geometry: GeometryInput) => void;
  onExit: () => void;
  focus: {bounds: Bbox; timestamp: number} | null;
  layoutRevision: number;
  activeLayer: string;
  onClick: (lon: number, lat: number) => void;
  onDraw: (shape: GeometryInput) => void;
  onViewport: (bounds: Bbox) => void;
  onTileError: (message: string) => void;
  onAnalysisNotice: (message: string) => void;
  onLayerProgress: (id: string, progress: LayerProgress | null) => void;
  onTileAuthError?: (error: ApiError) => void;
  onBasemapFallback: () => void;
}

const basemaps = {
  street: {
    url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    credit: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  },
  carto: {
    credit: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors, &copy; <a href="https://carto.com/attributions">CARTO</a>',
  },
  satellite: {
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    credit: 'Tiles &copy; Esri, Maxar, Earthstar Geographics and the GIS User Community',
  },
};

function boundsOf([west, south, east, north]: Bbox): L.LatLngBoundsExpression {
  return [[south, west], [north, east]];
}

function shapeLayer(shape: GeometryInput, color = drawingColor(), interactive = false) {
  const style = {...outlineStyle(color), interactive};
  if (shape.type === 'rectangle') return L.rectangle(boundsOf(shape.bounds), style);
  if (shape.type === 'point') {
    const [lon, lat] = shape.coordinates;
    return L.marker([lat, lon], {icon: pointIcon(color), keyboard: false, interactive});
  }
  const positions = shape.vertices.map(([lon, lat]): L.LatLngTuple => [lat, lon]);
  return shape.type === 'polygon' ? L.polygon(positions, style) : L.polyline(positions, style);
}

function toShape(layer: L.Layer, type: GeometryInput['type']): GeometryInput | undefined {
  const position = (value: L.LatLng): Position => [value.wrap().lng, value.lat];
  if (type === 'point' && layer instanceof L.Marker) {
    const coordinates = position(layer.getLatLng());
    if (Math.abs(coordinates[1]) <= 85) return {type, coordinates};
  }
  if (type === 'rectangle' && layer instanceof L.Rectangle) {
    const bounds = layer.getBounds();
    if (bounds.getEast() - bounds.getWest() > 5 || bounds.getNorth() - bounds.getSouth() > 5 ||
        bounds.getWest() < -180 || bounds.getEast() > 180 || bounds.getSouth() < -85 || bounds.getNorth() > 85 ||
        bounds.getWest() === bounds.getEast() || bounds.getSouth() === bounds.getNorth()) return;
    return {type, bounds: [bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()]};
  }
  if ((type === 'polygon' || type === 'line') && layer instanceof L.Polyline) {
    const vertices = layer.getLatLngs().flat() as L.LatLng[];
    const positions = vertices.map(position);
    if (positions.length > 500 || positions.some(([, lat]) => Math.abs(lat) > 85) ||
        new Set(positions.map(value => value.join(','))).size < (type === 'polygon' ? 3 : 2)) return;
    return {type, vertices: positions, geodesic: true};
  }
}

function pointIcon(color: string) {
  return L.divIcon({className: 'drawing-point', iconSize: [24, 24], iconAnchor: [12, 12],
    html: `<span class="drawing-point-dot" style="--point-color:${color}"></span>`});
}

type Overlay = {data: MapLayer; layer: L.Layer; ready?: boolean; previous?: L.GridLayer; notice?: string};

export function WorkspaceMap(props: Props) {
  const host = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const overlays = useRef(new Map<string, Overlay>());
  const displayedBase = useRef<(() => void) | null>(null);
  const events = useRef(props);
  const workingVertices = useRef(0);
  const enableDraw = useRef<(mode: MapMode) => void>(() => {});
  const drawn = useRef(new Map<string, {geometry: GeometryInput; layer: L.Marker | L.Path; groupId: string; color: string}>());
  const color = drawingColor(props.drawings.find(group => group.id === props.drawingTarget)?.colorIndex);
  events.current = props;

  useEffect(() => {
    if (!host.current) return;
    const view = L.map(host.current, {maxZoom: 18, zoomControl: false}).setView([22.36, 114.13], 10);
    view.createPane('analysis').style.zIndex = '270';
    L.control.scale({imperial: false, position: 'bottomleft'}).addTo(view);
    L.control.zoom({position: 'bottomright'}).addTo(view);
    const container = host.current;
    const reportViewport = () => {
      const bounds = view.getBounds();
      events.current.onViewport([bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()]);
    };
    view.on('moveend', reportViewport);
    reportViewport();
    view.pm.setGlobalOptions({exitModeOnEscape: false, finishOnEnter: false});
    enableDraw.current = mode => {
      view.pm.disableDraw();
      workingVertices.current = 0;
      if (!isDrawMode(mode)) return;
      const {drawings, drawingTarget} = events.current;
      const color = drawingColor(drawings.find(group => group.id === drawingTarget)?.colorIndex);
      const style = outlineStyle(color);
      view.pm.enableDraw(drawModes[mode], {
        continueDrawing: true, snappable: false, allowSelfIntersection: false,
        pathOptions: style, templineStyle: style, hintlineStyle: {...style, dashArray: '4 5'},
        ...(mode === 'line' || mode === 'polygon' ? {finishOn: 'dblclick'} : {}),
        ...(mode === 'point' ? {markerStyle: {icon: pointIcon(color)}} : {}),
      });
    };
    view.on('pm:drawstart', ({workingLayer}) => {
      workingVertices.current = 0;
      workingLayer.on('pm:vertexadded', () => { workingVertices.current++; });
    });
    view.on('pm:create', ({shape, layer}) => {
      const type = Object.entries(drawModes).find(([, value]) => value === shape)?.[0] as GeometryInput['type'] | undefined;
      const geometry = type && toShape(layer, type);
      layer.remove();
      workingVertices.current = 0;
      if (geometry) events.current.onDraw(geometry);
      else events.current.onTileError('图形无效或超出绘制范围，请调整后重画。');
    });
    view.on('click', (event: L.LeafletMouseEvent) => {
      const {mode, onClick} = events.current;
      const {lng, lat} = event.latlng.wrap();
      if (mode === 'inspect') onClick(lng, lat);
      if (mode === 'rectangle') workingVertices.current = 1;
    });
    const focusMap = (event: PointerEvent) => {
      if (event.target instanceof Element && !event.target.closest('.leaflet-control')) container.focus({preventScroll: true});
    };
    const useMapKey = (event: KeyboardEvent) => {
      if (event.target !== container || event.isComposing || event.keyCode === 229) return;
      const {mode, onExit} = events.current;
      if (event.key === 'Escape' && mode !== 'navigate') {
        event.preventDefault();
        event.stopPropagation();
        if (isDrawMode(mode) && workingVertices.current) enableDraw.current(mode);
        else onExit();
      }
      if (event.key === 'Enter' && isDrawMode(mode)) {
        event.preventDefault();
        view.pm.finishDraw();
      }
      if (event.key === 'Backspace' && isDrawMode(mode)) {
        event.preventDefault();
        if (!workingVertices.current) return;
        if (mode === 'rectangle' || workingVertices.current === 1) enableDraw.current(mode);
        else if (mode === 'polygon' || mode === 'line') {
          // Geoman's toolbar uses this method for its Remove last vertex action.
          const tool = view.pm.Draw[drawModes[mode]] as unknown as {_removeLastVertex(): void};
          tool._removeLastVertex();
          workingVertices.current--;
        }
      }
    };
    container.addEventListener('pointerdown', focusMap);
    container.addEventListener('keydown', useMapKey);
    const observer = new ResizeObserver(() => view.invalidateSize());
    observer.observe(container);
    map.current = view;
    const layerCache = drawn.current;
    const overlayCache = overlays.current;
    return () => {
      observer.disconnect();
      container.removeEventListener('pointerdown', focusMap);
      container.removeEventListener('keydown', useMapKey);
      view.pm.disableDraw();
      displayedBase.current?.();
      displayedBase.current = null;
      view.remove();
      map.current = null;
      overlayCache.clear();
      layerCache.clear();
    };
  }, []);

  useEffect(() => { enableDraw.current(props.mode); }, [props.mode, color]);

  useEffect(() => {
    const view = map.current;
    if (!view) return;
    const active = new Set<string>();
    props.drawings.forEach(group => {
      if (!group.visible) return;
      const color = drawingColor(group.colorIndex);
      for (const feature of group.features) {
        active.add(feature.id);
        let item = drawn.current.get(feature.id);
        if (item && (item.geometry !== feature.geometry || item.color !== color || item.groupId !== group.id)) {
          item.layer.remove();
          drawn.current.delete(feature.id);
          item = undefined;
        }
        if (!item) {
          const layer = shapeLayer(feature.geometry, color, true);
          const entry = {geometry: feature.geometry, layer, color, groupId: group.id};
          item = entry;
          layer.on('click', (event: L.LeafletMouseEvent) => {
            const {mode, onFeature} = events.current;
            if (!isDrawMode(mode) && mode !== 'inspect') {
              L.DomEvent.stopPropagation(event.originalEvent);
              onFeature(group.id, feature.id);
            }
          });
          const update = () => {
            const geometry = toShape(layer, feature.geometry.type);
            if (geometry) {
              entry.geometry = geometry;
              events.current.onEdit(group.id, feature.id, geometry);
            } else {
              // Re-add the last valid rendering if an edit exceeds a geometry limit.
              if (entry.geometry.type === 'point' && layer instanceof L.Marker) {
                const [lon, lat] = entry.geometry.coordinates;
                layer.setLatLng([lat, lon]);
              } else if (layer instanceof L.Rectangle && entry.geometry.type === 'rectangle') {
                layer.setBounds(boundsOf(entry.geometry.bounds));
              } else if (layer instanceof L.Polyline && (entry.geometry.type === 'line' || entry.geometry.type === 'polygon')) {
                layer.setLatLngs(entry.geometry.vertices.map(([lon, lat]): L.LatLngTuple => [lat, lon]));
              }
              events.current.onTileError('编辑超出图形范围，已恢复上一个有效形状。');
            }
          };
          layer.on('pm:edit', update);
          layer.on('pm:dragend', update);
          layer.addTo(view);
          drawn.current.set(feature.id, item);
        }
        const selected = props.selectedFeature === feature.id;
        const interact = !group.locked && selected;
        const marker = item.layer instanceof L.Marker;
        const canDrag = interact && (props.mode === 'move' || props.mode === 'edit' && marker);
        const canEdit = interact && props.mode === 'edit' && !marker;
        const pm = item.layer.pm;
        if (!canEdit && pm.enabled()) pm.disable();
        if (!canDrag && pm.layerDragEnabled()) pm.disableLayerDrag();
        if (canEdit && !pm.enabled()) pm.enable({allowSelfIntersection: false});
        if (canDrag && !pm.layerDragEnabled()) pm.enableLayerDrag();
        item.layer.getElement()?.classList.toggle('drawing-selected', selected);
        item.layer.getElement()?.classList.toggle('drawing-moving', canDrag);
        item.layer.getElement()?.classList.toggle('drawing-passive', isDrawMode(props.mode) || props.mode === 'inspect');
      }
    });
    for (const [id, item] of drawn.current) {
      if (!active.has(id)) {
        item.layer.remove();
        drawn.current.delete(id);
      }
    }
  }, [props.drawings, props.mode, props.selectedFeature]);

  useEffect(() => {
    const view = map.current;
    if (!view) return;
    const choice = props.base;
    let disposed = false;
    let remove: (() => void) | undefined;
    const ready = () => {
      if (disposed || !remove) return;
      displayedBase.current?.();
      displayedBase.current = remove;
    };
    const cleanup = () => {
      disposed = true;
      if (remove !== displayedBase.current) remove?.();
    };
    if (choice === 'liberty' || choice === 'dark') {
      const onUnavailable = () => {if (!disposed) events.current.onBasemapFallback();};
      void import('./VectorBasemap').then(({addVectorBasemap}) => {
        if (!disposed) remove = addVectorBasemap(view, choice, onUnavailable, ready);
      }).catch(onUnavailable);
      return cleanup;
    }
    const base = choice === 'light'
      ? props.cartoBasemapUrl && {...basemaps.carto, url: props.cartoBasemapUrl}
      : basemaps[choice];
    if (!base) return;
    const tile = L.tileLayer(base.url, {attribution: base.credit, maxZoom: 18, maxNativeZoom: 18});
    const fallbackOnFailure = choice === 'light';
    let loaded = 0;
    let failed = 0;
    const deadline = fallbackOnFailure ? window.setTimeout(() => {
      if (!loaded) events.current.onBasemapFallback();
    }, 7500) : undefined;
    remove = () => {window.clearTimeout(deadline); tile.remove();};
    tile.on('loading', () => { loaded = 0; failed = 0; });
    tile.on('tileload', () => { loaded++; window.clearTimeout(deadline); });
    tile.once('tileload', ready);
    tile.on('tileerror', () => { failed++; });
    tile.on('load', () => {
      if (fallbackOnFailure && !loaded && failed) events.current.onBasemapFallback();
      else if (!loaded && failed) events.current.onTileError('底图瓦片未加载，请检查网络或切换底图。');
    });
    tile.addTo(view);
    return cleanup;
  }, [props.base, props.cartoBasemapUrl]);

  useEffect(() => {
    const view = map.current;
    if (!view || !props.focus) return;
    view.invalidateSize({pan: false});
    const wide = view.getSize().x > 820;
    const layout = host.current?.parentElement;
    const width = (selector: string) => wide ? layout?.querySelector(selector)?.getBoundingClientRect().width ?? 0 : 0;
    view.fitBounds(boundsOf(props.focus.bounds), {maxZoom: 15, animate: false,
      paddingTopLeft: [width('.asset-pane') + 30, 80],
      paddingBottomRight: [width('.agent-pane') + 35, 55],
    });
  }, [props.focus, props.layoutRevision]);

  useEffect(() => {
    const view = map.current;
    if (!view) return;
    const report = () => events.current.onAnalysisNotice([...overlays.current.values()]
      .reverse().find(entry => entry.notice)?.notice ?? '');
    const active = props.layers.filter(item => item.visible);
    for (const [id, old] of overlays.current) {
      const current = active.find(item => item.id === id);
      if (!current || current.geojson !== old.data.geojson || current.geometry !== old.data.geometry ||
          Boolean(current.tile) !== Boolean(old.data.tile)) {
        old.previous?.remove();
        old.layer.remove();
        overlays.current.delete(id);
        if (!current) events.current.onLayerProgress(id, null);
      }
    }
    active.forEach((item, index) => {
      const targetOpacity = item.opacity ?? 0.85;
      const old = overlays.current.get(item.id);
      if (old?.data.tile === item.tile && old) {
        if (old.layer instanceof L.GridLayer) {
          old.layer.setZIndex((index + 1) * 2);
          if ((old.data.opacity ?? 0.85) !== targetOpacity) {
            old.layer.setOpacity(targetOpacity);
          }
        } else if (old.layer instanceof L.Path || old.layer instanceof L.GeoJSON) {
          if ((old.data.opacity ?? 0.85) !== targetOpacity) {
            old.layer.setStyle({opacity: targetOpacity, fillOpacity: Math.min(0.8, targetOpacity * 0.25)});
          }
        }
        old.previous?.setZIndex((index + 1) * 2 - 1);
        old.data = item;
        return;
      }
      let layer: L.Layer | undefined;
      if (item.tile) {
        const bounds = item.bounds && item.bounds.every(Number.isFinite) &&
          item.bounds[2] > item.bounds[0] && item.bounds[2] - item.bounds[0] < 180 && item.bounds[3] > item.bounds[1]
          ? boundsOf(item.bounds) : undefined;
        const tile = new AnalysisTiles(item.tile, {pane: 'analysis', maxZoom: 18, opacity: targetOpacity, bounds,
          keepBuffer: 0, updateWhenIdle: true, zIndex: (index + 1) * 2, attribution: 'Google Earth Engine'}, failures => {
          if (overlays.current.get(item.id) !== entry) return;
          const auth = failures.find(error => error instanceof ApiError && (error.status === 401 || error.status === 403));
          const firstAuthFailure = auth instanceof ApiError && !entry.notice?.includes('权限');
          entry.notice = auth ? `${item.title} 的访问权限需要核对。请检查 Earth Engine 连接或资产权限。`
            : failures.length ? `${item.title} 有 ${failures.length} 张瓦片暂未加载。移动或缩放地图后可重新加载。` : '';
          if (firstAuthFailure) events.current.onTileAuthError?.(auth);
          report();
        });
        const previous = old?.ready && old.layer instanceof L.GridLayer ? old.layer : old?.previous;
        if (old && old.layer !== previous) old.layer.remove();
        previous?.setZIndex((index + 1) * 2 - 1);
        const entry: Overlay = {data: item, layer: tile, previous};
        const finishEmptyView = trackTiles(tile, item.title, progress => {
          if (overlays.current.get(item.id) === entry) events.current.onLayerProgress(item.id, progress);
        });
        tile.once('tileload', () => {
          entry.ready = true;
          entry.previous?.remove();
          entry.previous = undefined;
        });
        overlays.current.set(item.id, entry);
        tile.addTo(view);
        finishEmptyView();
        return;
      } else if (item.geojson) {
        layer = L.geoJSON(item.geojson, {
          interactive: Boolean(item.choices), pmIgnore: true,
          style: {color: item.id.startsWith('evidence:') ? 'var(--warning)' : '#148996', weight: item.choices ? 4 : 2, fillOpacity: .12},
          onEachFeature: (feature, shape) => {
            const choice = feature.id !== undefined && item.choices?.[String(feature.id)];
            if (!choice) return;
            shape.on('click', (event: L.LeafletMouseEvent) => {
              if (isDrawMode(events.current.mode) || events.current.mode === 'inspect') return;
              L.DomEvent.stopPropagation(event.originalEvent);
              events.current.onPick(choice);
            });
          },
          pointToLayer: (feature, position) => {
            const color = item.id.startsWith('evidence:') ? 'var(--warning)' : feature.properties.split === 'validation' ? '#d87a31' : '#148996';
            const marker = L.circleMarker(position, {interactive: true, bubblingMouseEvents: false,
                                                      radius: 3.5, weight: 1, color, fillOpacity: .8});
            marker.on('click', () => {
              if (events.current.mode === 'inspect' && events.current.activeLayer === item.id) {
                events.current.onClick(position.lng, position.lat);
              }
            });
            return marker;
          },
        });
      } else if (item.geometry) layer = shapeLayer(item.geometry);
      if (layer) {
        layer.addTo(view);
        overlays.current.set(item.id, {data: item, layer});
      }
    });
    report();
  }, [props.layers]);

  useEffect(() => {
    if (!props.draft || !map.current) return;
    const layer = shapeLayer(props.draft).addTo(map.current);
    return () => { layer.remove(); };
  }, [props.draft]);

  return <div ref={host} className={`map map-${props.mode}${props.base === 'dark' ? ' map-dark-basemap' : ''}`} aria-label="交互地图" tabIndex={0} />;
}
