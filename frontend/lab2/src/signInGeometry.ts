export const SECTOR_ANGLE = 72;
export const SECTOR_FEATHER = 2.5;
export const PETAL_MOTION_MS = 500;

export type Point = [number, number];
export type StageGeometry = {
  width: number; height: number; x: number; y: number; scale: number; radius: number;
};
export type OpenSector = {center: number; sweep: number};

const PETAL_WIDTH = 1.06;
const MIN_SWEEP = 120;
const EDGE_ALLOWANCE = SECTOR_FEATHER + 2.5;
const FAN_CLEARANCE = 4;
const toDegrees = (radians: number) => radians * 180 / Math.PI;

// The approved outline starts at its inner tip so it can open along the two radial edges.
const outline: Point[] = [
  [25.6, -12.2], [36.2, -24.3], [40.9, -37.6], [37.44, -53.46],
  [32.8, -74.5], [18.1, -90.9], [0, -91],
  [-20, -90.9], [-33, -69], [-39.28, -52.13],
  [-24.6, -53.5], [-10, -48.9], [.5, -39.9],
  [12.4, -29.7], [15.4, -18], [25.6, -12.2],
];

export function cubicPath([start, ...points]: Point[]) {
  const coordinates = ([x, y]: Point) => `${x.toFixed(3)} ${y.toFixed(3)}`;
  return `M ${coordinates(start)}${points.map((point, index) =>
    `${index % 3 === 0 ? ' C ' : ' '}${coordinates(point)}`).join('')} Z`;
}

export const petalHitPath = cubicPath(outline);

// All cubic control points lie within these rays, so the entire outline fits inside them.
const directions = outline.map(([x, y]) => toDegrees(Math.atan2(x * PETAL_WIDTH, -y)));
const petalLeadingEdge = Math.min(...directions);
const petalTrailingEdge = Math.max(...directions);

export function openSector(geometry: StageGeometry, index: number): OpenSector {
  if (index !== 0) return {center: index * SECTOR_ANGLE, sweep: MIN_SWEEP};
  const left = toDegrees(Math.atan2(-geometry.x, geometry.y));
  const right = toDegrees(Math.atan2(geometry.width - geometry.x, geometry.y));
  return {center: (left + right) / 2, sweep: Math.max(MIN_SWEEP, right - left + 2 * EDGE_ALLOWANCE)};
}

export function compactPetal(geometry: StageGeometry, angle: number) {
  const radians = angle * Math.PI / 180;
  const cos = Math.cos(radians);
  const sin = Math.sin(radians);
  return outline.map(([x, y]): Point => {
    // A slight widening lets the neighboring shoulders actually overlap.
    const wide = x * PETAL_WIDTH;
    return [
      geometry.x + geometry.scale * (wide * cos - y * sin),
      geometry.y + geometry.scale * (wide * sin + y * cos),
    ];
  });
}

export function expandedPetal({x, y, radius}: StageGeometry, {center, sweep}: OpenSector) {
  const from = (center + sweep / 2) * Math.PI / 180;
  const step = -sweep * Math.PI / 180 / 3;
  const arcControl = (4 / 3) * Math.tan(step / 4) * radius;
  const at = (radians: number, distance = radius): Point =>
    [x + Math.sin(radians) * distance, y - Math.cos(radians) * distance];

  const points: Point[] = [[x, y], at(from, radius / 3), at(from, radius * 2 / 3), at(from)];
  for (let arc = 0; arc < 3; arc++) {
    const a = from + arc * step;
    const b = a + step;
    const [ax, ay] = at(a);
    const [bx, by] = at(b);
    points.push([ax + Math.cos(a) * arcControl, ay + Math.sin(a) * arcControl],
      [bx - Math.cos(b) * arcControl, by - Math.sin(b) * arcControl], [bx, by]);
  }
  const last = from + 3 * step;
  points.push(at(last, radius * 2 / 3), at(last, radius / 3), [x, y]);
  return points;
}

export function petalEase(time: number) {
  // Solve the time axis of cubic-bezier(.22, 1, .36, 1) for the SVG-attribute fallback.
  let low = 0;
  let high = 1;
  for (let sample = 0; sample < 10; sample++) {
    const t = (low + high) / 2;
    const u = 1 - t;
    const x = 3 * u * u * t * .22 + 3 * u * t * t * .36 + t ** 3;
    if (x < time) low = t; else high = t;
  }
  return 1 - (1 - (low + high) / 2) ** 3;
}

export function petalFold(index: number, active: number | null, sector: OpenSector | null) {
  if (active === null || index === active || !sector) return 'rotate(0deg) scale(1)';
  const relative = (index - active + 5) % 5;
  // Fit four equally spaced centers into the opposite arc, with room for both silhouettes.
  const first = sector.center + sector.sweep / 2 + FAN_CLEARANCE - petalLeadingEdge;
  const last = sector.center + 360 - sector.sweep / 2 - FAN_CLEARANCE - petalTrailingEdge;
  const target = first + (last - first) * (relative - 1) / 3;
  const offset = target - (active + relative) * SECTOR_ANGLE;
  return `rotate(${offset}deg) scale(.92)`;
}
