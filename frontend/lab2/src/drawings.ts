import type {Bbox, DrawingLayer, GeometryInput, Position} from './api';

export const shapeNames = {point: '点', line: '多段线', polygon: '多边形', rectangle: '矩形'};
export const drawingId = () => crypto.randomUUID().replaceAll('-', '');
export const drawingKey = 'gee-workbench-drawings';
const drawColors = ['#d63000', '#98ff00', '#0b4a8b', '#ffc82d', '#00ffff', '#bf04c2'];

export function drawingColor(colorIndex = 0) {
  return drawColors[colorIndex % drawColors.length];
}

export function readDrawings(key = drawingKey): DrawingLayer[] {
  try {
    const layers: DrawingLayer[] = JSON.parse(localStorage.getItem(key) ?? '[]');
    return layers.map((layer, index) => ({...layer,
      colorIndex: Number.isSafeInteger(layer.colorIndex) && layer.colorIndex >= 0 ? layer.colorIndex : index}));
  } catch {
    return [];
  }
}

export function geometryBounds(shapes: GeometryInput[]): Bbox | undefined {
  const positions: Position[] = [];
  for (const shape of shapes) {
    if (shape.type === 'point') positions.push(shape.coordinates);
    else if (shape.type === 'rectangle') {
      const [w, s, e, n] = shape.bounds;
      positions.push([w, s], [e, n]);
    } else positions.push(...shape.vertices);
  }
  if (!positions.length) return;
  const xs = positions.map(item => item[0]);
  const ys = positions.map(item => item[1]);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

export function geoJsonBounds(data: GeoJSON.FeatureCollection): Bbox | undefined {
  const bounds: Bbox = [Infinity, Infinity, -Infinity, -Infinity];
  function visitCoordinates(coordinates: GeoJSON.Position | unknown[]) {
    if (typeof coordinates[0] === 'number' && typeof coordinates[1] === 'number') {
      const [lon, lat] = coordinates;
      if (!Number.isFinite(lon) || !Number.isFinite(lat)) return;
      bounds[0] = Math.min(bounds[0], lon);
      bounds[1] = Math.min(bounds[1], lat);
      bounds[2] = Math.max(bounds[2], lon);
      bounds[3] = Math.max(bounds[3], lat);
    } else for (const part of coordinates) {
      if (Array.isArray(part)) visitCoordinates(part);
    }
  }
  function visit(geometry: GeoJSON.Geometry | null) {
    if (geometry?.type === 'GeometryCollection') geometry.geometries.forEach(visit);
    else if (geometry) visitCoordinates(geometry.coordinates);
  }
  data.features.forEach(feature => visit(feature.geometry));
  return bounds.every(Number.isFinite) ? bounds : undefined;
}

export function drawingCounts(layer: DrawingLayer) {
  return Object.entries(shapeNames).flatMap(([type, label]) => {
    const count = layer.features.filter(item => item.geometry.type === type).length;
    return count ? [`${count} ${label}`] : [];
  }).join(' · ');
}
