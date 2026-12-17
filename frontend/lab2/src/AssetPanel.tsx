import {useEffect, useRef, useState} from 'react';
import {IconButton} from './Icon';
import {copy} from './copy';
import {PanelResize} from './PanelResize';
import {RasterStyleEditor, isImageryLayer} from './RasterStyleEditor';
import {api, ApiError, workspace, type Asset, type AssetDetail, type CatalogItem, type DrawingFeature, type DrawingLayer,
  type LayerTile, type MapLayer, type ProjectPage, type RasterStyleProfile, type Snapshot} from './api';

import {drawingColor, drawingCounts, shapeNames} from './drawings';

export const kindLabels = {raster: '影像', collection: '影像集', vector: '矢量', points: '点集', region: '研究区', table: '统计表', chart: '图表', folder: '目录'};
const originLabels = {project: '我的 GEE', shared: '共享来源', catalog: '公开数据', agent: copy.run.artifact, drawn: '地图绘制'};
const assetKind = (asset: Asset) => asset.geometry?.type === 'point' ? '点' : kindLabels[asset.kind];
const sourceLabel = (asset: Asset) => `${assetKind(asset)} · ${originLabels[asset.origin]}`;
const symbols = {raster: '▧', collection: '▤', vector: '◇', points: '⠿', region: '▱', table: '▦', chart: '▥', folder: '▸'};

interface Props {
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
  onLayerPreparation: (layer: MapLayer, failed?: boolean) => void;
  onToggleLayer: (id: string) => void;
  onRemoveLayer: (id: string) => void;
  onWidth: (width: number) => void;
  onResize: () => void;
  close: () => void;
}

export function AssetPanel(props: Props) {
  const {section, onSection: setSection, request} = props;
  const [renameDrawing, setRenameDrawing] = useState('');
  const [styleLayer, setStyleLayer] = useState('');
  const [expandedLayer, setExpandedLayer] = useState(props.selectedLayer);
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
  const [menu, setMenu] = useState('');
  const [rename, setRename] = useState('');
  const [notice, setNotice] = useState('');
  const selected = props.selected;

  useEffect(() => {setExpandedLayer(props.selectedLayer);}, [props.selectedLayer]);

  function toggleLayerPreview(id: string) {
    props.onLayer(id);
    setExpandedLayer(expandedLayer === id ? '' : id);
    if (styleLayer === id) setStyleLayer('');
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

  useEffect(() => {setMenu(''); setRenaming(''); setNotice('');}, [section, source]);

  const toggleMenu = (id: string) => setMenu(old => old === id ? '' : id);

  function edit(asset: Asset, patch: {title?: string; saved?: boolean}, message: string) {
    void props.onEdit(asset, patch).then(() => {setNotice(message); setRenaming('');}).catch(e => setNotice(e.message));
  }

  function copyReference(value: string) {
    void navigator.clipboard.writeText(value).then(() => setNotice('引用已复制')).catch(() => setNotice(value));
  }

  const filter = (title: string, reference?: string | null) => `${title} ${reference ?? ''}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());
  const matches = props.assets.filter(asset => filter(asset.title, asset.gee_id) && (!kind || asset.kind === kind) && (!origin || asset.origin === origin));
  const remote = source === 'catalog' ? catalog ?? [] : project?.items.filter(item => filter(item.title, item.gee_id)) ?? [];
  const loadingRemote = source === 'catalog' ? !catalog && !catalogError : remoteLoading;
  const errorRemote = source === 'catalog' ? catalogError : remoteError;

  return <aside className="asset-pane surface" aria-label="资产与图层">
    <PanelResize side="left" onWidth={props.onWidth} onFinish={props.onResize} />
    <header className="pane-head"><div className="switch"><button aria-pressed={section === 'assets'} onClick={() => setSection('assets')}>资产</button>
      <button aria-pressed={section === 'layers'} onClick={() => setSection('layers')}>图层 <span className="count">{props.layers.length + props.drawings.length}</span></button></div>
      <button className="icon" aria-label="收起资产面板" onClick={props.close}>‹</button></header>
    {section === 'layers' ? <div className="pane-scroll pad">
      <section className="layer-group">
        <div className="layer-heading"><h3>绘图</h3><button className="text-action" onClick={props.onNewDrawing}>＋ 新建绘图层</button></div>
        {props.drawings.map(layer => <section key={layer.id}>
          <div className={`layer-row drawing-label ${props.selectedLayer === layer.id ? 'selected' : ''}`}>
            <input type="checkbox" aria-label={`显示 ${layer.title}`} checked={layer.visible} onChange={() => props.onDrawingChange(layer.id, {visible: !layer.visible})} />
            <i className="layer-dot" style={{background: drawingColor(layer.colorIndex)}} />
            <button type="button" className="plain grow layer-title" aria-expanded={expandedLayer === layer.id}
              onClick={() => toggleLayerPreview(layer.id)}>
              <strong>{layer.title}</strong><small>{drawingCounts(layer) || '空图层'}{props.target === layer.id && ' · 绘制目标'}</small>
            </button>
            <IconButton name="fit" label={`缩放至图层 · ${layer.title}`} disabled={!layer.features.length}
              onClick={() => props.onLocateDrawing(layer)} />
            <IconButton name="edit" label={`重命名 ${layer.title}`} onClick={() => {setRenameDrawing(layer.id); setDrawingName(layer.title);}} />
            <IconButton name={layer.locked ? 'lock' : 'unlock'} label={`${layer.locked ? '解锁' : '锁定'} ${layer.title}`}
              aria-pressed={layer.locked} onClick={() => props.onDrawingChange(layer.id, {locked: !layer.locked})} />
            <IconButton name="more" label={`${layer.title} 更多操作`} aria-expanded={menu === layer.id} onClick={() => toggleMenu(layer.id)} />
          </div>
          {menu === layer.id && <div className="row-actions actions wrap">
            <button disabled={layer.locked || layer.id === props.target} onClick={() => props.onDrawingTarget(layer)}>绘制到此层</button>
            <button disabled={!layer.features.length} onClick={() => props.onDrawingUse(layer)}>{copy.conversation.attachLayer}</button>
            <button disabled={!layer.features.length} onClick={() => props.onDrawingUse(layer, undefined, true)}>保存为资产</button>
            <button disabled={layer.locked} onClick={() => props.onRemoveDrawing(layer)}>删除草图图层</button>
          </div>}
          {renameDrawing === layer.id && <form className="inline-form row-actions" onSubmit={event => {
            event.preventDefault();
            if (drawingName.trim()) {props.onDrawingChange(layer.id, {title: drawingName.trim()}); setRenameDrawing('');}
          }}>
            <input value={drawingName} maxLength={72} aria-label="绘图层名称" onChange={event => setDrawingName(event.target.value)} autoFocus />
            <button>保存</button><IconButton name="close" label="取消重命名" onClick={() => setRenameDrawing('')} />
          </form>}
          {expandedLayer === layer.id && layer.features.length > 0 && <div className="drawing-layer">
            <div className="drawing-content">
              {layer.features.map(item => <div key={item.id}><div className={`drawing-feature ${props.selectedFeature === item.id ? 'selected' : ''}`}>
                <button className="plain grow" aria-label={`定位 ${item.name}`} onClick={() => props.onSelectDrawing(layer, item)}>{item.name}<small>{shapeNames[item.geometry.type]}</small></button>
                <IconButton name="attach" label={copy.conversation.attachItem(item.name)} onClick={() => props.onDrawingUse(layer, item)} />
                <IconButton name="edit" label={`重命名 ${item.name}`} disabled={layer.locked}
                  onClick={() => {setRenameDrawing(item.id); setDrawingName(item.name);}} />
                <IconButton name="trash" label={`删除 ${item.name}`} disabled={layer.locked} onClick={() => props.onRemoveDrawing(layer, item)} />
                {props.selectedFeature === item.id && props.drawings.some(other => other.id !== layer.id && !other.locked) &&
                  <select aria-label={`移动 ${item.name} 到图层`} value="" disabled={layer.locked}
                    onChange={event => props.onDrawingMove(item.id, layer.id, event.target.value)}>
                    <option value="" disabled>移动到…</option>
                    {props.drawings.filter(other => other.id !== layer.id && !other.locked)
                      .map(other => <option value={other.id} key={other.id}>{other.title}</option>)}
                  </select>}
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
        </section>)}
      </section>
      {(['添加到地图的数据', '分析结果'] as const).map((label, group) => {
        const items = [...props.layers].reverse().filter(item => item.id.startsWith('result:') === Boolean(group));
        return items.length > 0 && <section className="layer-group" key={label}>
          <div className="layer-heading"><h3>{label}</h3></div>
          {items.map(layer => {
            const metadata = layer.metadata;
            const visual = layer.display?.visualization ?? metadata?.visualization;
            const legend = layer.display?.legend ?? layer.legend;
            const categorical = layer.display?.mode === 'classes' || layer.display?.mode === 'contrast' ||
              (!layer.display && layer.metadata?.categorical === true);
            const imagery = isImageryLayer(layer);
            const expanded = expandedLayer === layer.id;
            const entries = Object.entries(legend ?? {});
            if (!categorical && entries.every(([name]) => Number.isFinite(Number(name)))) {
              entries.sort(([first], [second]) => Number(first) - Number(second));
            }
            return <div key={layer.id}>
            <div className={`layer-row ${props.selectedLayer === layer.id ? 'selected' : ''}`}>
              <input type="checkbox" aria-label={`显示 ${layer.title}`} checked={layer.visible} onChange={() => props.onToggleLayer(layer.id)} />
              <button type="button" className="plain grow layer-title" aria-expanded={expanded}
                onClick={() => toggleLayerPreview(layer.id)}>{layer.title}</button>
              <IconButton name="fit" label={`缩放至图层 · ${layer.title}`} disabled={!layer.bounds && !layer.asset}
                onClick={() => props.onLocateLayer(layer)} />
              {layer.asset && <IconButton name="attach" label={copy.conversation.attachItem(layer.title)} onClick={() => props.onAttach(layer.asset!)} />}
              {layer.styleUrl && <IconButton name={imagery ? 'bands' : 'style'}
                label={`${imagery ? '波段显示' : '样式'} · ${layer.title}`} aria-expanded={styleLayer === layer.id}
                onClick={() => {props.onLayer(layer.id); setExpandedLayer(layer.id); setStyleLayer(value => value === layer.id ? '' : layer.id);}} />}
              <IconButton name="close" label={`移除图层 ${layer.title}`} onClick={() => props.onRemoveLayer(layer.id)} />
            </div>
            {layer.styleUrl && styleLayer === layer.id && <RasterStyleEditor layer={layer} request={request} profiles={props.styleProfiles}
              onPrepare={failed => props.onLayerPreparation(layer, failed)}
              onApply={response => props.onLayerStyle(layer.id, response)} close={() => setStyleLayer('')} />}
            {expanded && (metadata?.dataset || layer.bounds || layer.geojson) && <dl className="preview-info layer-metadata">
              {metadata?.dataset && <div><dt>数据集</dt><dd>{metadata.dataset}</dd></div>}
              {Boolean(visual?.bands?.length || metadata?.bands?.length) &&
                <div><dt>显示波段</dt><dd>{(visual?.bands ?? metadata?.bands)?.join(' · ')}</dd></div>}
              {!categorical && visual?.min != null && visual?.max != null &&
                <div><dt>拉伸范围</dt><dd>{[visual.min, visual.max]
                  .map(value => [value].flat().map(number => Number(number.toPrecision(4))).join(' / ')).join(' → ')} {layer.display?.unit}</dd></div>}
              {metadata?.periods?.length ? <div><dt>时段</dt><dd>{metadata.periods.join(' · ')}</dd></div> : null}
              {metadata?.processing?.length ? <div><dt>处理</dt><dd>{metadata.processing.join(' · ')}</dd></div> : null}
              {layer.geojson && <div><dt>要素数</dt><dd>{layer.geojson.features.length}</dd></div>}
              {layer.bounds && <div><dt>范围</dt><dd>{layer.bounds.map(value => value.toFixed(4)).join(', ')}</dd></div>}
              {metadata?.event_match && <>
                <div><dt>事件位置</dt><dd>{metadata.event_match.coordinates.map(value => value.toFixed(5)).join(', ')}</dd></div>
                <div><dt>连续观测</dt><dd>{metadata.event_match.observed.join(' · ')}</dd></div>
                <div><dt>{metadata.event_match.metric}</dt><dd>{metadata.event_match.values.map(value => Number(value.toPrecision(5))).join(' · ')} {metadata.event_match.unit}</dd></div>
                <div className="comparison-meta"><dt>对照影像</dt><dd>{metadata.event_match.scene}</dd></div>
                <div><dt>采集时间</dt><dd>{metadata.event_match.acquired}</dd></div>
                <div><dt>搜索范围</dt><dd>{metadata.event_match.scope.name} · {metadata.event_match.scope.from} 至 {metadata.event_match.scope.until_exclusive}（不含）</dd></div>
              </>}
            </dl>}
            {expanded && entries.length > 0 && <details className="layer-legend" open>
              <summary>图例{layer.display?.unit && `（${layer.display.unit}）`}</summary><div>
              {entries.map(([name, color]) => <span key={name}><i style={{background: color}} />{name}</span>)}
            </div></details>}
          </div>;})}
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
        <button className="text-action" onClick={() => setImporting(!importing)} aria-expanded={importing}>＋ 从 Asset ID 添加</button>
        {importing && <form className="inline-form" onSubmit={e => {e.preventDefault(); if (id.trim()) props.onRemote(id.trim());}}>
          <input value={id} onChange={e => setId(e.target.value)} aria-label="GEE Asset ID" placeholder="如 USGS/SRTMGL1_003" />
          <button type="submit" disabled={!id.trim()}>预览</button>
        </form>}
        {source === 'library' && <div className="inline-form filters">
          <select aria-label="按来源筛选" value={origin} onChange={e => setOrigin(e.target.value)}><option value="">所有来源</option>
            {Object.entries(originLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select>
          <select aria-label="按类型筛选" value={kind} onChange={e => setKind(e.target.value)}><option value="">所有类型</option>
            {Object.entries(kindLabels).filter(([key]) => key !== 'folder').map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select>
        </div>}
        {source === 'project' && <div className="actions">
          {project && project.parent !== project.root &&
            <button className="text-action" onClick={() => openFolder(project.parent.slice(0, project.parent.lastIndexOf('/')))}>‹ 上一级</button>}
          <button className="text-action" disabled={remoteLoading} onClick={() => openFolder(folder.current, undefined, true)}>刷新资产</button>
        </div>}
      </div>
      {source === 'project' && project && <div className="asset-location small muted">GEE Cloud Project · {project.root.split('/')[1]}</div>}
      <div className="asset-list">
        {source === 'library' ? <>
          {matches.map(asset => <div key={asset.id}>
            <div className={`asset-row ${selected?.id === asset.id ? 'selected' : ''}`}>
              <button className="asset-entry" onClick={() => props.onSelect(asset)}>
                <span className="asset-symbol" aria-hidden="true">{symbols[asset.kind]}</span>
                <span className="asset-text"><strong>{asset.title}</strong><small>{sourceLabel(asset)}</small></span>
              </button>
              <IconButton name="attach" label={copy.conversation.attachItem(asset.title)} onClick={() => props.onAttach(asset)} />
              <IconButton name="edit" label={`重命名 ${asset.title}`} onClick={() => {setRename(asset.title); setRenaming(asset.id);}} />
              <IconButton name="more" label={`${asset.title} 更多操作`} aria-expanded={menu === asset.id} onClick={() => toggleMenu(asset.id)} />
            </div>
            {menu === asset.id && <div className="row-actions actions wrap">
              <button onClick={() => copyReference(asset.gee_id ?? asset.id)}>复制引用</button>
              {asset.metadata.catalog_url && <a className="button" target="_blank" rel="noreferrer" href={asset.metadata.catalog_url}>官方数据页 ↗</a>}
              <button onClick={() => {
                void props.onEdit(asset, {saved: false}).then(() => {
                  setMenu(''); setNotice('已从工作区移出');
                  if (selected?.id === asset.id) props.onClosePreview();
                }).catch(e => setNotice(e.message));
              }}>移出工作区</button>
            </div>}
            {renaming === asset.id && <form className="inline-form row-actions" onSubmit={event => {
              event.preventDefault(); if (rename.trim()) edit(asset, {title: rename.trim()}, '名称已更新');
            }}>
              <input aria-label="资产名称" value={rename} onChange={event => setRename(event.target.value)} maxLength={120} autoFocus />
              <button>保存</button><IconButton name="close" label="取消重命名" onClick={() => setRenaming('')} />
            </form>}
          </div>)}
          {matches.length === 0 && <p className="small muted asset-empty">{props.assets.length ? '没有匹配结果。' : '从「我的 GEE」或「公开目录」预览并加入数据。'}</p>}
        </> : <>
          {loadingRemote && <p className="small muted asset-empty" role="status">{source === 'catalog' ? '正在查询公开目录…' : '正在读取资产…'}</p>}
          {errorRemote && <p className="small error asset-empty" role="alert">{errorRemote}
            {source === 'catalog' && <button onClick={() => setCatalogRetry(value => value + 1)}>重试</button>}</p>}
          {remote.map(item => <div key={item.gee_id}>
          <div className={`asset-row ${selected?.gee_id === item.gee_id ? 'selected' : ''}`}>
            <button className="asset-entry" onClick={() => item.kind === 'folder' ? openFolder(item.gee_id) : props.onRemote(item.gee_id)}>
              <span className="asset-symbol" aria-hidden="true">{symbols[item.kind]}</span>
              <span className="asset-text"><strong>{item.title}</strong><small>{source === 'catalog' ? item.gee_id : `${kindLabels[item.kind]} · GEE 项目`}</small>
                {source === 'catalog' && item.description && <small title={item.description}>{item.description}</small>}</span>
            </button>
            {item.kind !== 'folder' && <IconButton name="attach" label={copy.conversation.attachItem(item.title)} onClick={() => props.onRemoteAttach(item.gee_id)} />}
            {item.kind !== 'folder' && <IconButton name="more" label={`${item.title} 更多操作`}
              aria-expanded={menu === item.gee_id} onClick={() => toggleMenu(item.gee_id)} />}
          </div>
          {menu === item.gee_id && <div className="row-actions actions wrap">
            <button onClick={() => copyReference(item.gee_id)}>复制引用</button>
            {item.url && <a className="button" href={item.url} target="_blank" rel="noreferrer">官方数据页 ↗</a>}
          </div>}
          </div>)}
          {!loadingRemote && !errorRemote && remote.length === 0 && <p className="small muted asset-empty">
            {source === 'catalog' ? '没有匹配的公开数据。试试数据集 ID 或其他关键词。' : '没有匹配资产。'}</p>}
          {source === 'project' && project?.next && <button className="text-action" disabled={remoteLoading}
            onClick={() => openFolder(folder.current, project.next!)}>加载更多</button>}
        </>}
      </div>
      {notice && <p className="asset-location small muted" role="status">{notice}</p>}
      {(selected || props.loading) && <div className="asset-preview">
        <div className="asset-preview-title"><div>
          {selected && <div className="eyebrow">{sourceLabel(selected)}</div>}
          <h2>{selected?.title ?? '正在读取资产预览…'}</h2>
        </div><IconButton name="close" label="关闭资产预览" onClick={props.onClosePreview} /></div>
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
          {selected.preview_period && <div><dt>预览</dt><dd>{selected.preview_period}</dd></div>}
        </dl>
        <div className="actions wrap">
          {(selected.layer_url || selected.geometry || selected.geojson) && <button onClick={() => props.onAddLayer(selected)}>添加到地图</button>}
          {(selected.bounds || selected.geometry?.type === 'point') && <button onClick={() => props.onFocus(selected)}>定位</button>}
          {selected.table && <button onClick={() => props.onTable(selected)}>{selected.kind === 'chart' ? '打开图表' : '浏览表格／绘图'}</button>}
          <button className="primary" onClick={() => props.onAttach(selected)}>{copy.conversation.attach}</button>
          {!selected.saved && <button onClick={() => edit(selected, {saved: true}, '已加入资产库')}>加入资产库</button>}
        </div>
        </>}
      </div>}
    </>}
  </aside>;
}
