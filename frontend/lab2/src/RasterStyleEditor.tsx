import {useEffect, useState, type FormEvent} from 'react';
import {api, type Bbox, type LayerKind, type LayerTile, type MapLayer, type RasterStyleProfile, type Snapshot, type StyleMode, type VectorStyle} from './api';
import {CenteredModal, ColorPopover, ColorRampPopover, CustomSelect, NADIR_BRAND_PRIMARIES, rampColorsFor, type CustomSelectOption} from './ui';

type VectorGeomType = 'polygon' | 'polyline' | 'point';
type StretchPreset = 'auto' | 'p2_98' | 'original' | 'custom';

const CONTINUOUS_MODES: StyleMode[] = ['ocean', 'vegetation', 'desert', 'urban', 'glacier', 'diverging', 'heat', 'terrain', 'sequential', 'gray'];
const isContinuousRamp = (mode: StyleMode) => CONTINUOUS_MODES.includes(mode);

export function resolveLayerKind(layer: MapLayer): LayerKind {
  if (layer.layerKind) return layer.layerKind;
  if (layer.metadata?.layer_kind) return layer.metadata.layer_kind;
  if (layer.assetType === 'FeatureCollection' || layer.metadata?.asset_type === 'FeatureCollection' ||
      layer.asset?.kind === 'vector' || layer.asset?.kind === 'points' || layer.asset?.kind === 'region' ||
      layer.geojson || layer.geometry) {
    return 'vector';
  }
  if (layer.metadata?.categorical || layer.display?.mode === 'classes' || layer.display?.mode === 'contrast' || layer.display?.mode === 'brand') {
    return 'raster_singleband';
  }
  const bands = layer.display?.visualization.bands ?? layer.metadata?.visualization?.bands ?? layer.metadata?.bands;
  if (bands?.length === 3 && bands[0] === 'vis-red' && bands[1] === 'vis-green' && bands[2] === 'vis-blue') {
    return 'vector';
  }
  return (bands?.length ?? 0) >= 3 ? 'raster_multiband' : 'raster_singleband';
}

export function isImageryLayer(layer: MapLayer) {
  return resolveLayerKind(layer) === 'raster_multiband';
}

function inferVectorGeomKind(layer: MapLayer): 'point' | 'line' | 'polygon' | 'mixed' {
  if (layer.metadata?.vector_geom_type) return layer.metadata.vector_geom_type;
  if (layer.asset?.kind === 'points' || layer.geometry?.type === 'point') return 'point';
  if (layer.geometry?.type === 'line') return 'line';
  if (layer.geometry?.type === 'polygon' || layer.geometry?.type === 'rectangle') return 'polygon';
  if (layer.geojson?.features?.length) {
    const types = new Set<string>();
    for (const f of layer.geojson.features.slice(0, 50)) {
      const t = f.geometry?.type ?? '';
      if (t.includes('Point')) types.add('point');
      else if (t.includes('Line')) types.add('line');
      else if (t.includes('Polygon')) types.add('polygon');
      else if (t === 'GeometryCollection') types.add('mixed');
    }
    if (types.size === 1) return [...types][0] as 'point' | 'line' | 'polygon' | 'mixed';
    if (types.size > 1) return 'mixed';
  }
  return 'mixed';
}

function toEditorGeom(kind: 'point' | 'line' | 'polygon' | 'mixed'): VectorGeomType {
  if (kind === 'point') return 'point';
  if (kind === 'line') return 'polyline';
  return 'polygon';
}

function formatTick(val: number | undefined): string {
  if (val == null || !Number.isFinite(val)) return '—';
  if (Math.abs(val) >= 1000) return val.toFixed(0);
  if (Math.abs(val) >= 10) return Number(val.toFixed(1)).toString();
  return Number(val.toPrecision(3)).toString();
}

const DEFAULT_VECTOR: VectorStyle = {
  color: '#0F4C81',
  width: 2,
  strokeOpacity: 1,
  lineType: 'solid',
  fillColor: '#6AD4F5',
  fillOpacity: 0.25,
  pointSize: 5,
};

const UNIQUE_PALETTE_OPTIONS: CustomSelectOption<'classes' | 'contrast' | 'brand'>[] = [
  {value: 'classes', label: '原始分类色'},
  {value: 'contrast', label: '高对比分类'},
  {value: 'brand', label: '柔和五色'},
];

export function RasterStyleEditor({
  getViewport,
  layer,
  request,
  profiles,
  onPrepare,
  onApply,
  onOpacity,
  close,
}: {
  getViewport: () => Bbox | null;
  layer: MapLayer;
  request: typeof api;
  profiles: Map<string, Snapshot<RasterStyleProfile>>;
  onPrepare: (failed?: boolean) => void;
  onApply: (response: LayerTile) => void;
  onOpacity: (opacity: number) => void;
  close: () => void;
}) {
  const endpoint = layer.styleUrl!;
  const cache = profiles.get(endpoint);
  const known = cache && cache.until > Date.now() ? cache.value : undefined;
  const [info, setInfo] = useState(known);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);

  // Single-band state
  const initMode = layer.display?.mode ?? 'original';
  const initIsUnique = initMode === 'classes' || initMode === 'contrast' || initMode === 'brand' || known?.kind === 'categorical';
  const [rasterTab, setRasterTab] = useState<'continuous' | 'unique'>(initIsUnique ? 'unique' : 'continuous');
  const [rampMode, setRampMode] = useState<StyleMode>(isContinuousRamp(initMode) ? initMode : 'ocean');
  const [uniqueMode, setUniqueMode] = useState<'classes' | 'contrast' | 'brand'>(
    initMode === 'contrast' ? 'contrast' : initMode === 'brand' ? 'brand' : 'classes',
  );
  const [reverse, setReverse] = useState(Boolean(layer.display?.reverse));
  const [stretch, setStretch] = useState<StretchPreset>(layer.display?.stretch ?? (layer.display?.range ? 'custom' : 'auto'));
  const [band, setBand] = useState(layer.display?.visualization.bands?.[0] ?? known?.bands[0] ?? layer.metadata?.bands?.[0] ?? '');
  const [minimum, setMinimum] = useState(layer.display?.range?.[0]?.toString() ?? '');
  const [maximum, setMaximum] = useState(layer.display?.range?.[1]?.toString() ?? '');
  const [hiddenValues, setHiddenValues] = useState<number[]>(layer.display?.hidden_values ?? []);
  const [customColors, setCustomColors] = useState<Record<string, string>>(layer.display?.custom_colors ?? {});
  const [discoveredClasses, setDiscoveredClasses] = useState<{value: number; label: string; color: string}[]>([]);
  const [discovering, setDiscovering] = useState(false);
  const [samplingBounds, setSamplingBounds] = useState<Bbox | null>(null);
  const [sampled, setSampled] = useState(false);
  const [discoverError, setDiscoverError] = useState('');

  // Multi-band RGB state
  const [rgbPreset, setRgbPreset] = useState<'original' | 'true_color' | 'false_color' | 'rgb'>(
    initMode === 'true_color' || initMode === 'false_color' || initMode === 'rgb' ? initMode : 'original',
  );
  const [rgb, setRgb] = useState<string[]>(
    layer.display?.visualization.bands?.slice(0, 3) ??
    known?.presets.true_color ??
    known?.bands.slice(0, 3) ??
    [],
  );

  // Vector state
  const initVec: VectorStyle = {
    ...DEFAULT_VECTOR,
    ...(known?.vectorStyle ?? {}),
    ...(layer.metadata?.vector_style ?? {}),
    ...(layer.display?.vector_style ?? {}),
  };
  const detectedGeomKind = info?.vectorGeomType ?? inferVectorGeomKind(layer);
  const isMixedVector = detectedGeomKind === 'mixed';
  const [geomType, setGeomType] = useState<VectorGeomType>(() => toEditorGeom(detectedGeomKind));
  const [fillEnabled, setFillEnabled] = useState(initVec.fillOpacity > 0);
  const [fillColor, setFillColor] = useState(initVec.fillColor || '#6AD4F5');
  const [fillOpacity, setFillOpacity] = useState(initVec.fillOpacity > 0 ? initVec.fillOpacity : 0.25);
  const [strokeEnabled, setStrokeEnabled] = useState(initVec.width > 0 && (initVec.strokeOpacity ?? 1) > 0);
  const [strokeColor, setStrokeColor] = useState(initVec.color || '#0F4C81');
  const [strokeWidth, setStrokeWidth] = useState(initVec.width > 0 ? initVec.width : 2);
  const [lineType, setLineType] = useState<'solid' | 'dashed'>(initVec.lineType === 'dashed' ? 'dashed' : 'solid');
  const [strokeOpacity, setStrokeOpacity] = useState(initVec.strokeOpacity ?? 1);
  const [pointSize, setPointSize] = useState(initVec.pointSize || 5);

  const opacity = layer.opacity ?? 0.85;

  useEffect(() => {
    if (known) return;
    const controller = new AbortController();
    request<RasterStyleProfile>(endpoint, undefined, controller.signal).then(profile => {
      if (controller.signal.aborted) return;
      profiles.set(endpoint, {value: profile, until: Date.now() + 120_000});
      if (profiles.size > 64) profiles.delete(profiles.keys().next().value!);
      setInfo(profile);
      if (profile.kind === 'categorical' && !layer.display) setRasterTab('unique');
      setBand(old => profile.bands.includes(old) ? old : profile.bands[0] ?? '');
      setRgb(old => old.length === 3 && old.every(value => profile.bands.includes(value)) ? old :
        profile.presets.true_color ?? profile.bands.slice(0, 3));
      if (profile.vectorGeomType) {
        setGeomType(toEditorGeom(profile.vectorGeomType));
      }
      if (profile.vectorStyle && !layer.display?.vector_style) {
        const vs = profile.vectorStyle;
        setFillEnabled(vs.fillOpacity > 0);
        setFillColor(vs.fillColor);
        setFillOpacity(vs.fillOpacity > 0 ? vs.fillOpacity : 0.25);
        setStrokeEnabled(vs.width > 0 && (vs.strokeOpacity ?? 1) > 0);
        setStrokeColor(vs.color);
        setStrokeWidth(vs.width > 0 ? vs.width : 2);
        setLineType(vs.lineType === 'dashed' ? 'dashed' : 'solid');
        setStrokeOpacity(vs.strokeOpacity ?? 1);
        setPointSize(vs.pointSize || 5);
      }
    }).catch(err => {if (!controller.signal.aborted) setError(err.message);});
    return () => controller.abort();
  }, [endpoint, retry]);

  const layerKind: LayerKind = info?.layerKind ?? (info?.kind === 'vector' ? 'vector' : info?.kind === 'imagery' ? 'raster_multiband' : resolveLayerKind(layer));
  const isVector = layerKind === 'vector';
  const isMultiband = layerKind === 'raster_multiband';
  const activeClasses = info?.classes?.length ? info.classes : discoveredClasses;

  // Auto-sample unique values when switching singleband raster to unique tab
  useEffect(() => {
    if (!info || isVector || isMultiband || rasterTab !== 'unique' || info.classes.length > 0 || !info.discoverClasses || discoveredClasses.length > 0) return;
    const query = samplingBounds ? '?' + samplingBounds.map(n => 'sampling_bounds=' + n).join('&') : '';
    const uniqueUrl = endpoint.replace(/\/style$/, '/unique-values') + query;
    const controller = new AbortController();
    setDiscovering(true);
    setDiscoverError('');
    request<{band: string; method: string; classes: {value: number; label: string; color: string}[]}>(uniqueUrl, undefined, controller.signal)
      .then(res => {
        if (controller.signal.aborted) return;
        setSampled(res.method === 'sampled');
        setDiscoveredClasses(res.classes ?? []);
      })
      .catch(err => {
        if (!controller.signal.aborted) setDiscoverError(err instanceof Error ? err.message : '无法采样唯一值');
      })
      .finally(() => {
        if (!controller.signal.aborted) setDiscovering(false);
      });
    return () => controller.abort();
  }, [info, isVector, isMultiband, rasterTab, endpoint, samplingBounds]);

  const availableContinuousModes: StyleMode[] = [
    'ocean', 'vegetation', 'desert', 'urban', 'glacier',
    'diverging', 'heat',
    ...(info?.terrain.length ? ['terrain'] as const : []),
    'sequential', 'gray', 'original',
  ];

  const bandOptions: CustomSelectOption[] = (info?.bands ?? []).map(name => ({value: name, label: name}));

  // Compute live preview ticks for continuous ramp
  const visMinRaw = layer.display?.visualization?.min ?? layer.metadata?.visualization?.min;
  const visMaxRaw = layer.display?.visualization?.max ?? layer.metadata?.visualization?.max;
  const fallbackMin = Array.isArray(visMinRaw) ? visMinRaw[0] : visMinRaw;
  const fallbackMax = Array.isArray(visMaxRaw) ? visMaxRaw[0] : visMaxRaw;
  const previewMin = stretch === 'custom' && minimum.trim() !== '' && Number.isFinite(Number(minimum)) ? Number(minimum) : fallbackMin;
  const previewMax = stretch === 'custom' && maximum.trim() !== '' && Number.isFinite(Number(maximum)) ? Number(maximum) : fallbackMax;
  const previewMid = previewMin != null && previewMax != null ? (previewMin + previewMax) / 2 : undefined;
  const rampPreviewColors = rampColorsFor(rampMode, reverse);
  const rampPreviewBg = rampPreviewColors.length
    ? `linear-gradient(90deg, ${rampPreviewColors.join(', ')})`
    : 'repeating-linear-gradient(45deg, #e2e8f0 0 5px, #f8fafc 5px 10px)';

  function applyVectorPreset(preset: string) {
    if (geomType === 'polygon') {
      if (preset === 'soft') {
        setFillEnabled(true); setFillColor('#6AD4F5'); setFillOpacity(0.25);
        setStrokeEnabled(true); setStrokeColor('#0F4C81'); setStrokeWidth(1.5); setLineType('solid'); setStrokeOpacity(1);
      } else if (preset === 'outline') {
        setFillEnabled(false); setStrokeEnabled(true); setStrokeColor('#0F4C81'); setStrokeWidth(2); setLineType('solid'); setStrokeOpacity(1);
      } else if (preset === 'dashed') {
        setFillEnabled(false); setStrokeEnabled(true); setStrokeColor('#E64848'); setStrokeWidth(2); setLineType('dashed'); setStrokeOpacity(1);
      } else if (preset === 'highlight') {
        setFillEnabled(true); setFillColor('#E09F3E'); setFillOpacity(0.45);
        setStrokeEnabled(true); setStrokeColor('#B4761F'); setStrokeWidth(3); setLineType('solid'); setStrokeOpacity(1);
      }
    } else if (geomType === 'polyline') {
      setFillEnabled(false); setStrokeEnabled(true);
      if (preset === 'standard') {
        setStrokeColor('#0F4C81'); setStrokeWidth(2); setLineType('solid'); setStrokeOpacity(1);
      } else if (preset === 'bold') {
        setStrokeColor('#072442'); setStrokeWidth(4); setLineType('solid'); setStrokeOpacity(1);
      } else if (preset === 'dashed') {
        setStrokeColor('#0EA5E9'); setStrokeWidth(2); setLineType('dashed'); setStrokeOpacity(1);
      } else if (preset === 'subtle') {
        setStrokeColor('#6C7A89'); setStrokeWidth(1.5); setLineType('solid'); setStrokeOpacity(0.6);
      }
    } else {
      if (preset === 'outlined') {
        setFillEnabled(true); setFillColor('#0F4C81'); setFillOpacity(1); setPointSize(6);
        setStrokeEnabled(true); setStrokeColor('#FFFFFF'); setStrokeWidth(1.5); setStrokeOpacity(1);
      } else if (preset === 'solid') {
        setFillEnabled(true); setFillColor('#1E9E63'); setFillOpacity(1); setPointSize(6);
        setStrokeEnabled(false);
      } else if (preset === 'ring') {
        setFillEnabled(false); setPointSize(6);
        setStrokeEnabled(true); setStrokeColor('#0F4C81'); setStrokeWidth(2); setStrokeOpacity(1);
      } else if (preset === 'anchor') {
        setFillEnabled(true); setFillColor('#E64848'); setFillOpacity(1); setPointSize(8);
        setStrokeEnabled(true); setStrokeColor('#FFFFFF'); setStrokeWidth(2); setStrokeOpacity(1);
      }
    }
  }

  function handleReset() {
    onOpacity(0.85);
    setError('');
    if (isVector) {
      setFillEnabled(true); setFillColor('#6AD4F5'); setFillOpacity(0.25);
      setStrokeEnabled(true); setStrokeColor('#0F4C81'); setStrokeWidth(2); setLineType('solid'); setStrokeOpacity(1);
      setPointSize(5);
    } else if (isMultiband) {
      setRgbPreset('original');
      setRgb(info?.presets.true_color ?? info?.bands.slice(0, 3) ?? []);
    } else {
      setRampMode('original');
      setReverse(false);
      setStretch('auto');
      setMinimum('');
      setMaximum('');
      setHiddenValues([]);
      setCustomColors({});
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError('');

    if (isVector) {
      setBusy(true);
      onPrepare();
      try {
        onApply(await request<LayerTile>(endpoint, {
          mode: 'vector',
          vector_style: {
            color: strokeColor,
            width: strokeEnabled ? strokeWidth : 0,
            stroke_opacity: strokeEnabled ? strokeOpacity : 0,
            line_type: lineType,
            fill_color: fillColor,
            fill_opacity: fillEnabled ? fillOpacity : 0,
            point_size: pointSize,
          },
        }));
      } catch (err) {
        onPrepare(true);
        setError(err instanceof Error ? err.message : '无法应用矢量样式。');
      } finally {
        setBusy(false);
      }
      return;
    }

    if (isMultiband) {
      if (rgbPreset === 'rgb' && new Set(rgb).size !== 3) {
        setError('请选择三个不同的波段。');
        return;
      }
      setBusy(true);
      onPrepare();
      try {
        onApply(await request<LayerTile>(endpoint, {
          mode: rgbPreset,
          bands: rgbPreset === 'rgb' ? rgb : [],
        }));
      } catch (err) {
        onPrepare(true);
        setError(err instanceof Error ? err.message : '无法应用波段映射。');
      } finally {
        setBusy(false);
      }
      return;
    }

    // Single-band raster
    if (rasterTab === 'unique') {
      setBusy(true);
      onPrepare();
      try {
        onApply(await request<LayerTile>(endpoint, {
          mode: uniqueMode,
          sampling_bounds: samplingBounds,
          ...(hiddenValues.length ? {hidden_values: hiddenValues} : {}),
          ...(Object.keys(customColors).length ? {custom_colors: customColors} : {}),
        }));
      } catch (err) {
        onPrepare(true);
        setError(err instanceof Error ? err.message : '无法应用唯一值样式。');
      } finally {
        setBusy(false);
      }
      return;
    }

    // Continuous stretch
    const useCustomRange = stretch === 'custom' && Boolean(minimum.trim() || maximum.trim());
    const low = Number(minimum), high = Number(maximum);
    if (useCustomRange && (!minimum.trim() || !maximum.trim() || !Number.isFinite(low) || !Number.isFinite(high) || low >= high)) {
      setError('请输入有效范围，最小值须小于最大值。');
      return;
    }
    setBusy(true);
    onPrepare();
    try {
      const targetMode = rampMode;
      onApply(await request<LayerTile>(endpoint, {
        mode: targetMode,
          sampling_bounds: samplingBounds,
        bands: targetMode === 'original' ? [] : [band || info?.bands[0] || 'band'],
        reverse,
        stretch,
        ...(useCustomRange ? {minimum: low, maximum: high} : {}),
      }));
    } catch (err) {
      onPrepare(true);
      setError(err instanceof Error ? err.message : '无法应用显示样式。');
    } finally {
      setBusy(false);
    }
  }

  const modalTitle = isVector ? '矢量样式' : isMultiband ? '影像波段' : '栅格样式';

  return (
    <CenteredModal
      open
      onClose={close}
      title={modalTitle}
      subtitle={layer.title}
      width={360}
      backdrop="none"
      draggable
    >
      <form className="symbology-form" onSubmit={event => void submit(event)}>
        {!info && !error && <p className="small muted" role="status">正在读取图层样式配置…</p>}

        {/* === 4.1 VECTOR SYMBOLOGY === */}
        {info && isVector && (
          <fieldset disabled={busy} className="symbology-fields">
            {/* Top 72px live symbol preview */}
            <div className="vector-preview-box" aria-label="矢量样式实时预览">
              <svg viewBox="0 0 240 72" width="240" height="72" aria-hidden="true">
                {geomType === 'polygon' && (
                  <polygon
                    points="56,14 176,12 194,54 78,60 44,38"
                    fill={fillEnabled ? fillColor : 'none'}
                    fillOpacity={fillEnabled ? fillOpacity : 0}
                    stroke={strokeEnabled ? strokeColor : 'none'}
                    strokeOpacity={strokeEnabled ? strokeOpacity : 0}
                    strokeWidth={strokeEnabled ? strokeWidth : 0}
                    strokeDasharray={lineType === 'dashed' ? '6 4' : undefined}
                    strokeLinejoin="round"
                  />
                )}
                {geomType === 'polyline' && (
                  <polyline
                    points="32,52 84,22 146,48 208,18"
                    fill="none"
                    stroke={strokeEnabled ? strokeColor : 'none'}
                    strokeOpacity={strokeEnabled ? strokeOpacity : 0}
                    strokeWidth={strokeEnabled ? strokeWidth : 0}
                    strokeDasharray={lineType === 'dashed' ? '7 4' : undefined}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                )}
                {geomType === 'point' && (
                  <circle
                    cx="120"
                    cy="36"
                    r={Math.min(18, Math.max(4, pointSize * 1.4))}
                    fill={fillEnabled ? fillColor : 'none'}
                    fillOpacity={fillEnabled ? fillOpacity : 0}
                    stroke={strokeEnabled ? strokeColor : 'none'}
                    strokeOpacity={strokeEnabled ? strokeOpacity : 0}
                    strokeWidth={strokeEnabled ? strokeWidth : 0}
                  />
                )}
              </svg>
              {isMixedVector && (
                <div className="vector-geom-switch" role="group" aria-label="几何预览类型">
                  {([['polygon', '面'], ['polyline', '线'], ['point', '点']] as const).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      aria-pressed={geomType === key}
                      onClick={() => setGeomType(key)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              )}
            </div>

            {/* 4 Adaptive Quick Presets */}
            <div className="symbology-presets">
              {geomType === 'polygon' && (
                <>
                  <button type="button" onClick={() => applyVectorPreset('soft')}>柔光填充</button>
                  <button type="button" onClick={() => applyVectorPreset('outline')}>仅描边</button>
                  <button type="button" onClick={() => applyVectorPreset('dashed')}>虚线边界</button>
                  <button type="button" onClick={() => applyVectorPreset('highlight')}>高亮区域</button>
                </>
              )}
              {geomType === 'polyline' && (
                <>
                  <button type="button" onClick={() => applyVectorPreset('standard')}>标准实线</button>
                  <button type="button" onClick={() => applyVectorPreset('bold')}>强调粗线</button>
                  <button type="button" onClick={() => applyVectorPreset('dashed')}>虚线路径</button>
                  <button type="button" onClick={() => applyVectorPreset('subtle')}>柔和辅助线</button>
                </>
              )}
              {geomType === 'point' && (
                <>
                  <button type="button" onClick={() => applyVectorPreset('outlined')}>描边圆点</button>
                  <button type="button" onClick={() => applyVectorPreset('solid')}>纯色实心点</button>
                  <button type="button" onClick={() => applyVectorPreset('ring')}>空心圆环</button>
                  <button type="button" onClick={() => applyVectorPreset('anchor')}>高亮锚点</button>
                </>
              )}
            </div>

            {/* Fill section (Polygon & Point) */}
            {geomType !== 'polyline' && (
              <div className="symbology-section">
                <div className="symbology-label-row">
                  <span className="symbology-label">{geomType === 'point' ? '点填充' : '填充'}</span>
                  <label className="symbology-toggle">
                    <input type="checkbox" checked={fillEnabled} onChange={e => setFillEnabled(e.target.checked)} />
                    <span>{fillEnabled ? '开启' : '无填充'}</span>
                  </label>
                </div>
                {fillEnabled && (
                  <>
                    <div className="symbology-control-row">
                      <span className="small muted">颜色</span>
                      <ColorPopover
                        value={fillColor}
                        onChange={setFillColor}
                        allowNone
                        isNone={!fillEnabled}
                        onSelectNone={() => setFillEnabled(false)}
                        ariaLabel="选择填充颜色"
                      />
                    </div>
                    {geomType === 'point' && (
                      <div className="symbology-slider-row">
                        <span className="small muted">半径</span>
                        <input type="range" min={3} max={12} step={1} value={pointSize} onChange={e => setPointSize(Number(e.target.value))} />
                        <span className="symbology-val">{pointSize} px</span>
                      </div>
                    )}
                    <div className="symbology-slider-row">
                      <span className="small muted">不透明度</span>
                      <input type="range" min={0} max={1} step={0.05} value={fillOpacity} onChange={e => setFillOpacity(Number(e.target.value))} />
                      <span className="symbology-val">{Math.round(fillOpacity * 100)}%</span>
                    </div>
                  </>
                )}
              </div>
            )}

            {/* Stroke / Line section */}
            <div className="symbology-section">
              <div className="symbology-label-row">
                <span className="symbology-label">{geomType === 'polyline' ? '线条' : geomType === 'point' ? '外轮廓' : '描边'}</span>
                {geomType !== 'polyline' && (
                  <label className="symbology-toggle">
                    <input type="checkbox" checked={strokeEnabled} onChange={e => setStrokeEnabled(e.target.checked)} />
                    <span>{strokeEnabled ? '开启' : '关闭'}</span>
                  </label>
                )}
              </div>
              {(geomType === 'polyline' || strokeEnabled) && (
                <>
                  <div className="symbology-control-row">
                    <span className="small muted">颜色</span>
                    <ColorPopover value={strokeColor} onChange={setStrokeColor} ariaLabel="选择描边颜色" />
                  </div>
                  <div className="symbology-slider-row">
                    <span className="small muted">线宽</span>
                    <input
                      type="range"
                      min={geomType === 'polyline' ? 1 : 0.5}
                      max={geomType === 'polyline' ? 6 : geomType === 'point' ? 3 : 4}
                      step={0.5}
                      value={strokeWidth}
                      onChange={e => setStrokeWidth(Number(e.target.value))}
                    />
                    <span className="symbology-val">{strokeWidth.toFixed(1)} px</span>
                  </div>
                  {geomType !== 'point' && (
                    <div className="symbology-control-row">
                      <span className="small muted">线型</span>
                      <div className="segmented symbology-line-type">
                        <button type="button" aria-pressed={lineType === 'solid'} onClick={() => setLineType('solid')}>实线</button>
                        <button type="button" aria-pressed={lineType === 'dashed'} onClick={() => setLineType('dashed')}>虚线</button>
                      </div>
                    </div>
                  )}
                  <div className="symbology-slider-row">
                    <span className="small muted">不透明度</span>
                    <input type="range" min={0} max={1} step={0.05} value={strokeOpacity} onChange={e => setStrokeOpacity(Number(e.target.value))} />
                    <span className="symbology-val">{Math.round(strokeOpacity * 100)}%</span>
                  </div>
                </>
              )}
            </div>
          </fieldset>
        )}

        {/* === 4.2.1 SINGLE-BAND RASTER SYMBOLOGY === */}
        {info && !isVector && !isMultiband && (
          <fieldset disabled={busy} className="symbology-fields">
            {!info.classes.length && <label className="small">
              <input type="checkbox" checked={Boolean(samplingBounds)} onChange={event => {
                const bounds = event.target.checked ? getViewport() : null;
                if (event.target.checked && !bounds) {setError('请等待地图加载完成。'); return;}
                setDiscoveredClasses([]);
                setSampled(false);
                setSamplingBounds(bounds);
              }} /> 使用当前地图视野估算显示范围和类别
            </label>}
            <div className="segmented symbology-mode-tabs" role="tablist" aria-label="单波段渲染模式">
              <button type="button" role="tab" aria-pressed={rasterTab === 'continuous'} onClick={() => setRasterTab('continuous')}>连续拉伸</button>
              <button type="button" role="tab" aria-pressed={rasterTab === 'unique'} onClick={() => setRasterTab('unique')}>唯一值分类</button>
            </div>

            {rasterTab === 'continuous' ? (
              <>
                <div className="ramp-preview-block">
                  <div className="ramp-preview-bar" style={{background: rampPreviewBg}} />
                  <div className="ramp-preview-ticks">
                    <span>{formatTick(previewMin)}</span>
                    <span>{formatTick(previewMid)}</span>
                    <span>{formatTick(previewMax)}</span>
                  </div>
                </div>

                <div className="symbology-field">
                  <span className="symbology-label">波段</span>
                  <CustomSelect ariaLabel="选择波段" value={band} options={bandOptions} onChange={setBand} />
                </div>

                <div className="symbology-field">
                  <span className="symbology-label">色带方案</span>
                  <ColorRampPopover
                    value={rampMode}
                    availableModes={availableContinuousModes}
                    reverse={reverse}
                    onChange={setRampMode}
                    onToggleReverse={() => setReverse(v => !v)}
                  />
                </div>

                <div className="symbology-field">
                  <span className="symbology-label">数值拉伸</span>
                  <div className="symbology-presets">
                    {([['auto', '自动'], ['p2_98', '2%–98%'], ['original', '原始范围'], ['custom', '自定义']] as const).map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        aria-pressed={stretch === key}
                        onClick={() => {
                          setStretch(key);
                          if (key !== 'custom') {setMinimum(''); setMaximum('');}
                        }}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                  <div className="symbology-range-grid">
                    <label className="symbology-field">
                      <span className="small muted">最小值</span>
                      <input
                        type="number"
                        step="any"
                        value={minimum}
                        placeholder="自动"
                        onChange={e => {setStretch('custom'); setMinimum(e.target.value);}}
                      />
                    </label>
                    <label className="symbology-field">
                      <span className="small muted">最大值</span>
                      <input
                        type="number"
                        step="any"
                        value={maximum}
                        placeholder="自动"
                        onChange={e => {setStretch('custom'); setMaximum(e.target.value);}}
                      />
                    </label>
                  </div>
                </div>
              </>
            ) : (
              <>
                <div className="symbology-field">
                  <span className="symbology-label">配色预设</span>
                  <CustomSelect
                    ariaLabel="唯一值配色预设"
                    value={uniqueMode}
                    options={UNIQUE_PALETTE_OPTIONS}
                    onChange={setUniqueMode}
                  />
                </div>
                <div className="symbology-field">
                  <div className="symbology-label-row">
                    <span className="symbology-label">类别列表（可隐藏背景值或改色）</span>
                    {discovering && <span className="small muted">采样中…</span>}
                  </div>
                  {sampled && <p className="small muted">类别来自降采样，可能遗漏稀有类别。其他有效值以灰色显示。</p>}
                  {discoverError && <p className="small muted">{discoverError}</p>}
                  {activeClasses.length > 0 ? (
                    <div className="symbology-class-list">
                      {activeClasses.map((item, idx) => {
                        const visible = !hiddenValues.includes(item.value);
                        const resolvedColor = customColors[String(item.value)] ??
                          (uniqueMode === 'brand' ? NADIR_BRAND_PRIMARIES[idx % NADIR_BRAND_PRIMARIES.length] : item.color);
                        return (
                          <div key={item.value} className={`symbology-class-row ${visible ? '' : 'is-hidden'}`}>
                            <input
                              type="checkbox"
                              checked={visible}
                              aria-label={`显示类别 ${item.label}`}
                              onChange={() => setHiddenValues(prev => prev.includes(item.value) ? prev.filter(v => v !== item.value) : [...prev, item.value])}
                            />
                            <ColorPopover
                              value={resolvedColor}
                              swatchOnly
                              ariaLabel={`修改类别 ${item.label} 颜色`}
                              onChange={hex => setCustomColors(prev => ({...prev, [String(item.value)]: hex}))}
                            />
                            <span title={item.label}>{item.label}</span>
                          </div>
                        );
                      })}
                    </div>
                  ) : !discovering ? (
                    <p className="small muted">应用时将按整数编码自动读取唯一值并生成图例。</p>
                  ) : null}
                </div>
              </>
            )}
          </fieldset>
        )}

        {/* === 4.2.2 MULTI-BAND RGB SYMBOLOGY === */}
        {info && isMultiband && (
          <fieldset disabled={busy} className="symbology-fields">
            <div className="symbology-presets">
              <button type="button" aria-pressed={rgbPreset === 'original'} onClick={() => setRgbPreset('original')}>原始显示</button>
              {info.presets.true_color && (
                <button
                  type="button"
                  aria-pressed={rgbPreset === 'true_color'}
                  onClick={() => {setRgbPreset('true_color'); setRgb(info.presets.true_color!);}}
                >
                  真彩色
                </button>
              )}
              {info.presets.false_color && (
                <button
                  type="button"
                  aria-pressed={rgbPreset === 'false_color'}
                  onClick={() => {setRgbPreset('false_color'); setRgb(info.presets.false_color!);}}
                >
                  假彩色
                </button>
              )}
            </div>
            <div className="symbology-rgb-grid">
              {([['R（红）', '#E64848'], ['G（绿）', '#1E9E63'], ['B（蓝）', '#2563EB']] as const).map(([label, dot], index) => (
                <div className="symbology-rgb-row" key={label}>
                  <span className="symbology-rgb-label"><i style={{background: dot}} aria-hidden="true" />{label}</span>
                  <CustomSelect
                    ariaLabel={`选择${label}波段`}
                    value={rgb[index] ?? ''}
                    options={bandOptions}
                    onChange={value => {
                      setRgbPreset('rgb');
                      setRgb(old => old.map((item, slot) => slot === index ? value : item));
                    }}
                  />
                </div>
              ))}
            </div>
          </fieldset>
        )}

        {/* Real-time Opacity Slider */}
        <div className="symbology-section symbology-opacity">
          <div className="symbology-slider-row">
            <span className="symbology-label">不透明度</span>
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={opacity}
              aria-label="图层不透明度"
              onChange={e => onOpacity(Number(e.target.value))}
            />
            <span className="symbology-val">{Math.round(opacity * 100)}%</span>
          </div>
        </div>

        {error && (
          <p className="error small" role="alert">
            {error}{' '}
            {!info && <button type="button" onClick={() => {setError(''); setRetry(v => v + 1);}}>重试</button>}
          </p>
        )}

        <div className="symbology-footer">
          <button type="button" className="symbology-reset-btn" onClick={handleReset} disabled={busy}>重置</button>
          <div className="symbology-footer-right">
            <button type="button" onClick={close}>关闭</button>
            {info && (
              <button className="primary" type="submit" disabled={busy}>
                {busy ? '应用中…' : '应用样式'}
              </button>
            )}
          </div>
        </div>
      </form>
    </CenteredModal>
  );
}
