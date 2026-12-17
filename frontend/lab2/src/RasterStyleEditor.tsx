import {useEffect, useState, type FormEvent} from 'react';
import {api, type LayerTile, type MapLayer, type RasterStyleProfile, type Snapshot, type StyleMode} from './api';
import {IconButton} from './Icon';

const styleLabels: Record<StyleMode, string> = {
  original: '原始显示', gray: '灰度', terrain: '地形色带', sequential: '顺序色带', heat: '热力色带',
  classes: '唯一值', contrast: '唯一值 · 高对比', true_color: '真彩色', false_color: '近红外伪彩色', rgb: '自选 RGB',
};
const isSingleBand = (mode: StyleMode) => ['gray', 'terrain', 'sequential', 'heat'].includes(mode);

export function isImageryLayer(layer: MapLayer) {
  if (layer.metadata?.categorical || layer.display?.mode === 'classes' || layer.display?.mode === 'contrast') return false;
  return [layer.display?.visualization.bands, layer.metadata?.visualization?.bands,
    layer.metadata?.bands].some(bands => (bands?.length ?? 0) >= 3);
}

function availableModes(info: RasterStyleProfile): StyleMode[] {
  if (info.kind === 'categorical') return ['classes', 'contrast'];
  if (info.kind === 'imagery') return ['original', ...(info.presets.true_color ? ['true_color'] as const : []),
    ...(info.presets.false_color ? ['false_color'] as const : []), 'rgb'];
  if (info.terrain.length) return ['original', 'terrain', 'gray', 'sequential'];
  return ['original', 'gray', 'sequential', 'heat',
    ...(info.discoverClasses ? ['classes', 'contrast'] as const : [])];
}

export function RasterStyleEditor({layer, request, profiles, onPrepare, onApply, close}: {
  layer: MapLayer; request: typeof api; profiles: Map<string, Snapshot<RasterStyleProfile>>;
  onPrepare: (failed?: boolean) => void;
  onApply: (response: LayerTile) => void; close: () => void;
}) {
  const endpoint = layer.styleUrl!;
  const cache = profiles.get(endpoint);
  const known = cache && cache.until > Date.now() ? cache.value : undefined;
  const [info, setInfo] = useState(known);
  const [choice, setMode] = useState<StyleMode>(layer.display?.mode ?? 'original');
  const [band, setBand] = useState(layer.display?.visualization.bands?.[0] ?? known?.bands[0] ?? layer.metadata?.bands?.[0] ?? '');
  const [rgb, setRgb] = useState<string[]>(layer.display?.visualization.bands?.slice(0, 3) ??
    known?.presets.true_color ?? known?.bands.slice(0, 3) ?? []);
  const [minimum, setMinimum] = useState(layer.display?.range?.[0]?.toString() ?? '');
  const [maximum, setMaximum] = useState(layer.display?.range?.[1]?.toString() ?? '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    if (known) return;
    const controller = new AbortController();
    request<RasterStyleProfile>(endpoint, undefined, controller.signal).then(profile => {
      if (controller.signal.aborted) return;
      profiles.set(endpoint, {value: profile, until: Date.now() + 120_000});
      if (profiles.size > 64) profiles.delete(profiles.keys().next().value!);
      setInfo(profile);
      setBand(old => profile.bands.includes(old) ? old : profile.bands[0] ?? '');
      setRgb(old => old.length === 3 && old.every(value => profile.bands.includes(value)) ? old :
        profile.presets.true_color ?? profile.bands.slice(0, 3));
    }).catch(error => {if (!controller.signal.aborted) setError(error.message);});
    return () => controller.abort();
  }, [endpoint, retry]);

  const modes = info ? availableModes(info) : [];
  const mode = modes.includes(choice) ? choice : modes[0] ?? 'original';
  const imagery = info ? info.kind === 'imagery' : isImageryLayer(layer);
  const rangeAllowed = isSingleBand(mode) || mode === 'rgb' || mode === 'true_color' || mode === 'false_color';

  async function submit(event: FormEvent) {
    event.preventDefault();
    const range = rangeAllowed && Boolean(minimum.trim() || maximum.trim());
    const low = Number(minimum), high = Number(maximum);
    if (range && (!minimum.trim() || !maximum.trim() || !Number.isFinite(low) || !Number.isFinite(high) || low >= high)) {
      setError('请输入有效范围，最小值须小于最大值。');
      return;
    }
    if (mode === 'rgb' && new Set(rgb).size !== 3) {
      setError('请选择三个不同波段。');
      return;
    }
    setBusy(true);
    setError('');
    onPrepare();
    try {
      onApply(await request<LayerTile>(endpoint, {mode,
        bands: mode === 'rgb' ? rgb : isSingleBand(mode) ? [band] : [],
        ...(range && rangeAllowed ? {minimum: low, maximum: high} : {})}));
    } catch (error) {
      onPrepare(true);
      setError(error instanceof Error ? error.message : '无法应用显示样式。');
    }
    finally {setBusy(false);}
  }

  return <form className="raster-style" aria-label={`${imagery ? '波段显示' : '样式'} · ${layer.title}`} onSubmit={event => void submit(event)}>
    <header><strong>{imagery ? '影像波段' : '栅格样式'}</strong><IconButton name="close" label="关闭样式" onClick={close} /></header>
    {!info && !error && <p className="small muted" role="status">正在读取可用样式…</p>}
    {info && <fieldset disabled={busy}>
      <label>{imagery ? '波段组合' : '显示方式'}<select value={mode} onChange={event => {
        const value = event.target.value as StyleMode;
        if (value === 'terrain' && !info.terrain.includes(band)) setBand(info.terrain[0]);
        setMode(value); setMinimum(''); setMaximum(''); setError('');
      }}>{modes.map(value => <option key={value} value={value}>{styleLabels[value]}</option>)}</select></label>
      {info.discoverClasses && (mode === 'classes' || mode === 'contrast') &&
        <p className="small muted">读取整数编码，图例按实际值显示。</p>}
      {isSingleBand(mode) && <label>波段<select value={band} onChange={event => setBand(event.target.value)}>
        {(mode === 'terrain' ? info.terrain : info.bands).map(value => <option key={value}>{value}</option>)}
      </select></label>}
      {mode === 'rgb' && <div className="style-rgb">{['红', '绿', '蓝'].map((color, index) =>
        <label key={color}>{color}<select value={rgb[index]} onChange={event =>
          setRgb(old => old.map((value, slot) => slot === index ? event.target.value : value))}>
          {info.bands.map(value => <option key={value}>{value}</option>)}</select></label>)}</div>}
      {rangeAllowed && <div className="style-range">
        <label>最小值<input type="number" step="any" value={minimum} onChange={event => setMinimum(event.target.value)} placeholder="自动" /></label>
        <label>最大值<input type="number" step="any" value={maximum} onChange={event => setMaximum(event.target.value)} placeholder="自动" /></label>
      </div>}
      <button className="primary" type="submit">{busy ? '应用中…' : imagery ? '应用波段' : '应用样式'}</button>
    </fieldset>}
    {error && <p className="error small" role="alert">{error}
      {!info && <button type="button" onClick={() => {setError(''); setRetry(value => value + 1);}}>重试</button>}
    </p>}
  </form>;
}
