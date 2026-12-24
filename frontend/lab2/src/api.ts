export const runsUrl = '/api/workbench/runs';

export type Snapshot<T> = {value: T; until: number};

export type RunStatus = 'queued' | 'running' | 'complete' | 'needs_input' | 'failed';
export type Cell = string | number | null;
export type Bbox = [number, number, number, number];

export interface ClassificationQuality {
  status: 'unassessed' | 'measured' | 'pass' | 'below_threshold' | 'insufficient_evidence';
  label_source: string | null;
  label_year: number | null;
  image_period: string;
  overall_accuracy: number | null;
  kappa: number | null;
  thresholds: Record<string, number>;
  class_support: {code: number; training: number; held_out: number}[];
  findings: string[];
}

export interface RunOutput {
  ref: 'run_table' | 'run_raster' | 'run_points' | 'legacy_evi';
  title: string;
  output_id?: string | null;
  source_run_id?: string | null;
}

export interface RunSummary {
  id: string;
  message: string;
  conversation_title?: string | null;
  status: RunStatus;
  created_at: string;
  outputs?: RunOutput[];
}

export interface ConversationSummary {
  id: string;
  latest: RunSummary;
  first_message: string;
}

export interface ConversationPage {
  items: ConversationSummary[];
  before: string | null;
}

export interface Table {
  id: string;
  title: string;
  headers: string[];
  rows: Cell[][];
  sources: string[];
}

export interface TaskRun extends RunSummary {
  parent_run_id: string | null;
  sample_run_id: string | null;
  asset_ids: string[];
  references?: AnalysisSource[];
  intent?: 'answer' | 'knowledge' | 'inspect_workspace' | 'map' | 'analysis' | 'clarify' | null;
  sources?: {title: string; url: string; index?: number | null}[];
  geometry_choices?: AnalysisSource[];
  place_choices?: PlaceChoice[];
  rasters: {id: string; title: string; bands: string[]; regions: string[]}[];
  analysis_plan: {chart: 'line' | 'bar' | null} | null;
  selected_district: string | null;
  product_id: string | null;
  steps: {id: string; title: string; status: 'running' | 'complete' | 'failed'; seconds: number | null; error: string | null; inputs?: AnalysisSource[]; parameters?: Record<string, unknown>}[];
  tables: Table[];
  layers: {kind: 'raster' | 'points'; layer_kind?: LayerKind | null; source_asset_id?: string | null; asset_type?: AssetType | null; title: string; url: string; legend: Record<string, string>; bounds: Bbox | null; focus?: boolean; visible?: boolean; metadata?: LayerInfo; replaces?: string | null}[];
  reply: string;
  suggested_next_steps?: string[];
  error_code?: string | null;
  model_calls: number;
  total_tokens: number | null;
  model_seconds: number | null;
  execution_seconds: number | null;
  quality: ClassificationQuality | null;
}

export interface PlaceChoice {
  label: string;
  bounds: Bbox;
  source: string;
}

export class ApiError extends Error {
  constructor(message: string, public status: number, public code?: string) {super(message);}
}

export function scopedUrl(id: string | undefined, path: string): string {
  return id && path.startsWith('/api/workbench/')
    ? path.replace('/api/workbench/', `/api/workbench/w/${id}/`) : path;
}

export async function api<T>(path: string, body?: unknown, signal?: AbortSignal, method = body === undefined ? 'GET' : 'POST'): Promise<T> {
  const response = await fetch(path, {
    method, signal,
    ...(body === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}),
  });
  if (!response.ok) {
    const {detail} = await response.json().catch(() => ({}));
    throw new ApiError((typeof detail === 'string' ? detail : detail?.message) ?? `请求失败（HTTP ${response.status}）`,
                       response.status, detail?.code);
  }
  return response.json();
}

export type Position = [number, number];
export type GeometryInput =
  | {type: 'point'; coordinates: Position}
  | {type: 'rectangle'; bounds: Bbox}
  | {type: 'line' | 'polygon'; vertices: Position[]; geodesic: boolean};

export interface DrawingFeature {
  id: string;
  name: string;
  geometry: GeometryInput;
}

export interface DrawingSnapshot {
  layer_id: string;
  revision: string;
  scope: 'layer' | 'feature';
  features: DrawingFeature[];
}

export interface DrawingLayer {
  id: string;
  revision: string;
  title: string;
  colorIndex: number;
  visible: boolean;
  locked: boolean;
  features: DrawingFeature[];
}

export interface AnalysisSource {
  asset_id: string;
  title: string;
  feature_id?: string | null;
  revision?: string | null;
  dataset?: string | null;
}

export interface ComposerReference {
  id: string;
  title: string;
  detail: string;
  asset?: Asset;
  request?: NewAsset;
  drawing?: {layerId: string; featureId?: string};
}

export interface ChartSpec {
  kind: 'line' | 'bar';
  x: string;
  y: string;
  group?: string | null;
}

export type AssetKind = 'raster' | 'collection' | 'vector' | 'points' | 'region' | 'table' | 'chart';
export type AssetOrigin = 'project' | 'shared' | 'catalog' | 'agent' | 'drawn';

export interface Asset {
  id: string;
  title: string;
  kind: AssetKind;
  origin: AssetOrigin;
  saved: boolean;
  created_at: string;
  ref: string;
  gee_id?: string | null;
  run_id?: string | null;
  output_id?: string | null;
  geometry?: GeometryInput | null;
  drawing?: DrawingSnapshot | null;
  chart?: ChartSpec | null;
  metadata: {catalog_url?: string; sources?: string[]; bands?: string[]; periods?: string[]; row_count?: number};
}

export interface AssetDetail extends Asset {
  bounds?: Bbox | null;
  bands?: string[];
  fields?: string[];
  scale?: number;
  crs?: string;
  time?: number;
  preview_period?: string;
  periods?: string[];
  feature_count?: number;
  vector_geom_type?: VectorGeomType;
  layer_url?: string;
  geojson?: GeoJSON.FeatureCollection;
  table?: Table;
}

export interface NewAsset {
  ref: 'gee' | 'geometry' | 'drawing' | 'run_raster' | 'run_table' | 'run_points' | 'legacy_evi' | 'chart';
  title?: string;
  save?: boolean;
  gee_id?: string;
  run_id?: string;
  output_id?: string;
  geometry?: GeometryInput;
  drawing?: DrawingSnapshot;
  chart?: ChartSpec;
}

export interface CatalogItem {
  gee_id: string;
  title: string;
  kind: AssetKind | 'folder';
  url?: string;
  description?: string;
}

export interface ProjectPage {
  root: string;
  parent: string;
  next: string | null;
  items: CatalogItem[];
}

export interface Inspection {
  lon: number;
  lat: number;
  asset_id: string;
  title: string;
  scale: number | null;
  values: Record<string, unknown>;
}

export type LayerKind = 'raster_singleband' | 'raster_multiband' | 'vector';
export type AssetType = 'FeatureCollection' | 'Image' | 'ImageCollection';
export type VectorGeomType = 'point' | 'line' | 'polygon' | 'mixed';

export interface VectorStyle {
  color: string;
  width: number;
  strokeOpacity?: number;
  lineType?: 'solid' | 'dashed';
  fillColor: string;
  fillOpacity: number;
  pointSize: number;
}

export interface LayerInfo {
  dataset?: string;
  categorical?: boolean;
  layer_kind?: LayerKind;
  asset_type?: AssetType;
  vector_geom_type?: VectorGeomType;
  vector_style?: VectorStyle;
  bands?: string[];
  periods?: string[];
  processing?: string[];
  visualization?: {bands?: string[]; min?: number | number[]; max?: number | number[]; palette?: string[]};
  event_match?: {
    coordinates: [number, number];
    source: string;
    metric: string;
    unit: string;
    observed: string[];
    values: number[];
    scene: string;
    acquired: string;
    days_from_event_start: number;
    valid_fraction: number;
    scope: {name: string; from: string; until_exclusive: string; cadence_days: number};
  };
}

export type StyleMode =
  | 'original' | 'ocean' | 'vegetation' | 'desert' | 'urban' | 'glacier'
  | 'gray' | 'terrain' | 'sequential' | 'diverging' | 'heat'
  | 'classes' | 'contrast' | 'brand' | 'true_color' | 'false_color' | 'rgb' | 'vector';

export interface LayerTile {
  tile_url: string;
  style_url?: string;
  layer_kind?: LayerKind;
  asset_type?: AssetType;
  vector_geom_type?: VectorGeomType;
  display?: {
    mode: StyleMode;
    legend_type?: 'gradient' | 'categorical' | 'rgb' | 'vector';
    visualization: NonNullable<LayerInfo['visualization']>;
    legend: Record<string, string>;
    unit?: string;
    range?: [number, number];
    reverse?: boolean;
    stretch?: 'auto' | 'p2_98' | 'original' | 'custom';
    vector_style?: VectorStyle;
    hidden_values?: number[];
    custom_colors?: Record<string, string>;
  };
}

export interface RasterStyleProfile {
  kind: 'imagery' | 'continuous' | 'categorical' | 'vector';
  layerKind?: LayerKind;
  vectorGeomType?: VectorGeomType;
  bands: string[];
  presets: Partial<Record<'true_color' | 'false_color', string[]>>;
  classBand?: string;
  classes: {value: number; label: string; color: string}[];
  discoverClasses?: boolean;
  terrain: string[];
  vectorStyle?: VectorStyle;
}

export interface MapLayer {
  id: string;
  title: string;
  visible: boolean;
  layerKind?: LayerKind;
  sourceAssetId?: string | null;
  assetType?: AssetType | null;
  opacity?: number;
  asset?: Asset;
  tile?: string;
  styleUrl?: string;
  display?: LayerTile['display'];
  geojson?: GeoJSON.FeatureCollection;
  geometry?: GeometryInput;
  bounds?: Bbox | null;
  legend?: Record<string, string>;
  metadata?: LayerInfo;
  choices?: Record<string, AnalysisSource>;
}

export const workspace = '/api/workbench';
export const assetUrl = (id: string) => `${workspace}/assets/${id}`;
