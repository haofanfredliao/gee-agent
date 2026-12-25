import {useEffect, useRef, useState, type MouseEvent} from 'react';
import {IconButton} from './Icon';
import {copy} from './copy';
import {PanelResize} from './PanelResize';
import {RasterStyleEditor, resolveLayerKind} from './RasterStyleEditor';
import {CenteredModal, CustomSelect, FloatingPopover, type CustomSelectOption, type FloatingMenuGroup} from './ui';
import {api, ApiError, workspace, type Asset, type Bbox, type AssetDetail, type CatalogItem, type DrawingFeature, type DrawingLayer,
  type LayerTile, type MapLayer, type ProjectPage, type RasterStyleProfile, type Snapshot} from './api';
import {drawingColor, drawingCounts, shapeNames} from './drawings';

export const kindLabels = {raster: '影像', collection: '影像集', vector: '矢量', points: '点集', region: '研究区', table: '统计表', chart: '图表', folder: '目录'};
const originLabels = {project: '我的 GEE', shared: '共享来源', catalog: '公开数据', agent: copy.run.artifact, drawn: '地图绘制'};
const assetKind = (asset: Asset) => asset.geometry?.type === 'point' ? '点' : kindLabels[asset.kind];
const sourceLabel = (asset: Asset) => `${assetKind(asset)} · ${originLabels[asset.origin]}`;
const symbols = {raster: '▧', collection: '▤', vector: '◇', points: '⠿', region: '▱', table: '▦', chart: '▥', folder: '▸'};

const originFilterOptions: CustomSelectOption[] = [
  {value: '', label: '所有来源'},
  ...Object.entries(originLabels).map(([value, label]) => ({value, label})),
];

const kindFilterOptions: CustomSelectOption[] = [
  {value: '', label: '所有类型'},
  ...Object.entries(kindLabels).filter(([key]) => key !== 'folder').map(([value, label]) => ({value, label})),
];

const MENU_ICONS = {
  fit: <svg viewBox="0 0 16 16" width="14" height="14"><path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>,
  style: <svg viewBox="0 0 16 16" width="14" height="14"><circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.35" /><path d="M5.5 6.5h.01M8 5.2h.01M10.5 6.5h.01M6.2 9.8h.01" stroke="currentColor" strokeWidth="2" strokeLinecap="round" /></svg>,
  info: <svg viewBox="0 0 16 16" width="14" height="14"><circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.35" /><path d="M8 7.2v3.6M8 5.1h.01" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
  attach: <svg viewBox="0 0 16 16" width="14" height="14"><path d="M4.5 11.5 11.5 4.5M6 4.5h5.5V10" fill="none" stroke="currentColor" strokeWidth="1.45" strokeLinecap="round" strokeLinejoin="round" /></svg>,
  map: <svg viewBox="0 0 16 16" width="14" height="14"><path d="M2.5 4.2 6 2.8l4 1.4 3.5-1.4v9l-3.5 1.4-4-1.4-3.5 1.4v-9Z" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" /></svg>,
  rename: <svg viewBox="0 0 16 16" width="14" height="14"><path d="M3 13h2.4l7-7-2.4-2.4-7 7V13Z" fill="none" stroke="currentColor" strokeWidth="1.35" strokeLinejoin="round" /></svg>,
  copy: <svg viewBox="0 0 16 16" width="14" height="14"><rect x="5.5" y="5.5" width="7.5" height="7.5" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.3" /><path d="M10.5 5.5V4A1.5 1.5 0 0 0 9 2.5H4A1.5 1.5 0 0 0 2.5 4v5A1.5 1.5 0 0 0 4 10.5h1.5" fill="none" stroke="currentColor" strokeWidth="1.3" /></svg>,
  add: <svg viewBox="0 0 16 16" width="14" height="14"><path d="M8 3.25v9.5M3.25 8h9.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
  trash: <svg viewBox="0 0 16 16" width="14" height="14"><path d="M3.5 4.5h9M6 4.5V3h4v1.5M5 4.5l.6 8.5h4.8l.6-8.5" fill="none" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" /></svg>,
  target: <svg viewBox="0 0 16 16" width="14" height="14"><circle cx="8" cy="8" r="5" fill="none" stroke="currentColor" strokeWidth="1.35" /><circle cx="8" cy="8" r="1.6" fill="currentColor" /></svg>,
  move: <svg viewBox="0 0 16 16" width="14" height="14"><path d="M8 2.5v11M5.5 5 8 2.5 10.5 5M5.5 11 8 13.5 10.5 11" fill="none" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" /></svg>,
};

function sanitizeLegendEntries(legend?: Record<string, string>): [string, string][] {
  return Object.entries(legend ?? {}).filter(([name, color]) => {
    const key = name.trim().toLowerCase();
    const val = String(color ?? '').trim();
    if (!key || ['title', 'unit', 'label', 'name', 'type', 'items', 'entries'].includes(key)) return false;
    return /^#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(val) || /^(?:rgba?|hsla?)\(/i.test(val) || /^[a-z]+$/i.test(val);
  });
}

function formatLegendTick(val: number): string {
  if (!Number.isFinite(val)) return '—';
  if (Math.abs(val) >= 1000) return val.toFixed(0);
  if (Math.abs(val) >= 10) return Number(val.toFixed(1)).toString();
  return Number(val.toPrecision(3)).toString();
}

function LayerLegend({layer}: {layer: MapLayer}) {
  const layerKind = resolveLayerKind(layer);
  const display = layer.display;
  const visual = display?.visualization ?? layer.metadata?.visualization;
  const legendType = display?.legend_type;

  // 4. Vector miniature live SVG symbol (distinct icons for point / line / polygon / mixed)
  if (layerKind === 'vector' || legendType === 'vector') {
    const vs = display?.vector_style ?? layer.metadata?.vector_style ?? {
      color: '#0F4C81', width: 2, strokeOpacity: 1, lineType: 'solid' as const,
      fillColor: '#6AD4F5', fillOpacity: 0.25, pointSize: 5,
    };
    const geomKind: 'point' | 'line' | 'polygon' | 'mixed' = (() => {
      if (layer.metadata?.vector_geom_type) return layer.metadata.vector_geom_type;
      if (layer.asset?.kind === 'points' || layer.geometry?.type === 'point') return 'point';
      if (layer.geometry?.type === 'line') return 'line';
      if (layer.geometry?.type === 'polygon' || layer.geometry?.type === 'rectangle') return 'polygon';
      if (layer.geojson?.features?.length) {
        const set = new Set<string>();
        for (const f of layer.geojson.features.slice(0, 50)) {
          const t = f.geometry?.type ?? '';
          if (t.includes('Point')) set.add('point');
          else if (t.includes('Line')) set.add('line');
          else if (t.includes('Polygon')) set.add('polygon');
          else if (t === 'GeometryCollection') set.add('mixed');
        }
        if (set.size === 1) return [...set][0] as 'point' | 'line' | 'polygon' | 'mixed';
        if (set.size > 1) return 'mixed';
      }
      return 'polygon';
    })();
    const strokeCol = vs.width > 0 && (vs.strokeOpacity ?? 1) > 0 ? vs.color : 'none';
    const strokeOp = vs.strokeOpacity ?? 1;
    const fillCol = vs.fillOpacity > 0 ? vs.fillColor : 'none';
    const dash = vs.lineType === 'dashed' ? '3.5 2' : undefined;
    return (
      <div className="layer-legend-vertical layer-legend-vector" aria-label={`图例 · ${layer.title}`}>
        <div className="layer-legend-item">
          <svg className="legend-vector-svg" viewBox="0 0 18 14" width="18" height="14" aria-hidden="true">
            {geomKind === 'point' ? (
              <circle
                cx="9" cy="7" r={Math.min(5.2, Math.max(2.6, vs.pointSize * 0.65))}
                fill={fillCol}
                fillOpacity={vs.fillOpacity}
                stroke={strokeCol}
                strokeOpacity={strokeOp}
                strokeWidth={Math.min(2, Math.max(1, vs.width * 0.75))}
              />
            ) : geomKind === 'line' ? (
              <polyline
                points="1.5,11 6.5,4 11.5,9.5 16.5,2.5"
                fill="none"
                stroke={vs.color}
                strokeOpacity={strokeOp}
                strokeWidth={Math.min(3, Math.max(1.5, vs.width * 0.8))}
                strokeDasharray={dash}
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            ) : geomKind === 'mixed' ? (
              <>
                <polygon
                  points="1.5,5.5 7.5,2 10.5,8.5 3,10"
                  fill={fillCol}
                  fillOpacity={vs.fillOpacity}
                  stroke={strokeCol}
                  strokeOpacity={strokeOp}
                  strokeWidth={1.1}
                  strokeDasharray={dash}
                  strokeLinejoin="round"
                />
                <polyline
                  points="7,12.5 12,8.5 16.5,11"
                  fill="none"
                  stroke={vs.color}
                  strokeOpacity={strokeOp}
                  strokeWidth={1.4}
                  strokeDasharray={dash}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <circle
                  cx="14.2" cy="4" r="2.3"
                  fill={fillCol === 'none' ? vs.color : fillCol}
                  fillOpacity={fillCol === 'none' ? strokeOp : Math.max(0.6, vs.fillOpacity)}
                  stroke={strokeCol}
                  strokeOpacity={strokeOp}
                  strokeWidth={0.9}
                />
              </>
            ) : (
              <polygon
                points="2.5,3 14.5,2 16.2,10.8 6,12.2 1.8,7.8"
                fill={fillCol}
                fillOpacity={vs.fillOpacity}
                stroke={strokeCol}
                strokeOpacity={strokeOp}
                strokeWidth={Math.min(2.2, Math.max(1, vs.width * 0.75))}
                strokeDasharray={dash}
                strokeLinejoin="round"
              />
            )}
          </svg>
          <span title={layer.title}>{layer.title}</span>
        </div>
      </div>
    );
  }

  // 3. Multi-band RGB channel pills
  const bands = visual?.bands ?? layer.metadata?.bands ?? [];
  if (layerKind === 'raster_multiband' || legendType === 'rgb') {
    const rgb = bands.slice(0, 3);
    if (rgb.length < 3) return null;
    const channels = [
      {label: 'R', band: rgb[0], color: '#E64848'},
      {label: 'G', band: rgb[1], color: '#1E9E63'},
      {label: 'B', band: rgb[2], color: '#2563EB'},
    ];
    return (
      <div className="layer-legend-vertical layer-legend-rgb" aria-label={`波段通道 · ${layer.title}`}>
        <div className="legend-rgb-row">
          {channels.map(ch => (
            <span key={ch.label} className="legend-rgb-pill">
              <i style={{background: ch.color}} aria-hidden="true" />
              <span>{ch.label}: {ch.band}</span>
            </span>
          ))}
        </div>
      </div>
    );
  }

  const entries = sanitizeLegendEntries(display?.legend ?? layer.legend);
  const categorical = legendType === 'categorical' || display?.mode === 'classes' || display?.mode === 'contrast' || display?.mode === 'brand' ||
    (!display && layer.metadata?.categorical === true);

  // 2. Discrete / Unique-values single-column swatches
  if (categorical) {
    if (!entries.length) return null;
    return (
      <div className="layer-legend-vertical" aria-label={`图例 · ${layer.title}`}>
        <div className="layer-legend-list">
          {entries.map(([name, color]) => {
            const parts = name.split(/\s*·\s*/);
            const hasCode = parts.length >= 2 && /^-?\d+$/.test(parts[0].trim());
            return (
              <div className="layer-legend-item" key={name}>
                <i style={{background: color}} aria-hidden="true" />
                {hasCode ? (
                  <span className="legend-class-text" title={name}>
                    <code className="legend-class-code">{parts[0].trim()}</code>
                    <span>{parts.slice(1).join(' · ')}</span>
                  </span>
                ) : (
                  <span title={name}>{name}</span>
                )}
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  // 1. Continuous single-band raster vertical gradient bar
  const palette = visual?.palette?.length ? visual.palette.map(c => c.startsWith('#') ? c : /^[0-9a-f]{3,8}$/i.test(c) ? `#${c}` : c) :
    entries.map(([, color]) => color);
  if (palette.length < 2) return null;

  const rawMin = Array.isArray(visual?.min) ? visual?.min[0] : visual?.min;
  const rawMax = Array.isArray(visual?.max) ? visual?.max[0] : visual?.max;
  const numericKeys = entries.map(([k]) => Number(k)).filter(Number.isFinite).sort((a, b) => a - b);
  const minVal = typeof rawMin === 'number' && Number.isFinite(rawMin) ? rawMin : numericKeys[0];
  const maxVal = typeof rawMax === 'number' && Number.isFinite(rawMax) ? rawMax : numericKeys.at(-1);
  const midVal = minVal != null && maxVal != null
    ? (display?.mode === 'diverging' && minVal < 0 && maxVal > 0 ? 0 : (minVal + maxVal) / 2)
    : undefined;
  const bandLabel = [bands[0], display?.unit].filter(Boolean).join(' · ');

  return (
    <div className="layer-legend-vertical layer-legend-gradient" aria-label={`图例 · ${layer.title}`}>
      {bandLabel && <div className="layer-legend-unit">{bandLabel}</div>}
      <div className="legend-gradient-body">
        <div
          className="legend-gradient-bar"
          style={{background: `linear-gradient(to top, ${palette.join(', ')})`}}
          aria-hidden="true"
        />
        <div className="legend-gradient-ticks">
          <span>{maxVal != null ? formatLegendTick(maxVal) : '高'}</span>
          <span>{midVal != null ? formatLegendTick(midVal) : ''}</span>
          <span>{minVal != null ? formatLegendTick(minVal) : '低'}</span>
        </div>
      </div>
    </div>
  );
}

function layerHasLegend(layer: MapLayer): boolean {
  const lk = resolveLayerKind(layer);
  if (lk === 'vector') return true;
  const visual = layer.display?.visualization ?? layer.metadata?.visualization;
  if (lk === 'raster_multiband') return (visual?.bands ?? layer.metadata?.bands ?? []).length >= 3;
  if ((visual?.palette?.length ?? 0) >= 2) return true;
  return sanitizeLegendEntries(layer.display?.legend ?? layer.legend).length > 0;
}

interface Props {
  getViewport: () => Bbox | null;
  request: typeof api;
  projectPages: Map<string, Snapshot<ProjectPage>>;
  styleProfiles: Map<string, Snapshot<RasterStyleProfile>>;
  assets: Asset[];
  layers: MapLayer[];
  section: 'assets' | 'layers';
  drawings: DrawingLayer[];
  target: string;
  selectedFeature: string;
  onSection: (section: 'assets' | 'layers') => void;
  onNewDrawing: () => void;
  onSelectDrawing: (layer: DrawingLayer, feature: DrawingFeature) => void;
  onDrawingTarget: (layer: DrawingLayer) => void;
  onDrawingChange: (id: string, change: Partial<Pick<DrawingLayer, 'title' | 'visible' | 'locked'>>) => void;
  onRenameFeature: (layerId: string, featureId: string, name: string) => boolean;
  onDrawingMove: (id: string, from: string, to: string) => void;
  onRemoveDrawing: (layer: DrawingLayer, feature?: DrawingFeature) => void;
  onDrawingUse: (layer: DrawingLayer, feature?: DrawingFeature, save?: boolean) => void;
  selectedLayer: string;
  selected: AssetDetail | null;
  loading: boolean;
  onSelect: (asset: Asset) => void;
  onRemote: (id: string) => void;
  onRemoteAttach: (id: string) => void;
  onRemoteSave: (id: string) => void;
  onRemoteAddLayer: (id: string) => void;
  onClosePreview: () => void;
  onAddLayer: (asset: AssetDetail) => void;
  onFocus: (asset: AssetDetail) => void;
  onTable: (asset: AssetDetail) => void;
  onAttach: (asset: Asset) => void;
  onEdit: (asset: Asset, patch: {title?: string; saved?: boolean}) => Promise<void>;
  onLayer: (id: string) => void;
  onLocateLayer: (layer: MapLayer) => void;
  onLocateDrawing: (layer: DrawingLayer) => void;
  onLayerStyle: (id: string, response: LayerTile) => void;
  onLayerOpacity: (id: string, opacity: number) => void;
  onMoveLayer?: (id: string, action: 'up' | 'down' | 'top' | 'bottom') => void;
  onReorderLayer?: (draggedId: string, targetId: string, position: 'before' | 'after') => void;
  onDropAssetToMap?: (payload: {kind: 'workspace-asset' | 'remote-asset'; assetId?: string; geeId?: string}) => void;
  onLayerPreparation: (layer: MapLayer, failed?: boolean) => void;
  onToggleLayer: (id: string) => void;
  onRemoveLayer: (id: string) => void;
  onWidth: (width: number) => void;
  onResize: () => void;
  close: () => void;
}

type PopoverState = {
  id: string;
  anchorEl?: HTMLElement | null;
  point?: {x: number; y: number} | null;
  groups: FloatingMenuGroup[];
  ariaLabel: string;
};

export function AssetPanel(props: Props) {
  const {section, onSection: setSection, request} = props;
  const [renameDrawing, setRenameDrawing] = useState('');
  const [styleLayerId, setStyleLayerId] = useState('');
  const [detailLayerId, setDetailLayerId] = useState('');
  const [expandedLayers, setExpandedLayers] = useState<Record<string, boolean>>({});
  const [drawingName, setDrawingName] = useState('');
  const [source, setSource] = useState<'library' | 'project' | 'catalog'>('library');
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState('');
  const [origin, setOrigin] = useState('');
  const [id, setId] = useState('');
  const [importing, setImporting] = useState(false);
  const [project, setProject] = useState<ProjectPage | null>(null);
  const [catalog, setCatalog] = useState<CatalogItem[] | null>(null);
  const [catalogRetry, setCatalogRetry] = useState(0);
  const [catalogError, setCatalogError] = useState('');
  const [remoteLoading, setRemoteLoading] = useState(false);
  const [remoteError, setRemoteError] = useState('');
  const folderRequest = useRef<AbortController | null>(null);
  const folder = useRef('');
  const [renaming, setRenaming] = useState('');
  const [rename, setRename] = useState('');
  const renameInputRef = useRef<HTMLInputElement>(null);
  const [popover, setPopover] = useState<PopoverState | null>(null);
  const [notice, setNotice] = useState('');
  const [dragLayerId, setDragLayerId] = useState('');
  const [dropIndicator, setDropIndicator] = useState<{id: string; pos: 'before' | 'after'} | null>(null);
  const selected = props.selected;

  useEffect(() => {
    if (renaming && renameInputRef.current) {
      renameInputRef.current.focus();
      renameInputRef.current.select();
    }
  }, [renaming]);

  function toggleLayerExpand(layerId: string) {
    props.onLayer(layerId);
    setExpandedLayers(prev => ({...prev, [layerId]: !prev[layerId]}));
  }

  function openFolder(parent = '', next?: string, refresh = false) {
    folderRequest.current?.abort();
    const key = props.projectPages.get('')?.value.root === parent ? '' : parent;
    folder.current = key;
    const cached = props.projectPages.get(key);
    setRemoteError('');
    setProject(cached?.value ?? null);
    if (!next && !refresh && cached && cached.until > Date.now()) {setRemoteLoading(false); return;}
    const controller = new AbortController();
    folderRequest.current = controller;
    setRemoteLoading(true);
    const params = new URLSearchParams();
    if (key) params.set('parent', key);
    if (next) params.set('page', next);
    if (refresh) params.set('refresh', 'true');
    request<ProjectPage>(`${workspace}/gee-assets?${params}`, undefined, controller.signal).then(response => {
      if (controller.signal.aborted) return;
      const value = next && cached ? {...response, items: [...cached.value.items, ...response.items]} : response;
      props.projectPages.set(key, {value, until: Date.now() + 60_000});
      if (props.projectPages.size > 32) props.projectPages.delete(props.projectPages.keys().next().value!);
      setProject(value);
    }).catch(e => {
      if (controller.signal.aborted) return;
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
        props.projectPages.clear();
        setProject(null);
      }
      setRemoteError(e.message);
    }).finally(() => {if (!controller.signal.aborted) setRemoteLoading(false);});
  }

  useEffect(() => {
    if (section === 'assets' && source === 'project') openFolder(folder.current);
    return () => folderRequest.current?.abort();
  }, [section, source]);

  useEffect(() => {
    if (source !== 'catalog') return;
    const controller = new AbortController();
    const search = query.trim().slice(0, 200);
    setCatalog(null);
    setCatalogError('');
    const timer = window.setTimeout(() => {
      request<CatalogItem[]>(`${workspace}/catalog${search ? `?${new URLSearchParams({q: search})}` : ''}`, undefined, controller.signal)
        .then(items => {if (!controller.signal.aborted) setCatalog(items);})
        .catch(error => {if (!controller.signal.aborted) setCatalogError(error.message);});
    }, search ? 220 : 0);
    return () => {window.clearTimeout(timer); controller.abort();};
  }, [source, query, catalogRetry]);

  useEffect(() => {setPopover(null); setRenaming(''); setNotice('');}, [section, source]);

  function edit(asset: Asset, patch: {title?: string; saved?: boolean}, message: string) {
    void props.onEdit(asset, patch).then(() => {setNotice(message); setRenaming('');}).catch(e => setNotice(e.message));
  }

  function copyText(value: string, label = '已复制') {
    void navigator.clipboard?.writeText(value).then(() => setNotice(label)).catch(() => setNotice(value));
  }

  function commitInlineRename(asset: Asset) {
    const trimmed = rename.trim();
    if (!trimmed || trimmed === asset.title) {
      setRenaming('');
      return;
    }
    edit(asset, {title: trimmed}, '名称已更新');
  }

  function findLayerForAsset(assetId?: string, geeId?: string | null): MapLayer | undefined {
    return props.layers.find(l => (assetId && (l.id === assetId || l.asset?.id === assetId)) || (geeId && l.asset?.gee_id === geeId));
  }

  function openMenu(state: PopoverState) {
    setPopover(prev => (prev?.id === state.id && !state.point && prev.anchorEl === state.anchorEl ? null : state));
  }

  function buildLayerMenuGroups(layer: MapLayer): FloatingMenuGroup[] {
    const idx = props.layers.findIndex(item => item.id === layer.id);
    const isTop = idx === props.layers.length - 1;
    const isBottom = idx <= 0;
    return [
      {
        id: 'primary',
        items: [
          {
            id: 'locate',
            label: '缩放到图层',
            icon: MENU_ICONS.fit,
            disabled: !layer.bounds && !layer.asset,
            onSelect: () => props.onLocateLayer(layer),
          },
          ...(layer.styleUrl ? [{
            id: 'style',
            label: '样式设置',
            icon: MENU_ICONS.style,
            onSelect: () => {props.onLayer(layer.id); setStyleLayerId(layer.id);},
          }] : []),
          {
            id: 'detail',
            label: '图层详情',
            icon: MENU_ICONS.info,
            onSelect: () => {props.onLayer(layer.id); setDetailLayerId(layer.id);},
          },
        ],
      },
      ...(props.onMoveLayer && props.layers.length > 1 ? [{
        id: 'order',
        items: [{
          id: 'move',
          label: '移动',
          icon: MENU_ICONS.move,
          children: [
            {id: 'move-up', label: '上移一层', disabled: isTop, onSelect: () => props.onMoveLayer!(layer.id, 'up')},
            {id: 'move-down', label: '下移一层', disabled: isBottom, onSelect: () => props.onMoveLayer!(layer.id, 'down')},
            {id: 'move-top', label: '置顶', disabled: isTop, onSelect: () => props.onMoveLayer!(layer.id, 'top')},
            {id: 'move-bottom', label: '置底', disabled: isBottom, onSelect: () => props.onMoveLayer!(layer.id, 'bottom')},
          ],
        }],
      }] : []),
      ...(layer.asset ? [{
        id: 'reuse',
        items: [{
          id: 'attach',
          label: '引用到对话',
          icon: MENU_ICONS.attach,
          onSelect: () => props.onAttach(layer.asset!),
        }],
      }] : []),
      {
        id: 'danger',
        items: [{
          id: 'remove',
          label: '删除图层',
          icon: MENU_ICONS.trash,
          danger: true,
          onSelect: () => props.onRemoveLayer(layer.id),
        }],
      },
    ];
  }

  function buildDrawingMenuGroups(layer: DrawingLayer): FloatingMenuGroup[] {
    return [
      {
        id: 'primary',
        items: [
          {
            id: 'target',
            label: '绘制到此层',
            icon: MENU_ICONS.target,
            disabled: layer.locked || layer.id === props.target,
            onSelect: () => props.onDrawingTarget(layer),
          },
          {
            id: 'locate',
            label: '缩放到图层',
            icon: MENU_ICONS.fit,
            disabled: !layer.features.length,
            onSelect: () => props.onLocateDrawing(layer),
          },
        ],
      },
      {
        id: 'manage',
        items: [
          {
            id: 'attach',
            label: copy.conversation.attachLayer,
            icon: MENU_ICONS.attach,
            disabled: !layer.features.length,
            onSelect: () => props.onDrawingUse(layer),
          },
          {
            id: 'save',
            label: '保存到工作区',
            icon: MENU_ICONS.add,
            disabled: !layer.features.length,
            onSelect: () => props.onDrawingUse(layer, undefined, true),
          },
          {
            id: 'rename',
            label: '重命名',
            icon: MENU_ICONS.rename,
            onSelect: () => {setRenameDrawing(layer.id); setDrawingName(layer.title);},
          },
        ],
      },
      {
        id: 'danger',
        items: [{
          id: 'remove',
          label: '删除草图图层',
          icon: MENU_ICONS.trash,
          danger: true,
          disabled: layer.locked,
          onSelect: () => props.onRemoveDrawing(layer),
        }],
      },
    ];
  }

  function buildWorkspaceAssetMenuGroups(asset: Asset): FloatingMenuGroup[] {
    const onMap = findLayerForAsset(asset.id, asset.gee_id);
    const isTable = asset.kind === 'table' || asset.kind === 'chart';
    return [
      {
        id: 'primary',
        items: [
          isTable
            ? {
                id: 'open-table',
                label: asset.kind === 'chart' ? '打开图表' : '查看表格',
                icon: MENU_ICONS.info,
                onSelect: () => {
                  void request<AssetDetail>(`${workspace}/assets/${asset.id}`).then(props.onTable).catch(e => setNotice(e.message));
                },
              }
            : onMap
              ? {
                  id: 'locate',
                  label: '定位到图层',
                  icon: MENU_ICONS.fit,
                  onSelect: () => props.onLocateLayer(onMap),
                }
              : {
                  id: 'add-map',
                  label: '添加到地图',
                  icon: MENU_ICONS.map,
                  onSelect: () => {
                    void request<AssetDetail>(`${workspace}/assets/${asset.id}`).then(props.onAddLayer).catch(e => setNotice(e.message));
                  },
                },
          {
            id: 'attach',
            label: '引用到对话',
            icon: MENU_ICONS.attach,
            onSelect: () => props.onAttach(asset),
          },
        ],
      },
      {
        id: 'manage',
        items: [
          {
            id: 'rename',
            label: '重命名',
            icon: MENU_ICONS.rename,
            onSelect: () => {setRename(asset.title); setRenaming(asset.id);},
          },
          {
            id: 'copy-mention',
            label: '复制 @引用',
            icon: MENU_ICONS.copy,
            onSelect: () => copyText(`@${asset.title}`, '已复制 @引用'),
          },
          ...(asset.gee_id ? [{
            id: 'copy-id',
            label: '复制 Asset ID',
            icon: MENU_ICONS.copy,
            onSelect: () => copyText(asset.gee_id!, '已复制 Asset ID'),
          }] : []),
        ],
      },
      {
        id: 'danger',
        items: [{
          id: 'remove',
          label: '移出工作区',
          icon: MENU_ICONS.trash,
          danger: true,
          onSelect: () => {
            void props.onEdit(asset, {saved: false}).then(() => {
              setNotice('已从工作区移出');
              if (selected?.id === asset.id) props.onClosePreview();
            }).catch(e => setNotice(e.message));
          },
        }],
      },
    ];
  }

  function buildRemoteAssetMenuGroups(item: CatalogItem): FloatingMenuGroup[] {
    const onMap = findLayerForAsset(undefined, item.gee_id);
    const alreadyInWorkspace = props.assets.some(a => a.saved && a.gee_id === item.gee_id);
    return [
      {
        id: 'primary',
        items: [
          onMap
            ? {
                id: 'locate',
                label: '定位到图层',
                icon: MENU_ICONS.fit,
                onSelect: () => props.onLocateLayer(onMap),
              }
            : {
                id: 'add-map',
                label: '添加到地图',
                icon: MENU_ICONS.map,
                onSelect: () => props.onRemoteAddLayer(item.gee_id),
              },
          {
            id: 'attach',
            label: '引用到对话',
            icon: MENU_ICONS.attach,
            onSelect: () => props.onRemoteAttach(item.gee_id),
          },
        ],
      },
      {
        id: 'manage',
        items: [
          {
            id: 'save-workspace',
            label: alreadyInWorkspace ? '已在工作区' : '加入工作区',
            icon: MENU_ICONS.add,
            disabled: alreadyInWorkspace,
            onSelect: () => props.onRemoteSave(item.gee_id),
          },
          {
            id: 'copy-mention',
            label: '复制 @引用',
            icon: MENU_ICONS.copy,
            onSelect: () => copyText(`@${item.title}`, '已复制 @引用'),
          },
          {
            id: 'copy-id',
            label: '复制 Asset ID',
            icon: MENU_ICONS.copy,
            onSelect: () => copyText(item.gee_id, '已复制 Asset ID'),
          },
        ],
      },
    ];
  }

  const filter = (title: string, reference?: string | null) => `${title} ${reference ?? ''}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());
  const matches = props.assets.filter(asset => filter(asset.title, asset.gee_id) && (!kind || asset.kind === kind) && (!origin || asset.origin === origin));
  const remote = source === 'catalog' ? catalog ?? [] : project?.items.filter(item => filter(item.title, item.gee_id)) ?? [];
  const loadingRemote = source === 'catalog' ? !catalog && !catalogError : remoteLoading;
  const errorRemote = source === 'catalog' ? catalogError : remoteError;

  const activeStyleLayer = styleLayerId ? props.layers.find(l => l.id === styleLayerId) ?? null : null;
  const activeDetailLayer = detailLayerId ? props.layers.find(l => l.id === detailLayerId) ?? null : null;
  const selectedLayerOnMap = selected ? findLayerForAsset(selected.id, selected.gee_id) : undefined;

  return <aside className="asset-pane surface" aria-label="资产与图层">
    <PanelResize side="left" onWidth={props.onWidth} onFinish={props.onResize} />
    <header className="pane-head">
      <div className="switch">
        <button aria-pressed={section === 'assets'} onClick={() => setSection('assets')}>资产</button>
        <button aria-pressed={section === 'layers'} onClick={() => setSection('layers')}>图层 <span className="count">{props.layers.length + props.drawings.length}</span></button>
      </div>
      <button className="icon" aria-label="收起资产面板" onClick={props.close}>‹</button>
    </header>

    {section === 'layers' ? <div className="pane-scroll pad">
      <section className="layer-group">
        <div className="layer-heading"><h3>绘图</h3><button className="text-action" onClick={props.onNewDrawing}>＋ 新建绘图层</button></div>
        {props.drawings.map(layer => {
          const isExpanded = Boolean(expandedLayers[layer.id]);
          const isContextOpen = popover?.id === `drawing:${layer.id}`;
          return <section key={layer.id}>
            <div
              className={`layer-row drawing-label ${props.selectedLayer === layer.id ? 'selected' : ''} ${isContextOpen ? 'is-context-active' : ''}`}
              onContextMenu={(event: MouseEvent<HTMLDivElement>) => {
                event.preventDefault();
                openMenu({
                  id: `drawing:${layer.id}`,
                  point: {x: event.clientX, y: event.clientY},
                  groups: buildDrawingMenuGroups(layer),
                  ariaLabel: `绘图层操作 · ${layer.title}`,
                });
              }}
            >
              <button
                type="button"
                className={`layer-caret ${isExpanded ? 'is-open' : ''} ${!layer.features.length ? 'is-empty' : ''}`}
                aria-label={isExpanded ? '收起要素' : '展开要素'}
                aria-expanded={isExpanded}
                disabled={!layer.features.length}
                onClick={() => toggleLayerExpand(layer.id)}
              >
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                  <path d="M5.5 3.75 10.25 8 5.5 12.25" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </button>
              <input type="checkbox" aria-label={`显示 ${layer.title}`} checked={layer.visible} onChange={() => props.onDrawingChange(layer.id, {visible: !layer.visible})} />
              <i className="layer-dot" style={{background: drawingColor(layer.colorIndex)}} />
              <button type="button" className="plain grow layer-title" aria-expanded={isExpanded}
                onClick={() => toggleLayerExpand(layer.id)}>
                <strong>{layer.title}</strong><small>{drawingCounts(layer) || '空图层'}{props.target === layer.id && ' · 绘制目标'}</small>
              </button>
              <IconButton
                name="more"
                label={`${layer.title} 更多操作`}
                aria-haspopup="menu"
                aria-expanded={isContextOpen}
                onClick={event => openMenu({
                  id: `drawing:${layer.id}`,
                  anchorEl: event.currentTarget,
                  groups: buildDrawingMenuGroups(layer),
                  ariaLabel: `绘图层操作 · ${layer.title}`,
                })}
              />
            </div>
            {renameDrawing === layer.id && <form className="inline-form row-actions" onSubmit={event => {
              event.preventDefault();
              if (drawingName.trim()) {props.onDrawingChange(layer.id, {title: drawingName.trim()}); setRenameDrawing('');}
            }}>
              <input value={drawingName} maxLength={72} aria-label="绘图层名称" onChange={event => setDrawingName(event.target.value)} autoFocus />
              <button>保存</button><IconButton name="close" label="取消重命名" onClick={() => setRenameDrawing('')} />
            </form>}
            {isExpanded && layer.features.length > 0 && <div className="drawing-layer">
              <div className="drawing-content">
                {layer.features.map(item => <div key={item.id}><div className={`drawing-feature ${props.selectedFeature === item.id ? 'selected' : ''}`}>
                  <button className="plain grow" aria-label={`定位 ${item.name}`} onClick={() => props.onSelectDrawing(layer, item)}>{item.name}<small>{shapeNames[item.geometry.type]}</small></button>
                  <IconButton name="attach" label={copy.conversation.attachItem(item.name)} onClick={() => props.onDrawingUse(layer, item)} />
                  <IconButton name="edit" label={`重命名 ${item.name}`} disabled={layer.locked}
                    onClick={() => {setRenameDrawing(item.id); setDrawingName(item.name);}} />
                  <IconButton name="trash" label={`删除 ${item.name}`} disabled={layer.locked} onClick={() => props.onRemoveDrawing(layer, item)} />
                </div>{renameDrawing === item.id && !layer.locked && <form className="inline-form row-actions" onSubmit={event => {
                  event.preventDefault();
                  if (!drawingName.trim()) return;
                  if (props.onRenameFeature(layer.id, item.id, drawingName.trim())) setRenameDrawing('');
                }}>
                  <input value={drawingName} maxLength={72} aria-label="绘图要素名称" onChange={event => setDrawingName(event.target.value)} autoFocus />
                  <button disabled={!drawingName.trim()}>保存</button><IconButton name="close" label="取消重命名" onClick={() => setRenameDrawing('')} />
                </form>}</div>)}
              </div>
            </div>}
          </section>;
        })}
      </section>

      {(['添加到地图的数据', '分析结果'] as const).map((label, group) => {
        const items = [...props.layers].reverse().filter(item => item.id.startsWith('result:') === Boolean(group));
        return items.length > 0 && <section className="layer-group" key={label}>
          <div className="layer-heading"><h3>{label}</h3></div>
          {items.map(layer => {
            const hasLegend = layerHasLegend(layer);
            const isExpanded = hasLegend && (expandedLayers[layer.id] ?? (props.selectedLayer === layer.id));
            const isContextOpen = popover?.id === `layer:${layer.id}`;
            const dropClass = dropIndicator?.id === layer.id
              ? (dropIndicator.pos === 'before' ? 'is-drop-before' : 'is-drop-after')
              : '';

            return <div
              key={layer.id}
              className={`layer-entry ${dropClass} ${dragLayerId === layer.id ? 'is-dragging' : ''}`.trim()}
              draggable
              onDragStart={event => {
                setDragLayerId(layer.id);
                const payload = JSON.stringify({
                  kind: 'layer',
                  layerId: layer.id,
                  assetId: layer.asset?.id,
                });
                event.dataTransfer.setData('application/x-nadir-layer', payload);
                event.dataTransfer.setData('application/x-nadir-drag', payload);
                event.dataTransfer.effectAllowed = 'copyMove';
              }}
              onDragEnd={() => {
                setDragLayerId('');
                setDropIndicator(null);
              }}
              onDragOver={event => {
                if (!dragLayerId || dragLayerId === layer.id) return;
                event.preventDefault();
                event.stopPropagation();
                const rect = event.currentTarget.getBoundingClientRect();
                const pos: 'before' | 'after' = event.clientY < rect.top + rect.height / 2 ? 'before' : 'after';
                setDropIndicator(prev => prev?.id === layer.id && prev.pos === pos ? prev : {id: layer.id, pos});
              }}
              onDrop={event => {
                if (!dragLayerId || dragLayerId === layer.id) return;
                event.preventDefault();
                event.stopPropagation();
                const pos = dropIndicator?.id === layer.id ? dropIndicator.pos : 'before';
                props.onReorderLayer?.(dragLayerId, layer.id, pos);
                setDragLayerId('');
                setDropIndicator(null);
              }}
            >
              <div
                className={`layer-row layer-row-slim ${props.selectedLayer === layer.id ? 'selected' : ''} ${isContextOpen ? 'is-context-active' : ''}`}
                onContextMenu={(event: MouseEvent<HTMLDivElement>) => {
                  event.preventDefault();
                  props.onLayer(layer.id);
                  openMenu({
                    id: `layer:${layer.id}`,
                    point: {x: event.clientX, y: event.clientY},
                    groups: buildLayerMenuGroups(layer),
                    ariaLabel: `图层操作 · ${layer.title}`,
                  });
                }}
              >
                <button
                  type="button"
                  className={`layer-caret ${isExpanded ? 'is-open' : ''} ${!hasLegend ? 'is-empty' : ''}`}
                  aria-label={isExpanded ? '收起图例' : '展开图例'}
                  aria-expanded={isExpanded}
                  disabled={!hasLegend}
                  onClick={() => toggleLayerExpand(layer.id)}
                >
                  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                    <path d="M5.5 3.75 10.25 8 5.5 12.25" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </button>
                <input
                  type="checkbox"
                  aria-label={`显示 ${layer.title}`}
                  checked={layer.visible}
                  onChange={() => props.onToggleLayer(layer.id)}
                />
                <button
                  type="button"
                  className="plain grow layer-title layer-title-ellipsis"
                  title={layer.title}
                  onClick={() => hasLegend ? toggleLayerExpand(layer.id) : props.onLayer(layer.id)}
                >
                  {layer.title}
                </button>
                {layer.asset && (
                  <IconButton
                    name="attach"
                    label={copy.conversation.attachItem(layer.title)}
                    onClick={() => props.onAttach(layer.asset!)}
                  />
                )}
                <IconButton
                  name="more"
                  label={`${layer.title} 更多操作`}
                  aria-haspopup="menu"
                  aria-expanded={isContextOpen}
                  onClick={event => {
                    props.onLayer(layer.id);
                    openMenu({
                      id: `layer:${layer.id}`,
                      anchorEl: event.currentTarget,
                      groups: buildLayerMenuGroups(layer),
                      ariaLabel: `图层操作 · ${layer.title}`,
                    });
                  }}
                />
              </div>
              {isExpanded && hasLegend && <LayerLegend layer={layer} />}
            </div>;
          })}
        </section>;
      })}
    </div> : <>
      <div className="pad asset-tools">
        <div className="segmented" aria-label="数据来源">
          <button aria-pressed={source === 'library'} onClick={() => setSource('library')}>工作区资产</button>
          <button aria-pressed={source === 'project'} onClick={() => setSource('project')}>我的 GEE</button>
          <button aria-pressed={source === 'catalog'} onClick={() => setSource('catalog')}>公开目录</button>
        </div>
        <input type="search" aria-label="搜索数据" placeholder="按名称或 ID 搜索" value={query} onChange={e => setQuery(e.target.value)} />

        {/* Merged top toolbar row */}
        <div className="asset-toolbar-row">
          <button className="text-action" onClick={() => setImporting(!importing)} aria-expanded={importing}>＋ 从 Asset ID 添加</button>
          <div className="asset-toolbar-right">
            {source === 'project' && project && project.parent !== project.root && (
              <button className="text-action" onClick={() => openFolder(project.parent.slice(0, project.parent.lastIndexOf('/')))}>‹ 上一级</button>
            )}
            {source === 'project' && (
              <button className="text-action" disabled={remoteLoading} onClick={() => openFolder(folder.current, undefined, true)}>刷新资产</button>
            )}
          </div>
        </div>

        {importing && <form className="inline-form" onSubmit={e => {e.preventDefault(); if (id.trim()) props.onRemote(id.trim());}}>
          <input value={id} onChange={e => setId(e.target.value)} aria-label="GEE Asset ID" placeholder="如 USGS/SRTMGL1_003" />
          <button type="submit" disabled={!id.trim()}>预览</button>
        </form>}

        {source === 'library' && <div className="asset-filters-grid">
          <CustomSelect ariaLabel="按来源筛选" value={origin} options={originFilterOptions} onChange={setOrigin} compact />
          <CustomSelect ariaLabel="按类型筛选" value={kind} options={kindFilterOptions} onChange={setKind} compact />
        </div>}
      </div>

      {source === 'project' && project && <div className="asset-location small muted">GEE Cloud Project · {project.root.split('/')[1]}</div>}

      <div className="asset-list">
        {source === 'library' ? <>
          {matches.map(asset => {
            const isContextOpen = popover?.id === `asset:${asset.id}`;
            const isRenaming = renaming === asset.id;
            return <div
              key={asset.id}
              draggable={!isRenaming}
              onDragStart={event => {
                if (isRenaming) return;
                const payload = JSON.stringify({
                  kind: 'workspace-asset',
                  assetId: asset.id,
                  title: asset.title,
                });
                event.dataTransfer.setData('application/x-nadir-asset', payload);
                event.dataTransfer.setData('application/x-nadir-drag', payload);
                event.dataTransfer.effectAllowed = 'copy';
              }}
              className={`asset-row ${selected?.id === asset.id ? 'selected' : ''} ${isContextOpen ? 'is-context-active' : ''}`}
              onContextMenu={(event: MouseEvent<HTMLDivElement>) => {
                event.preventDefault();
                openMenu({
                  id: `asset:${asset.id}`,
                  point: {x: event.clientX, y: event.clientY},
                  groups: buildWorkspaceAssetMenuGroups(asset),
                  ariaLabel: `工作区资产操作 · ${asset.title}`,
                });
              }}
            >
              {isRenaming ? (
                <div className="asset-entry asset-inline-rename">
                  <span className="asset-symbol" aria-hidden="true">{symbols[asset.kind]}</span>
                  <input
                    ref={renameInputRef}
                    className="asset-rename-input"
                    aria-label="资产名称"
                    value={rename}
                    maxLength={120}
                    onChange={e => setRename(e.target.value)}
                    onBlur={() => commitInlineRename(asset)}
                    onKeyDown={e => {
                      if (e.key === 'Enter') {e.preventDefault(); commitInlineRename(asset);}
                      else if (e.key === 'Escape') {e.preventDefault(); setRenaming('');}
                    }}
                  />
                </div>
              ) : (
                <button
                  className="asset-entry"
                  onClick={() => props.onSelect(asset)}
                  onDoubleClick={() => {
                    if (asset.kind === 'table' || asset.kind === 'chart') {
                      void request<AssetDetail>(`${workspace}/assets/${asset.id}`).then(props.onTable).catch(e => setNotice(e.message));
                    } else {
                      const existing = findLayerForAsset(asset.id, asset.gee_id);
                      if (existing) props.onLocateLayer(existing);
                      else void request<AssetDetail>(`${workspace}/assets/${asset.id}`).then(props.onAddLayer).catch(e => setNotice(e.message));
                    }
                  }}
                >
                  <span className="asset-symbol" aria-hidden="true">{symbols[asset.kind]}</span>
                  <span className="asset-text"><strong>{asset.title}</strong><small>{sourceLabel(asset)}</small></span>
                </button>
              )}
              <IconButton name="attach" label={copy.conversation.attachItem(asset.title)} onClick={() => props.onAttach(asset)} />
              <IconButton
                name="more"
                label={`${asset.title} 更多操作`}
                aria-haspopup="menu"
                aria-expanded={isContextOpen}
                onClick={event => openMenu({
                  id: `asset:${asset.id}`,
                  anchorEl: event.currentTarget,
                  groups: buildWorkspaceAssetMenuGroups(asset),
                  ariaLabel: `工作区资产操作 · ${asset.title}`,
                })}
              />
            </div>;
          })}
          {matches.length === 0 && <p className="small muted asset-empty">{props.assets.length ? '没有匹配结果。' : '从「我的 GEE」或「公开目录」预览并加入数据。'}</p>}
        </> : <>
          {loadingRemote && <p className="small muted asset-empty" role="status">{source === 'catalog' ? '正在查询公开目录…' : '正在读取资产…'}</p>}
          {errorRemote && <p className="small error asset-empty" role="alert">{errorRemote}
            {source === 'catalog' && <button onClick={() => setCatalogRetry(value => value + 1)}>重试</button>}</p>}
          {remote.map(item => {
            const isContextOpen = popover?.id === `remote:${item.gee_id}`;
            return <div
              key={item.gee_id}
              draggable={item.kind !== 'folder'}
              onDragStart={event => {
                if (item.kind === 'folder') return;
                const payload = JSON.stringify({
                  kind: 'remote-asset',
                  geeId: item.gee_id,
                  title: item.title,
                });
                event.dataTransfer.setData('application/x-nadir-asset', payload);
                event.dataTransfer.setData('application/x-nadir-drag', payload);
                event.dataTransfer.effectAllowed = 'copy';
              }}
              className={`asset-row ${selected?.gee_id === item.gee_id ? 'selected' : ''} ${isContextOpen ? 'is-context-active' : ''}`}
              onContextMenu={(event: MouseEvent<HTMLDivElement>) => {
                if (item.kind === 'folder') return;
                event.preventDefault();
                openMenu({
                  id: `remote:${item.gee_id}`,
                  point: {x: event.clientX, y: event.clientY},
                  groups: buildRemoteAssetMenuGroups(item),
                  ariaLabel: `资产操作 · ${item.title}`,
                });
              }}
            >
              <button
                className="asset-entry"
                onClick={() => item.kind === 'folder' ? openFolder(item.gee_id) : props.onRemote(item.gee_id)}
                onDoubleClick={() => {
                  if (item.kind === 'folder') return;
                  const existing = findLayerForAsset(undefined, item.gee_id);
                  if (existing) props.onLocateLayer(existing);
                  else props.onRemoteAddLayer(item.gee_id);
                }}
              >
                <span className="asset-symbol" aria-hidden="true">{symbols[item.kind]}</span>
                <span className="asset-text">
                  <strong>{item.title}</strong>
                  <small>{source === 'catalog' ? item.gee_id : `${kindLabels[item.kind]} · GEE 项目`}</small>
                  {source === 'catalog' && item.description && <small title={item.description}>{item.description}</small>}
                </span>
              </button>
              {item.kind !== 'folder' && <IconButton name="attach" label={copy.conversation.attachItem(item.title)} onClick={() => props.onRemoteAttach(item.gee_id)} />}
              {item.kind !== 'folder' && <IconButton
                name="more"
                label={`${item.title} 更多操作`}
                aria-haspopup="menu"
                aria-expanded={isContextOpen}
                onClick={event => openMenu({
                  id: `remote:${item.gee_id}`,
                  anchorEl: event.currentTarget,
                  groups: buildRemoteAssetMenuGroups(item),
                  ariaLabel: `资产操作 · ${item.title}`,
                })}
              />}
            </div>;
          })}
          {!loadingRemote && !errorRemote && remote.length === 0 && <p className="small muted asset-empty">
            {source === 'catalog' ? '没有匹配的公开数据。试试数据集 ID 或其他关键词。' : '没有匹配资产。'}</p>}
          {source === 'project' && project?.next && <button className="text-action" disabled={remoteLoading}
            onClick={() => openFolder(folder.current, project.next!)}>加载更多</button>}
        </>}
      </div>

      {notice && <p className="asset-location small muted" role="status">{notice}</p>}

      {(selected || props.loading) && <div className="asset-preview">
        <div className="asset-preview-title">
          <div>
            {selected && <div className="eyebrow">{sourceLabel(selected)}</div>}
            <h2>{selected?.title ?? '正在读取资产预览…'}</h2>
          </div>
          <IconButton name="close" label="关闭资产预览" onClick={props.onClosePreview} />
        </div>
        {selected && <>
          {selected.gee_id && <p className="asset-id">{selected.gee_id}</p>}
          {selected.run_id && <p className="small muted">来源运行 · {selected.run_id.slice(0, 8)}</p>}
          <dl className="preview-info">
            {selected.bands?.length ? <div><dt>波段</dt><dd>{selected.bands.join(' · ')}</dd></div> : null}
            {selected.fields?.length ? <div><dt>字段</dt><dd>{selected.fields.join(' · ')}</dd></div> : null}
            {selected.scale && <div><dt>标称尺度</dt><dd>{Number(selected.scale.toPrecision(4))} m</dd></div>}
            {selected.feature_count != null && <div><dt>要素数</dt><dd>{selected.feature_count}</dd></div>}
            {selected.table && <div><dt>数据表</dt><dd>{selected.table.rows.length} 行</dd></div>}
            {selected.time && <div><dt>影像日期</dt><dd>{new Date(selected.time).toISOString().slice(0, 10)}</dd></div>}
          </dl>
          {/* Strictly 1 row of 2 side-by-side buttons */}
          <div className="asset-preview-actions">
            <button className="primary" onClick={() => props.onAttach(selected)}>{copy.conversation.attach}</button>
            {selected.table ? (
              <button onClick={() => props.onTable(selected)}>{selected.kind === 'chart' ? '打开图表' : '查看表格'}</button>
            ) : selectedLayerOnMap ? (
              <button onClick={() => props.onLocateLayer(selectedLayerOnMap)}>定位到图层</button>
            ) : (selected.layer_url || selected.geometry || selected.geojson) ? (
              <button onClick={() => props.onAddLayer(selected)}>添加到地图</button>
            ) : !selected.saved ? (
              <button onClick={() => edit(selected, {saved: true}, '已加入工作区')}>加入工作区</button>
            ) : null}
          </div>
        </>}
      </div>}
    </>}

    {/* Shared FloatingPopover for all Layer & Asset overflow/context menus */}
    <FloatingPopover
      open={Boolean(popover)}
      onClose={() => setPopover(null)}
      anchorEl={popover?.point ? null : popover?.anchorEl}
      point={popover?.point ?? null}
      align="end"
      groups={popover?.groups}
      ariaLabel={popover?.ariaLabel}
    />

    {/* Centered Symbology Modal */}
    {activeStyleLayer && activeStyleLayer.styleUrl && (
      <RasterStyleEditor
        key={activeStyleLayer.id}
        getViewport={props.getViewport}
        layer={activeStyleLayer}
        request={request}
        profiles={props.styleProfiles}
        onPrepare={failed => props.onLayerPreparation(activeStyleLayer, failed)}
        onApply={response => props.onLayerStyle(activeStyleLayer.id, response)}
        onOpacity={opacity => props.onLayerOpacity(activeStyleLayer.id, opacity)}
        close={() => setStyleLayerId('')}
      />
    )}

    {/* Centered Layer Details / Metadata Modal */}
    {activeDetailLayer && (
      <CenteredModal
        open
        onClose={() => setDetailLayerId('')}
        title={`图层详情 · ${activeDetailLayer.title}`}
        subtitle={resolveLayerKind(activeDetailLayer) === 'vector' ? '矢量图层' : resolveLayerKind(activeDetailLayer) === 'raster_multiband' ? '多波段影像' : '单波段栅格'}
        width={440}
      >
        <dl className="preview-info layer-detail-dl">
          {activeDetailLayer.metadata?.dataset && <div><dt>数据集</dt><dd>{activeDetailLayer.metadata.dataset}</dd></div>}
          {Boolean((activeDetailLayer.display?.visualization?.bands ?? activeDetailLayer.metadata?.visualization?.bands ?? activeDetailLayer.metadata?.bands)?.length) && (
            <div><dt>显示波段</dt><dd>{(activeDetailLayer.display?.visualization?.bands ?? activeDetailLayer.metadata?.visualization?.bands ?? activeDetailLayer.metadata?.bands)?.join(' · ')}</dd></div>
          )}
          {(() => {
            const visual = activeDetailLayer.display?.visualization ?? activeDetailLayer.metadata?.visualization;
            if (visual?.min != null && visual?.max != null) {
              return <div><dt>拉伸范围</dt><dd>{[visual.min, visual.max]
                .map(value => [value].flat().map(number => Number(number.toPrecision(4))).join(' / ')).join(' → ')} {activeDetailLayer.display?.unit}</dd></div>;
            }
            return null;
          })()}
          {activeDetailLayer.metadata?.periods?.length ? <div><dt>时段</dt><dd>{activeDetailLayer.metadata.periods.join(' · ')}</dd></div> : null}
          {activeDetailLayer.metadata?.processing?.length ? <div><dt>处理</dt><dd>{activeDetailLayer.metadata.processing.join(' · ')}</dd></div> : null}
          {activeDetailLayer.geojson && <div><dt>要素数</dt><dd>{activeDetailLayer.geojson.features.length}</dd></div>}
          {activeDetailLayer.bounds && <div><dt>范围</dt><dd>{activeDetailLayer.bounds.map(value => value.toFixed(4)).join(', ')}</dd></div>}
          {activeDetailLayer.metadata?.event_match && <>
            <div><dt>事件位置</dt><dd>{activeDetailLayer.metadata.event_match.coordinates.map(value => value.toFixed(5)).join(', ')}</dd></div>
            <div><dt>连续观测</dt><dd>{activeDetailLayer.metadata.event_match.observed.join(' · ')}</dd></div>
            <div><dt>{activeDetailLayer.metadata.event_match.metric}</dt><dd>{activeDetailLayer.metadata.event_match.values.map(value => Number(value.toPrecision(5))).join(' · ')} {activeDetailLayer.metadata.event_match.unit}</dd></div>
            <div className="comparison-meta"><dt>对照影像</dt><dd>{activeDetailLayer.metadata.event_match.scene}</dd></div>
            <div><dt>采集时间</dt><dd>{activeDetailLayer.metadata.event_match.acquired}</dd></div>
            <div><dt>搜索范围</dt><dd>{activeDetailLayer.metadata.event_match.scope.name} · {activeDetailLayer.metadata.event_match.scope.from} 至 {activeDetailLayer.metadata.event_match.scope.until_exclusive}（不含）</dd></div>
          </>}
        </dl>
      </CenteredModal>
    )}
  </aside>;
}
