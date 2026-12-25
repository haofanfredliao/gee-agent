import {useEffect, useMemo, useRef, useState, type CSSProperties, type FormEvent, type ReactNode} from 'react';
import type {WorkspaceIdentity} from './Access';
import {AgentPane, busyRun} from './AgentPane';
import {AssetPanel} from './AssetPanel';
import {BrandMark} from './BrandMark';
import {copy} from './copy';
import {Icon, IconButton} from './Icon';
import {LayerProgressPopover, preparation, type LayerProgress} from './LayerProgress';
import {Figure, suggestChart, type PlotView} from './Charts';
import {basemapKey, basemapOptions, preferredBasemap, WorkspaceMap, type BaseMap, type MapMode} from './Map';
import {drawingCounts, drawingId, drawingKey, geoJsonBounds, geometryBounds, readDrawings, shapeNames} from './drawings';
import {api as request, ApiError, scopedUrl, assetUrl, runsUrl, workspace, type Asset, type AssetDetail, type Bbox, type GeometryInput,
        type AnalysisSource, type ComposerReference, type ConversationPage, type ConversationSummary, type DrawingFeature, type DrawingLayer,
        type Inspection, type LayerTile, type MapLayer, type NewAsset, type PlaceChoice, type ProjectPage,
        type RasterStyleProfile, type RunOutput, type RunSummary, type Snapshot, type TaskRun} from './api';

const baseRunKey = 'gee-workbench-active-run';
const getError = (error: unknown) => error instanceof Error ? error.message : '请求没有完成。';
const fromAsset = (asset: Asset): ComposerReference => ({id: asset.id, title: asset.title,
  detail: asset.drawing ? `绘图快照 · ${asset.drawing.revision.slice(0, 8)}` : asset.gee_id ?? '资产', asset});
const sortAssets = (items: Asset[]) => items.sort((a, b) => b.created_at.localeCompare(a.created_at));

function outputRequest(runId: string, output: RunOutput): NewAsset {
  return {ref: output.ref, run_id: output.ref === 'legacy_evi' ? undefined : output.source_run_id ?? runId,
    output_id: output.output_id ?? undefined, save: false};
}

function drawingRequest(layer: DrawingLayer, feature?: DrawingFeature): NewAsset {
  return {ref: 'drawing', title: `${layer.title} / ${feature?.name ?? '整层'}`, save: false, drawing: {
    layer_id: layer.id, revision: layer.revision, scope: feature ? 'feature' : 'layer', features: feature ? [feature] : layer.features,
  }};
}

function drawingReference(layer: DrawingLayer, feature?: DrawingFeature): ComposerReference {
  return {id: `drawing:${layer.id}:${feature?.id ?? 'all'}`, title: `${layer.title} / ${feature?.name ?? '整层'}`,
    detail: feature ? shapeNames[feature.geometry.type] : drawingCounts(layer),
    drawing: {layerId: layer.id, featureId: feature?.id}};
}

type WorkspaceInfo = {project: string | null; carto_basemap_url: string | null};
type ConversationDraft = {message: string; refs: ComposerReference[]};

function readConversationDraft(key: string): ConversationDraft | null {
  try {return JSON.parse(localStorage.getItem(key) ?? 'null');}
  catch {return null;}
}

export function Workspace({identity, accountMenu}: {identity?: WorkspaceIdentity; accountMenu?: ReactNode}) {
  const id = identity?.id;
  const runKey = id ? `${baseRunKey}:${id}` : baseRunKey;
  const draftKey = `${runKey}:draft`;
  const drawingsKey = id ? `${drawingKey}:${id}` : drawingKey;
  const mapLayersKey = `${runKey}:map-assets`;
  const addedLayers = useRef<Record<string, boolean>>({});
  const [lifetime] = useState(() => new AbortController());
  const projectPages = useRef(new Map<string, Snapshot<ProjectPage>>());
  const styleProfiles = useRef(new Map<string, Snapshot<RasterStyleProfile>>());
  const earlyAssetEdits = useRef<Map<string, Asset> | null>(new Map());
  const previewRequest = useRef<AbortController | null>(null);
  const [runId, setRunId] = useState(() => localStorage.getItem(runKey) ?? '');
  const chatDraftKey = (id: string) => `${draftKey}:${id || 'new'}`;
  const [savedDraft] = useState(() => readConversationDraft(chatDraftKey(runId)) ?? readConversationDraft(draftKey));
  const url = (path: string) => scopedUrl(id, path);
  function api<T>(path: string, body?: unknown, signal?: AbortSignal, method?: string): Promise<T> {
    const activeSignal = signal ? AbortSignal.any([signal, lifetime.signal]) : lifetime.signal;
    return request<T>(url(path), body, activeSignal, method).catch(error => {
      if (!activeSignal.aborted && error instanceof ApiError) identity?.onAuthError(error);
      throw error;
    });
  }
  const [info, setInfo] = useState<WorkspaceInfo>();
  const [assets, setAssets] = useState<Asset[]>([]);
  const [assetOpen, setAssetOpen] = useState(true);
  const [agentOpen, setAgentOpen] = useState(false);
  const [selected, setSelected] = useState<AssetDetail | null>(null);
  const [reading, setReading] = useState(false);
  const [layers, setLayers] = useState<MapLayer[]>([]);
  const latestLayers = useRef(layers);
  latestLayers.current = layers;
  const [loadingLayers, setLoadingLayers] = useState<Map<string, LayerProgress>>(() => new Map());
  const [activeLayer, setActiveLayer] = useState('');
  const [mode, setMode] = useState<MapMode>('navigate');
  const [base, setBase] = useState<BaseMap>(preferredBasemap);
  const [basemapFallback, setBasemapFallback] = useState(false);
  const cartoUnavailable = base === 'light' && info && !info.carto_basemap_url;
  const actualBase = basemapFallback || cartoUnavailable ? 'street' : base;
  const [assetWidth, setAssetWidth] = useState<number>();
  const [agentWidth, setAgentWidth] = useState<number>();
  const [layoutRevision, setLayoutRevision] = useState(0);
  const [mapDropActive, setMapDropActive] = useState(false);
  const mapDragDepth = useRef(0);

  useEffect(() => {
    const clearDrag = () => {
      mapDragDepth.current = 0;
      setMapDropActive(false);
    };
    window.addEventListener('dragend', clearDrag);
    window.addEventListener('drop', clearDrag);
    return () => {
      window.removeEventListener('dragend', clearDrag);
      window.removeEventListener('drop', clearDrag);
    };
  }, []);
  const endResize = () => setLayoutRevision(value => value + 1);
  const [focus, setFocus] = useState<{bounds: Bbox; timestamp: number} | null>(null);
  const [draft, setDraft] = useState<GeometryInput | null>(null);
  const [drawings, setDrawings] = useState(() => readDrawings(drawingsKey));
  const [drawingTarget, setDrawingTarget] = useState('');
  const [selectedFeature, setSelectedFeature] = useState('');
  const [assetSection, setAssetSection] = useState<'assets' | 'layers'>('assets');
  const [evidence, setEvidence] = useState<MapLayer[]>([]);
  const mapLayers = useMemo(() => [...layers, ...evidence], [layers, evidence]);
  const [mapNotice, setMapNotice] = useState('');
  const [analysisNotice, setAnalysisNotice] = useState('');
  const [inspecting, setInspecting] = useState(false);
  const [inspection, setInspection] = useState<Inspection | null>(null);
  const [refs, setRefs] = useState<ComposerReference[]>(savedDraft?.refs ?? []);
  const [history, setHistory] = useState<RunSummary[]>([]);
  const [active, setActive] = useState<TaskRun | null>(null);
  const [ancestors, setAncestors] = useState<TaskRun[]>([]);
  const [exhaustedAnchor, setExhaustedAnchor] = useState('');
  const [historyError, setHistoryError] = useState('');
  const [loadingOlder, setLoadingOlder] = useState(false);
  const olderRequest = useRef<AbortController | null>(null);
  const [message, setMessage] = useState(savedDraft?.message ?? '');
  const [agentError, setAgentError] = useState('');
  const [notice, setNotice] = useState('');
  const [sending, setSending] = useState(false);
  const [now, setNow] = useState(Date.now());
  const [figure, setFigure] = useState<PlotView | null>(null);
  const assetRequest = useRef(0);
  const inspectionRequest = useRef(0);
  const restoreContext = useRef(!savedDraft);
  const noticeTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const submitting = useRef(false);
  const evidenceRequest = useRef(0);
  const viewport = useRef<Bbox | null>(null);
  const publishedRuns = useRef(new Set<string>());
  const current = active?.id === runId ? active : null;
  const working = sending || Boolean(runId && (!current || busyRun(current.status)) && !agentError);
  const oldestTurn = ancestors[0];
  const hasOlder = Boolean(oldestTurn?.parent_run_id && oldestTurn.id !== exhaustedAnchor);

  function toast(text: string) {
    if (lifetime.signal.aborted) return;
    clearTimeout(noticeTimer.current);
    setNotice(text);
    noticeTimer.current = setTimeout(() => setNotice(''), 4200);
  }

  function reportLayer(id: string, progress: LayerProgress | null) {
    setLoadingLayers(old => {
      if (!progress && !old.has(id)) return old;
      const newBatch = progress && !progress.finished && [...old.values()].every(entry => entry.finished);
      const next = newBatch ? new Map<string, LayerProgress>() : new Map(old);
      if (progress) next.set(id, progress);
      else next.delete(id);
      return next;
    });
  }

  useEffect(() => {
    try { localStorage.setItem(drawingsKey, JSON.stringify(drawings)); }
    catch { toast('无法在浏览器保存草图。请将所需图层保存为资产。'); }
  }, [drawings]);

  useEffect(() => {
    if (runId && restoreContext.current) return;
    try {
      localStorage.setItem(chatDraftKey(runId), JSON.stringify({message, refs}));
      localStorage.removeItem(draftKey);
    }
    catch { /* Quota errors leave the current draft in memory. */ }
  }, [draftKey, runId, message, refs]);

  useEffect(() => {
    api<WorkspaceInfo>(`${workspace}/workspace`).then(setInfo).catch(e => {
      setInfo({project: identity?.project ?? null, carto_basemap_url: null});
      toast(getError(e));
    });
    api<Asset[]>(`${workspace}/assets`).then(items => {
      if (lifetime.signal.aborted) return;
      const assetsById = new Map(items.map(asset => [asset.id, asset]));
      earlyAssetEdits.current?.forEach(asset => assetsById.set(asset.id, asset));
      setAssets(sortAssets([...assetsById.values()].filter(asset => asset.saved)));
    }).catch(e => toast(getError(e))).finally(() => {earlyAssetEdits.current = null;});
    api<RunSummary[]>(runsUrl).then(setHistory).catch(e => setAgentError(getError(e)));
    const controller = new AbortController();
    try {addedLayers.current = JSON.parse(localStorage.getItem(mapLayersKey) ?? '{}') ?? {};}
    catch { /* Start with an empty map when browser storage is unavailable. */ }
    async function restoreLayers() {
      const ids = Object.keys(addedLayers.current).sort((a, b) => +addedLayers.current[b] - +addedLayers.current[a]);
      for (let start = 0; start < ids.length && !controller.signal.aborted; start += 3) {
        await Promise.allSettled(ids.slice(start, start + 3).map(async assetId => {
          try {
            const asset = await api<AssetDetail>(`${assetUrl(assetId)}?map_only=true`, undefined, controller.signal);
            if (addedLayers.current[assetId]) reportLayer(assetId, preparation(asset.title));
            const layer = await loadAssetLayer(asset, controller.signal);
            if (controller.signal.aborted || !(assetId in addedLayers.current)) return;
            if (addedLayers.current[assetId] && !layer.tile) reportLayer(assetId, preparation(asset.title, 'complete'));
            setLayers(old => old.some(item => item.id === assetId) ? old : [...old, {...layer, visible: addedLayers.current[assetId]}]);
          } catch (error) {
            if (!controller.signal.aborted) {reportLayer(assetId, null); toast(getError(error));}
          }
        }));
      }
    }
    void restoreLayers();
    return () => {controller.abort(); lifetime.abort(); clearTimeout(noticeTimer.current);};
  }, []);

  useEffect(() => {
    if (!runId) {
      localStorage.removeItem(runKey);
      return;
    }
    localStorage.setItem(runKey, runId);
    const request = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const value = await api<TaskRun>(`${runsUrl}/${runId}`, undefined, request.signal);
        if (request.signal.aborted) return;
        if (identity && (value.error_code === 'gee_reconnect' || value.error_code === 'gee_auth_required')) {
          identity.onAuthError(new ApiError(value.reply, 401, value.error_code));
        }
        setHistory(old => [value, ...old.filter(item => item.id !== value.id)].sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 20));
        if (restoreContext.current) {
          restoreContext.current = false;
          const linked = await Promise.allSettled((value.asset_ids ?? []).map(id => api<Asset>(`${assetUrl(id)}/reference`, undefined, request.signal)));
          if (!request.signal.aborted) setRefs(old => {
            const restored = linked.flatMap(result => result.status === 'fulfilled' ? [fromAsset(result.value)] : []);
            return [...old, ...restored.filter(item => !old.some(value => value.id === item.id))].slice(0, 10);
          });
        }
        if (request.signal.aborted) return;
        setActive(value);
        if (busyRun(value.status)) timer = setTimeout(poll, 850);
      } catch (e) {
        if (!request.signal.aborted) setAgentError(getError(e));
      }
    }
    void poll();
    return () => {request.abort(); clearTimeout(timer);};
  }, [runId]);

  const choicesKey = current?.geometry_choices?.map(item => item.feature_id).join(',');
  useEffect(() => {
    if (!choicesKey || !current?.geometry_choices) return;
    const request = ++evidenceRequest.current;
    const candidates = current.geometry_choices;
    const ids = [...new Set(candidates.map(item => item.asset_id))];
    void Promise.all(ids.map(id => api<AssetDetail>(assetUrl(id)))).then(values => {
      if (request !== evidenceRequest.current) return;
      setEvidence(values.flatMap(asset => asset.geojson ? [{id: `evidence:${asset.id}`, title: asset.title, visible: true,
        geojson: {type: 'FeatureCollection', features: asset.geojson.features.filter(item =>
          candidates.some(candidate => candidate.asset_id === asset.id && candidate.feature_id === item.id))},
        choices: Object.fromEntries(candidates.filter(item => item.asset_id === asset.id && item.feature_id)
          .map(item => [item.feature_id!, item]))}] : []));
      focusBounds(geometryBounds(values.flatMap(asset => asset.drawing?.features.filter(item =>
        candidates.some(candidate => candidate.asset_id === asset.id && candidate.feature_id === item.id))
        .map(item => item.geometry) ?? [])));
    }).catch(e => toast(getError(e)));
  }, [current?.id, choicesKey]);

  useEffect(() => {
    if (!runId) return;
    const request = new AbortController();
    void api<TaskRun[]>(`${runsUrl}/${runId}/ancestors`, undefined, request.signal).then(items => {
      if (request.signal.aborted) return;
      const chronological = [...items].reverse();
      setAncestors(previous => {
        if (previous.at(-1)?.id !== items[0]?.id) return chronological;
        const fetched = new Set(items.map(item => item.id));
        return [...previous.filter(item => !fetched.has(item.id)), ...chronological];
      });
      setHistoryError('');
    }).catch(error => {
      if (request.signal.aborted) return;
      if (error instanceof ApiError && (error.status === 404 || error.code === 'conversation_deleted')) openThread();
      else setHistoryError(getError(error));
    });
    return () => {
      request.abort();
      olderRequest.current?.abort();
    };
  }, [runId]);

  async function loadOlderTurns() {
    if (!hasOlder || loadingOlder) return;
    const request = new AbortController();
    olderRequest.current = request;
    setLoadingOlder(true);
    setHistoryError('');
    try {
      // The current oldest turn is the anchor. The server returns its preceding turns.
      const anchor = oldestTurn;
      const items = await api<TaskRun[]>(`${runsUrl}/${anchor.id}/ancestors`, undefined, request.signal);
      if (request.signal.aborted) return;
      if (!items.length) setExhaustedAnchor(anchor.id);
      setAncestors(previous => [...items.reverse(), ...previous]);
    } catch (error) {
      if (!request.signal.aborted) setHistoryError(getError(error));
    } finally {
      if (!request.signal.aborted) setLoadingOlder(false);
    }
  }

  useEffect(() => {
    if (!working) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [working]);

  const results = current?.layers;
  useEffect(() => {
    if (!results?.length || !current || busyRun(current.status) || publishedRuns.current.has(current.id)) return;
    const request = new AbortController();
    const run = current;
    const layersToLoad = results;
    const order = new Map(layersToLoad.map((layer, index) => [`result:${layer.url}`, index]));
    const pending = new Set<string>();
    const show = layersToLoad.find(layer => layer.focus || !layers.length && layer.replaces && layer.visible);
    for (const layer of layersToLoad) {
      if (layer.visible === false) continue;
      const id = `result:${layer.url}`;
      pending.add(id);
      reportLayer(id, preparation(layer.title));
    }
    async function load() {
      const loaded = await Promise.allSettled(layersToLoad.map(async layer => {
        const id = `result:${layer.url}`;
        const visible = layer.visible !== false;
        try {
          let entry: MapLayer;
          if (layer.kind === 'points') {
            const geojson = await api<GeoJSON.FeatureCollection>(layer.url, undefined, request.signal);
            entry = {id, title: layer.title, visible, layerKind: 'vector', assetType: 'FeatureCollection',
              sourceAssetId: layer.source_asset_id, geojson, bounds: geoJsonBounds(geojson)};
            if (run.sample_run_id) {
              void api<Asset>(`${workspace}/assets`, {ref: 'run_points', run_id: run.sample_run_id, save: false},
                request.signal).then(asset => setLayers(old => old.map(item => item.id === id ? {...item, asset, sourceAssetId: asset.id} : item)))
                .catch(() => undefined);
            }
          } else {
            const data = await api<LayerTile>(layer.url, undefined, request.signal);
            const resolvedKind = layer.layer_kind ?? data.layer_kind ?? layer.metadata?.layer_kind;
            const resolvedAssetType = layer.asset_type ?? data.asset_type ?? layer.metadata?.asset_type;
            const resolvedGeomType = data.vector_geom_type ?? layer.metadata?.vector_geom_type;
            entry = {id, title: layer.title, visible, layerKind: resolvedKind ?? undefined,
              sourceAssetId: layer.source_asset_id, assetType: resolvedAssetType ?? undefined,
              tile: url(data.tile_url), styleUrl: data.style_url,
              display: data.display, bounds: layer.bounds, legend: layer.legend,
              metadata: resolvedGeomType ? {...layer.metadata, vector_geom_type: resolvedGeomType} : layer.metadata};
            const ref: NewAsset = layer.url.includes('/rasters/')
              ? {ref: 'run_raster', run_id: run.id, output_id: layer.url.split('/').at(-1), save: false}
              : {ref: 'legacy_evi', output_id: run.product_id ?? undefined, save: false};
            void api<Asset>(`${workspace}/assets`, ref, request.signal)
              .then(asset => setLayers(old => old.map(item => item.id === id ? {...item, asset, sourceAssetId: asset.id} : item))).catch(() => undefined);
          }
          if (request.signal.aborted) return;
          pending.delete(id);
          const replaced = layer.replaces ? `result:${layer.replaces}` : '';
          const hidden = latestLayers.current.some(item => item.id === replaced && !item.visible);
          if (hidden) reportLayer(id, null);
          setLayers(old => {
            const existing = old.find(item => item.id === replaced);
            if (existing) return old.map(item => item === existing ? {...entry, visible: item.visible} : item);
            const next = old.filter(item => item.id !== id);
            const insert = next.findIndex(item => (order.get(item.id) ?? -1) > order.get(id)!);
            next.splice(insert < 0 ? next.length : insert, 0, entry);
            return next;
          });
          if (visible && !hidden && !entry.tile) reportLayer(id, preparation(layer.title, 'complete'));
          if (layer === show) {
            setActiveLayer(id);
            setSelectedFeature('');
            setAssetSection('layers');
            focusBounds(layer.bounds);
          } else setActiveLayer(previous => previous === replaced || !previous ? id : previous);
        } catch (error) {
          if (!request.signal.aborted) {
            pending.delete(id);
            if (visible) reportLayer(id, preparation(layer.title, 'failed'));
          }
          throw error;
        }
      }));
      if (request.signal.aborted) return;
      if (loaded.some(result => result.status === 'fulfilled')) publishedRuns.current.add(run.id);
      if (loaded.some(result => result.status === 'rejected')) setMapNotice('部分图层未加载。可以从运行详情重新打开。');
    }
    void load();
    return () => {
      request.abort();
      for (const id of pending) reportLayer(id, null);
    };
  }, [current?.id, current?.status]);

  async function saveAsset(data: NewAsset) {
    const asset = await api<Asset>(`${workspace}/assets`, data);
    if (asset.saved) updateAssetList(asset);
    return asset;
  }

  function updateAssetList(asset: Asset) {
    earlyAssetEdits.current?.set(asset.id, asset);
    setAssets(old => {
      const existing = old.filter(item => item.id !== asset.id);
      return asset.saved ? sortAssets([asset, ...existing]) : existing;
    });
  }

  function closePreview() {
    previewRequest.current?.abort();
    ++assetRequest.current;
    setSelected(null);
    setReading(false);
  }

  function preview(asset: Asset | string) {
    previewRequest.current?.abort();
    const controller = new AbortController();
    previewRequest.current = controller;
    const request = ++assetRequest.current;
    setReading(true);
    setSelected(null);
    setAssetOpen(true);
    setAssetSection('assets');
    const initial = typeof asset === 'string'
      ? api<Asset>(`${workspace}/assets`, {ref: 'gee', gee_id: asset, save: false}, controller.signal) : Promise.resolve(asset);
    void initial.then(value => api<AssetDetail>(assetUrl(value.id), undefined, controller.signal)).then(value => {
      if (assetRequest.current === request) setSelected(value);
    }).catch(e => {
      if (assetRequest.current === request) toast(getError(e));
    }).finally(() => {if (assetRequest.current === request) setReading(false);});
  }

  async function editAsset(asset: Asset, patch: {title?: string; saved?: boolean}) {
    const value = await api<Asset>(assetUrl(asset.id), patch, undefined, 'PATCH');
    updateAssetList(value);
    setSelected(old => old?.id === value.id ? {...old, ...value} : old);
    setRefs(old => old.map(item => item.id === value.id ? fromAsset(value) : item));
    setLayers(old => old.map(item => item.asset?.id === value.id ? {...item, asset: value,
      title: patch.title ? value.title : item.title} : item));
  }

  function attachReference(reference: ComposerReference) {
    setRefs(old => old.some(item => item.id === reference.id) || old.length >= 10 ? old : [...old, reference]);
    if (refs.length >= 10 && !refs.some(item => item.id === reference.id)) toast('本次任务最多引用十份对象。');
    setAgentOpen(true);
  }

  const attach = (asset: Asset) => attachReference(fromAsset(asset));
  function focusBounds(bounds?: Bbox | null) {
    if (bounds) setFocus({bounds, timestamp: Date.now()});
  }

  function locate(asset: AssetDetail) {
    focusBounds(asset.bounds ?? (asset.geometry ? geometryBounds([asset.geometry]) :
      asset.geojson ? geoJsonBounds(asset.geojson) : undefined));
  }

  function locateLayer(layer: MapLayer) {
    if (layer.bounds) {focusBounds(layer.bounds); return;}
    if (!layer.asset) return;
    void api<AssetDetail>(assetUrl(layer.asset.id)).then(asset => {
      if (!asset.bounds && !asset.geometry && !asset.geojson) {toast('这个图层暂无可定位的范围。'); return;}
      locate(asset);
    }).catch(error => toast(getError(error)));
  }

  function selectDrawing(layer: DrawingLayer, feature: DrawingFeature) {
    setSelectedFeature(feature.id);
    setActiveLayer(layer.id);
    setAssetSection('layers');
    setAssetOpen(true);
  }

  function selectMapFeature(layerId: string, featureId: string) {
    const group = drawings.find(item => item.id === layerId);
    const feature = group?.features.find(item => item.id === featureId);
    if (group && feature) selectDrawing(group, feature);
  }

  function showSource(source: AnalysisSource) {
    const request = ++evidenceRequest.current;
    void api<AssetDetail>(assetUrl(source.asset_id)).then(asset => {
      if (request !== evidenceRequest.current) return;
      if (asset.drawing && asset.geojson) {
        const features = asset.geojson.features.filter(item => !source.feature_id || item.id === source.feature_id);
        const matching = asset.drawing.features.filter(item => !source.feature_id || item.id === source.feature_id);
        setEvidence([{id: `evidence:${source.asset_id}`, title: source.title, visible: true,
          geojson: {type: 'FeatureCollection', features}}]);
        focusBounds(geometryBounds(matching.map(item => item.geometry)));
      } else if (asset.table) openTable(asset);
      else if (asset.geometry || asset.geojson || asset.layer_url) addLayer(asset);
      else preview(asset);
    }).catch(e => toast(getError(e)));
  }

  function viewReference(reference: ComposerReference) {
    if (reference.drawing) {
      const group = drawings.find(item => item.id === reference.drawing?.layerId);
      const feature = group?.features.find(item => item.id === reference.drawing?.featureId);
      if (!group) return toast('这个草图图层已移除。');
      setAssetOpen(true);
      setAssetSection('layers');
      setActiveLayer(group.id);
      if (feature) setSelectedFeature(feature.id);
      if (!group.visible) changeDrawing(group.id, {visible: true});
      focusBounds(geometryBounds((feature ? [feature] : group.features).map(item => item.geometry)));
    } else if (reference.asset) showSource({asset_id: reference.asset.id, title: reference.title});
    else if (reference.request) void saveAsset(reference.request).then(asset => showSource({asset_id: asset.id, title: asset.title}))
      .catch(e => toast(getError(e)));
  }

  async function loadAssetLayer(asset: AssetDetail, signal?: AbortSignal): Promise<MapLayer> {
    const value = asset.layer_url ? await api<LayerTile>(asset.layer_url, undefined, signal) : undefined;
    const isVector = asset.kind === 'vector' || asset.kind === 'points' || asset.kind === 'region' || value?.layer_kind === 'vector';
    const layerKind = value?.layer_kind ?? (isVector ? 'vector' : ((asset.bands?.length ?? 0) >= 3 ? 'raster_multiband' : 'raster_singleband'));
    const assetType = value?.asset_type ?? (isVector ? 'FeatureCollection' : asset.kind === 'collection' ? 'ImageCollection' : 'Image');
    const vectorGeomType = value?.vector_geom_type ?? asset.vector_geom_type;
    return {id: asset.id, title: asset.title, visible: true, layerKind, sourceAssetId: asset.id, assetType,
      asset, tile: value?.tile_url ? url(value.tile_url) : undefined,
      styleUrl: value?.style_url, display: value?.display, geojson: asset.geojson, geometry: asset.geometry ?? undefined,
      bounds: asset.bounds ?? (asset.geojson ? geoJsonBounds(asset.geojson) :
        asset.geometry ? geometryBounds([asset.geometry]) : undefined),
      metadata: value?.style_url ? {dataset: asset.gee_id ?? asset.title, bands: isVector ? [] : asset.bands,
        periods: asset.periods, layer_kind: layerKind, asset_type: assetType,
        ...(vectorGeomType ? {vector_geom_type: vectorGeomType} : {})} : undefined};
  }

  function saveLayerPreference(id: string, visible?: boolean) {
    if (visible === undefined) delete addedLayers.current[id];
    else addedLayers.current[id] = visible;
    try {localStorage.setItem(mapLayersKey, JSON.stringify(addedLayers.current));}
    catch { /* Keep the current map available if browser storage is full. */ }
  }

  function addLayer(asset: AssetDetail) {
    reportLayer(asset.id, preparation(asset.title));
    void loadAssetLayer(asset).then(layer => {
      saveLayerPreference(layer.id, true);
      setLayers(old => [...old.filter(item => item.id !== layer.id), layer]);
      setActiveLayer(layer.id);
      setMapNotice('');
      locate(asset);
      if (!layer.tile || layers.some(item => item.id === layer.id && item.visible && item.tile === layer.tile)) {
        reportLayer(layer.id, preparation(layer.title, 'complete'));
      }
    }).catch(e => {reportLayer(asset.id, preparation(asset.title, 'failed')); toast(getError(e));});
  }

  function addDrawing() {
    const id = drawingId();
    const revision = drawingId();
    setDrawings(old => [...old, {id, revision, title: old.length ? `草图 ${old.length + 1}` : '草图',
      colorIndex: old.reduce((next, item) => Math.max(next, item.colorIndex + 1), 0),
      features: [], visible: true, locked: false}]);
    setDrawingTarget(id);
    return id;
  }

  function changeDrawing(id: string, change: Partial<Pick<DrawingLayer, 'title' | 'locked' | 'visible'>>) {
    setDrawings(old => old.map(layer => layer.id === id ? {...layer, ...change,
      revision: change.title && change.title !== layer.title ? drawingId() : layer.revision} : layer));
    if (id === drawingTarget && (change.locked || change.visible === false) && mode in shapeNames) setMode('navigate');
  }

  function mapMode(next: MapMode) {
    ++inspectionRequest.current;
    setInspecting(false);
    if (next in shapeNames && mode !== next) {
      const editable = drawings.filter(item => item.visible && !item.locked);
      const target = editable.find(item => item.id === drawingTarget) ?? editable[0];
      if (target) setDrawingTarget(target.id);
      else addDrawing();
    }
    setMode(old => old === next ? 'navigate' : next);
    setDraft(null);
    setInspection(null);
  }

  function mapInspect(lon: number, lat: number) {
    const layer = layers.find(item => item.id === activeLayer && item.visible);
    if (!layer?.asset) {
      setMapNotice('请先在图层列表选中一个可检查的图层。');
      return;
    }
    setMapNotice('');
    setInspecting(true);
    setInspection(null);
    setDraft({type: 'point', coordinates: [lon, lat]});
    const request = ++inspectionRequest.current;
    api<Inspection>(`${assetUrl(layer.asset.id)}/inspect`, {lon, lat}).then(value => {
      if (request === inspectionRequest.current) setInspection(value);
    }).catch(e => {if (request === inspectionRequest.current) setMapNotice(getError(e));})
      .finally(() => {if (request === inspectionRequest.current) setInspecting(false);});
  }

  function draw(geometry: GeometryInput) {
    const target = drawings.find(item => item.id === drawingTarget);
    if (!target || target.locked || !target.visible) return;
    const id = drawingId();
    setDrawings(old => old.map(layer => {
      if (layer.id !== target.id || layer.features.length >= 60) return layer;
      const existing = new Set(layer.features.map(item => item.name));
      const label = shapeNames[geometry.type];
      let number = 1;
      while (existing.has(`${label} ${number}`)) number++;
      return {...layer, revision: drawingId(), features: [...layer.features, {id, name: `${label} ${number}`, geometry}]};
    }));
    if (target.features.length >= 60) { toast('此图层已有 60 个要素，请新建图层继续绘制。'); return; }
    setActiveLayer(target.id);
    setSelectedFeature(id);
    setAssetSection('layers');
    setMapNotice('');
  }

  function editDrawingGeometry(layerId: string, id: string, geometry: GeometryInput) {
    setDrawings(old => old.map(layer => {
      if (layer.id !== layerId || layer.locked) return layer;
      const feature = layer.features.find(item => item.id === id);
      if (!feature || JSON.stringify(feature.geometry) === JSON.stringify(geometry)) return layer;
      return {...layer, revision: drawingId(), features: layer.features.map(item => item.id === id ? {...item, geometry} : item)};
    }));
  }

  function renameFeature(layerId: string, id: string, name: string) {
    const layer = drawings.find(item => item.id === layerId);
    const feature = layer?.features.find(item => item.id === id);
    if (!layer || layer.locked || !feature) return false;
    if (feature.name === name) return true;
    if (layer.features.some(item => item.id !== id && item.name === name)) {
      toast('此图层已有同名要素。');
      return false;
    }
    setDrawings(old => old.map(item => item.id === layerId ? {...item, revision: drawingId(),
      features: item.features.map(feature => feature.id === id ? {...feature, name} : feature)} : item));
    setRefs(old => old.map(item => item.drawing?.layerId === layerId && item.drawing.featureId === id
      ? {...item, title: `${layer.title} / ${name}`} : item));
    return true;
  }

  function moveDrawingFeature(featureId: string, from: string, to: string) {
    const source = drawings.find(item => item.id === from);
    const target = drawings.find(item => item.id === to);
    const feature = source?.features.find(item => item.id === featureId);
    if (!feature || !source || source.locked || !target || target.locked || from === to) return;
    if (target.features.length >= 60) return toast('目标图层最多容纳 60 个要素。');
    const name = target.features.some(item => item.name === feature.name)
      ? `${feature.name.slice(0, 65)}（${feature.id.slice(0, 6)}）` : feature.name;
    setDrawings(old => old.map(layer => layer.id === from ?
      {...layer, revision: drawingId(), features: layer.features.filter(item => item.id !== featureId)} :
      layer.id === to ? {...layer, revision: drawingId(), features: [...layer.features, {...feature, name}]} : layer));
    setActiveLayer(to);
  }

  function removeDrawing(layer: DrawingLayer, feature?: DrawingFeature) {
    if (layer.locked) return;
    if (!window.confirm(feature ? `删除草图要素「${feature.name}」？` : `删除草图图层「${layer.title}」及其要素？`)) return;
    setDrawings(old => feature ? old.map(item => item.id === layer.id ? {...item, revision: drawingId(),
      features: item.features.filter(value => value.id !== feature.id)} : item) : old.filter(item => item.id !== layer.id));
    setRefs(old => old.filter(item => item.drawing?.layerId !== layer.id || Boolean(feature && item.drawing.featureId !== feature.id)));
    if (!feature && drawingTarget === layer.id) {setDrawingTarget(''); setMode('navigate');}
    if (activeLayer === layer.id && (!feature || selectedFeature === feature.id)) {
      setSelectedFeature('');
      if (!feature) setActiveLayer('');
      if (mode === 'edit' || mode === 'move') setMode('navigate');
    }
  }

  function useDrawing(layer: DrawingLayer, feature?: DrawingFeature, save = false) {
    if (!layer.features.length) return;
    if (!save) return attachReference(drawingReference(layer, feature));
    void saveAsset({...drawingRequest(layer, feature), title: layer.title, save: true}).then(asset => {
      toast('已保存图形快照到资产库'); preview(asset);
    }).catch(e => toast(getError(e)));
  }

  async function useInspectionPoint(save: boolean) {
    if (!draft) return;
    try {
      const asset = await saveAsset({ref: 'geometry', geometry: draft, save});
      if (save) { toast('已将点位保存到资产库'); preview(asset); }
      else {
        const matched = layers.find(layer => layer.asset?.id === inspection?.asset_id);
        if (matched?.asset) attach(matched.asset);
        attach(asset);
      }
    } catch (e) {toast(getError(e));}
  }

  function materialize(reference: ComposerReference) {
    if (reference.asset) return Promise.resolve(reference.asset);
    if (reference.request) return saveAsset(reference.request);
    const group = drawings.find(item => item.id === reference.drawing?.layerId);
    const feature = group?.features.find(item => item.id === reference.drawing?.featureId);
    if (!group?.features.length || reference.drawing?.featureId && !feature) {
      throw new Error(`引用「${reference.title}」已移动或移除，请重新选择。`);
    }
    return saveAsset(drawingRequest(group, feature));
  }

  function pickGeometry(source: AnalysisSource) {
    const request = ++evidenceRequest.current;
    void api<AssetDetail>(assetUrl(source.asset_id)).then(asset => {
      if (request !== evidenceRequest.current || !asset.drawing) return;
      const feature = asset.drawing.features.find(item => item.id === source.feature_id);
      if (!feature) return;
      const reference: NewAsset = {ref: 'drawing', title: `${asset.title.replace(/ \/ 整层$/, '')} / ${feature.name}`,
        save: false, drawing: {...asset.drawing, scope: 'feature', features: [feature]}};
      attachReference({id: `choice:${source.asset_id}:${feature.id}`, title: reference.title ?? source.title, detail: '已选要素', request: reference});
      showSource(source);
    }).catch(e => toast(getError(e)));
  }

  function pickPlace(place: PlaceChoice, run: TaskRun) {
    const id = `place:${run.id}`;
    if (refs.length >= 10 && !refs.some(item => item.id === id)) {
      toast('本次任务最多引用十份对象。');
      return;
    }
    const title = place.label.slice(0, 80);
    const request: NewAsset = {ref: 'geometry', title, geometry: {type: 'rectangle', bounds: place.bounds}, save: false};
    const reference = {id, title, detail: `近似视野 · ${place.source}`, request};
    setRefs(items => [...items.filter(item => item.id !== id), reference]);
    setAgentOpen(true);
    focusBounds(place.bounds);
    setMessage(value => value || `${run.message}\n范围以已引用的地图选区为准。`);
  }

  function openTable(asset: AssetDetail) {
    if (asset.table && asset.run_id) setFigure({table: asset.table, runId: asset.run_id,
                                              title: asset.title, spec: asset.chart ?? suggestChart(asset.table)});
  }

  function openThread(nextId = '', status?: RunSummary['status']) {
    if (nextId === runId || submitting.current) return;
    const nextDraft = readConversationDraft(chatDraftKey(nextId));
    setRunId(nextId);
    ++evidenceRequest.current;
    setEvidence([]);
    setActive(null);
    setAncestors([]);
    setExhaustedAnchor('');
    setLoadingOlder(false);
    setHistoryError('');
    setActiveLayer('');
    setRefs(nextDraft?.refs ?? []);
    setMessage(nextDraft?.message ?? '');
    setAgentError('');
    restoreContext.current = Boolean(nextId && !nextDraft);
    if (nextId && status && !busyRun(status)) publishedRuns.current.add(nextId);
  }

  async function deleteThread(conversation: ConversationSummary) {
    await api<{id: string}>(`${workspace}/conversations/${conversation.id}`, undefined, undefined, 'DELETE');
    if (conversation.latest.id === runId || conversation.id === runId) openThread();
    try {localStorage.removeItem(chatDraftKey(conversation.latest.id));}
    catch { /* The server has already removed this conversation from history. */ }
    setHistory(old => old.filter(item => item.id !== conversation.latest.id && item.id !== conversation.id));
    void api<RunSummary[]>(runsUrl).then(setHistory).catch(() => undefined);
  }

  async function submitMessage(text: string, clickedSuggestion?: {source_run_id: string; text: string}) {
    const trimmed = text.trim();
    if (!trimmed || working || submitting.current || runId && !current) return;
    submitting.current = true;
    setAgentError('');
    setSending(true);
    const snapshotMessage = message;
    const snapshotRefs = refs;
    const isComposerSubmit = !clickedSuggestion;
    // Immediately clear composer chips (and message when sent from composer) upon entering sending/queued state.
    if (isComposerSubmit) setMessage('');
    if (snapshotRefs.length) setRefs([]);
    try {
      const frozen = await Promise.all(snapshotRefs.map(materialize));
      const selectedLayer = layers.find(layer => layer.id === activeLayer);
      const result = selectedLayer?.id.match(/^result:\/api\/workbench\/runs\/([a-f0-9]{32})\/rasters\/([A-Za-z][A-Za-z0-9_]{0,23})$/);
      const asset = selectedLayer?.asset;
      const selected_raster = result ? {run_id: result[1], artifact_id: result[2]}
        : asset?.ref === 'run_raster' && asset.run_id && asset.output_id
          ? {run_id: asset.run_id, artifact_id: asset.output_id} : null;
      const next = await api<RunSummary>(runsUrl, {message: trimmed, asset_ids: frozen.map(item => item.id),
                                                   parent_run_id: runId || null, product_id: current?.product_id ?? null,
                                                   viewport: viewport.current, selected_raster,
                                                   ...(clickedSuggestion ? {clicked_suggestion: clickedSuggestion} : {})});
      restoreContext.current = false;
      setHistory(old => [next, ...old.filter(item => item.id !== next.id)].slice(0, 20));
      if (current) setAncestors(old => [...old, current]);
      setLoadingOlder(false);
      try {localStorage.removeItem(chatDraftKey(runId));}
      catch { /* Submission succeeds even when the browser cannot update its draft. */ }
      setRunId(next.id);
    } catch (e) {
      // Roll back text and reference chips only if the request failed before being accepted.
      if (isComposerSubmit) setMessage(snapshotMessage);
      if (snapshotRefs.length) setRefs(snapshotRefs);
      setAgentError(getError(e));
    }
    finally {submitting.current = false; setSending(false);}
  }

  function moveLayerOrder(id: string, action: 'up' | 'down' | 'top' | 'bottom') {
    setLayers(old => {
      const idx = old.findIndex(item => item.id === id);
      if (idx < 0) return old;
      const next = [...old];
      const [moved] = next.splice(idx, 1);
      // Remember: last index in `layers` renders on TOP (highest zIndex) and appears FIRST in reversed UI list.
      if (action === 'top') next.push(moved);
      else if (action === 'bottom') next.unshift(moved);
      else if (action === 'up') next.splice(Math.min(next.length, idx + 1), 0, moved);
      else next.splice(Math.max(0, idx - 1), 0, moved);
      return next;
    });
  }

  function reorderLayers(draggedId: string, targetId: string, position: 'before' | 'after') {
    if (draggedId === targetId) return;
    setLayers(old => {
      // UI renders `old` in reverse order, so visual `before` = higher zIndex = after target in `old`.
      const next = old.filter(item => item.id !== draggedId);
      const dragged = old.find(item => item.id === draggedId);
      if (!dragged) return old;
      const targetIdx = next.findIndex(item => item.id === targetId);
      if (targetIdx < 0) return old;
      const insertIdx = position === 'before' ? targetIdx + 1 : targetIdx;
      next.splice(insertIdx, 0, dragged);
      return next;
    });
  }

  function handleDropAttach(payload: {kind: 'layer' | 'workspace-asset' | 'remote-asset'; layerId?: string; assetId?: string; geeId?: string}) {
    if (payload.kind === 'layer' && payload.layerId) {
      const layer = layers.find(item => item.id === payload.layerId);
      if (layer?.asset) attach(layer.asset);
      else if (layer) toast('该图层暂不支持直接引用。');
    } else if (payload.kind === 'workspace-asset' && payload.assetId) {
      const asset = assets.find(item => item.id === payload.assetId);
      if (asset) attach(asset);
    } else if (payload.kind === 'remote-asset' && payload.geeId) {
      void saveAsset({ref: 'gee', gee_id: payload.geeId, save: false}).then(attach).catch(e => toast(getError(e)));
    }
  }

  function handleDropToMap(payload: {kind: 'layer' | 'workspace-asset' | 'remote-asset'; assetId?: string; geeId?: string}) {
    if (payload.kind === 'workspace-asset' && payload.assetId) {
      const existing = layers.find(l => l.id === payload.assetId || l.asset?.id === payload.assetId);
      if (existing) locateLayer(existing);
      else void api<AssetDetail>(assetUrl(payload.assetId)).then(addLayer).catch(e => toast(getError(e)));
    } else if (payload.kind === 'remote-asset' && payload.geeId) {
      const existing = layers.find(l => l.asset?.gee_id === payload.geeId);
      if (existing) locateLayer(existing);
      else void saveAsset({ref: 'gee', gee_id: payload.geeId, save: false})
        .then(asset => api<AssetDetail>(assetUrl(asset.id)))
        .then(addLayer)
        .catch(e => toast(getError(e)));
    }
  }

  function send(event: FormEvent) {
    event.preventDefault();
    void submitMessage(message);
  }

  const choices = new Map<string, ComposerReference>();
  for (const asset of [...assets, ...layers.flatMap(item => item.asset ? [item.asset] : [])]) choices.set(asset.id, fromAsset(asset));
  for (const layer of drawings) {
    if (layer.features.length) choices.set(layer.id, drawingReference(layer));
    for (const feature of layer.features) choices.set(feature.id, drawingReference(layer, feature));
  }
  for (const run of [...(current ? [current] : []), ...[...ancestors].reverse(), ...history]) {
    for (const output of run.outputs ?? []) {
      const request = outputRequest(run.id, output);
      const id = `${request.ref}:${request.run_id ?? ''}:${request.output_id ?? ''}`;
      const type = {run_table: '统计表', run_raster: '影像', run_points: '样本点', legacy_evi: '影像'}[output.ref];
      if (!choices.has(id)) choices.set(id, {id, title: output.title, detail: `${type} · ${run.message.slice(0, 64)}`, request});
    }
  }
  const target = drawings.find(item => item.id === drawingTarget);
  const selectedDrawing = drawings.find(item => item.id === activeLayer);
  const feature = selectedDrawing?.features.find(item => item.id === selectedFeature);
  const drawingMode = mode in shapeNames;
  const showMapHint = drawingMode || mode === 'inspect' || Boolean(feature) || Boolean(mapNotice || analysisNotice);
  return <main className="app">
    <header className="topbar">
      <div className="project"><BrandMark /><div>
        <h1>{copy.productName}</h1>
        <p>{identity && !identity.reconnect && <span className="connection-dot" role="img" aria-label="Earth Engine 已连接" />}
          {identity || info?.project ? `GEE · ${identity?.project ?? info?.project}` : 'Earth Engine'}</p>
      </div></div>
      <div className="top-actions">
        {identity?.reconnect && <a className="button" href="/api/auth/google/start/earth?consent=true">重新连接 GEE</a>}
        <button aria-pressed={assetOpen} onClick={() => setAssetOpen(!assetOpen)}>资产</button>
        <button className="agent-trigger" aria-pressed={agentOpen} onClick={() => setAgentOpen(!agentOpen)}>
          {copy.conversation.title}{working && <><i className="working" aria-hidden="true" /> <span className="status-text">{copy.run.progress}</span></>}
        </button>
        {accountMenu}
      </div>
    </header>

    <div className={`workspace ${assetOpen ? 'with-assets' : ''} ${agentOpen ? 'with-agent' : ''}`}
      style={{'--asset-width': assetWidth && `${assetWidth}px`, '--agent-width': agentWidth && `${agentWidth}px`} as CSSProperties}
      onDragEnter={event => {
        if (!event.dataTransfer.types.includes('application/x-nadir-asset')) return;
        const targetEl = event.target as HTMLElement | null;
        if (targetEl?.closest('.agent-pane')) return;
        if (targetEl?.closest('.asset-pane') && assetSection !== 'layers') return;
        event.preventDefault();
        mapDragDepth.current += 1;
        setMapDropActive(true);
      }}
      onDragOver={event => {
        if (!event.dataTransfer.types.includes('application/x-nadir-asset')) return;
        const targetEl = event.target as HTMLElement | null;
        if (targetEl?.closest('.agent-pane')) return;
        if (targetEl?.closest('.asset-pane') && assetSection !== 'layers') return;
        event.preventDefault();
        event.dataTransfer.dropEffect = 'copy';
      }}
      onDragLeave={() => {
        if (!mapDropActive) return;
        mapDragDepth.current = Math.max(0, mapDragDepth.current - 1);
        if (mapDragDepth.current === 0) setMapDropActive(false);
      }}
      onDrop={event => {
        mapDragDepth.current = 0;
        setMapDropActive(false);
        const targetEl = event.target as HTMLElement | null;
        if (targetEl?.closest('.agent-pane')) return;
        const raw = event.dataTransfer.getData('application/x-nadir-asset');
        if (!raw) return;
        try {
          const parsed = JSON.parse(raw);
          if (parsed && (parsed.kind === 'workspace-asset' || parsed.kind === 'remote-asset')) {
            event.preventDefault();
            handleDropToMap(parsed);
          }
        } catch { /* ignore */ }
      }}>
      {mapDropActive && (
        <div className="map-drop-overlay" aria-live="polite">
          <span>释放以添加到地图</span>
        </div>
      )}
      <WorkspaceMap base={actualBase} cartoBasemapUrl={info?.carto_basemap_url} layers={mapLayers}
        mode={mode} draft={draft} focus={focus} drawings={drawings} drawingTarget={drawingTarget} selectedFeature={selectedFeature}
        layoutRevision={layoutRevision} activeLayer={activeLayer}
        onFeature={selectMapFeature} onPick={pickGeometry} onEdit={editDrawingGeometry} onExit={() => mapMode('navigate')}
        onClick={mapInspect} onDraw={draw} onViewport={bounds => {viewport.current = bounds;}} onTileError={setMapNotice}
        onAnalysisNotice={setAnalysisNotice} onTileAuthError={identity?.onAuthError} onLayerProgress={reportLayer}
        onBasemapFallback={() => {setBasemapFallback(true); setMapNotice('所选底图暂不可用，已切换到 OSM 街道。');}} />
      {assetOpen && <AssetPanel getViewport={() => viewport.current} request={api} assets={assets} layers={layers} selectedLayer={activeLayer} selected={selected}
        projectPages={projectPages.current} styleProfiles={styleProfiles.current}
        section={assetSection} onSection={setAssetSection} drawings={drawings} target={drawingTarget}
        selectedFeature={selectedFeature} onNewDrawing={() => {addDrawing(); setAssetSection('layers');}}
        onSelectDrawing={(group, value) => { selectDrawing(group, value); focusBounds(geometryBounds([value.geometry])); }}
        onDrawingTarget={group => {setDrawingTarget(group.id); if (!group.visible) changeDrawing(group.id, {visible: true});}}
        onDrawingChange={changeDrawing} onDrawingMove={moveDrawingFeature} onDrawingUse={useDrawing} onRemoveDrawing={removeDrawing}
        onRenameFeature={renameFeature} onWidth={setAssetWidth} onResize={endResize}
        loading={reading} onSelect={preview} onRemote={preview} onClosePreview={closePreview}
        onRemoteAttach={id => void saveAsset({ref: 'gee', gee_id: id, save: false}).then(attach).catch(e => toast(getError(e)))}
        onRemoteSave={id => void saveAsset({ref: 'gee', gee_id: id, save: true}).then(asset => toast(`已加入工作区：${asset.title}`)).catch(e => toast(getError(e)))}
        onRemoteAddLayer={id => void saveAsset({ref: 'gee', gee_id: id, save: false})
          .then(asset => api<AssetDetail>(assetUrl(asset.id)))
          .then(detail => addLayer(detail))
          .catch(e => toast(getError(e)))}
        onAddLayer={addLayer} onFocus={locate} onTable={openTable}
        onAttach={attach} onEdit={editAsset} onLayer={setActiveLayer} onLocateLayer={locateLayer}
        onLocateDrawing={layer => focusBounds(geometryBounds(layer.features.map(item => item.geometry)))}
        onLayerPreparation={(layer, failed) => reportLayer(layer.id, preparation(layer.title, failed ? 'failed' : undefined))}
        onLayerOpacity={(id, opacity) => setLayers(old => old.map(item => item.id === id ? {...item, opacity} : item))}
        onMoveLayer={moveLayerOrder}
        onReorderLayer={reorderLayers}
        onDropAssetToMap={handleDropToMap}
        onLayerStyle={(id, response) => {
          const tile = url(response.tile_url);
          const original = layers.find(item => item.id === id);
          if (!original) reportLayer(id, null);
          else if (!original.visible || original.tile === tile) reportLayer(id, preparation(original.title, 'complete'));
          setLayers(old => old.map(item => item.id === id ? {...item, tile, display: response.display} : item));
        }}
        onToggleLayer={id => {
          if (id in addedLayers.current) saveLayerPreference(id, !addedLayers.current[id]);
          setLayers(old => old.map(item => item.id === id ? {...item, visible: !item.visible} : item));
        }}
        onRemoveLayer={id => {
          reportLayer(id, null);
          if (id in addedLayers.current) saveLayerPreference(id);
          setLayers(old => old.filter(item => item.id !== id));
          if (activeLayer === id) setActiveLayer('');
        }}
        close={() => {closePreview(); setAssetOpen(false);}} />}
      <div className="map-tools surface" aria-label="地图工具">
        <IconButton name="navigate" label="浏览" aria-pressed={mode === 'navigate'} onClick={() => mapMode('navigate')} />
        <IconButton name="inspect" label="查值" aria-pressed={mode === 'inspect'} onClick={() => mapMode('inspect')} />
        {(Object.keys(shapeNames) as GeometryInput['type'][]).map(type =>
          <IconButton key={type} name={type} label={shapeNames[type]} aria-pressed={mode === type} onClick={() => mapMode(type)} />)}
      </div>
      <LayerProgressPopover layers={loadingLayers} />
      <details className="basemap-switch surface">
        <summary><Icon name="layers" /> 底图</summary>
        <div className="basemap-options">
          {basemapOptions.filter(item => item.key !== 'light' || info?.carto_basemap_url).map(item =>
              <button type="button" key={item.key} aria-pressed={item.key === actualBase}
                onClick={event => {
                  setBase(item.key); setBasemapFallback(false); setMapNotice('');
                  try {localStorage.setItem(basemapKey, item.key);} catch { /* Preference applies for this visit. */ }
                  event.currentTarget.closest('details')?.removeAttribute('open');
                }}>{item.name}</button>)}
        </div>
      </details>
      {showMapHint && <div className="inspector surface" aria-label="地图检查器">
        <header className="pane-head"><h2>{mode === 'inspect' ? '地图检查器' : drawingMode ? `绘制到 ${target?.title ?? '草图'}` : feature?.name ?? '地图'}</h2>
          <button className="icon" aria-label="关闭地图提示" onClick={() => {
            mapMode('navigate'); setSelectedFeature(''); setMapNotice(''); setAnalysisNotice('');
          }}>×</button></header>
        <div className="pad">
          {mode === 'rectangle' && <p className="small">点击两个对角。Esc 取消当前草稿。</p>}
          {mode === 'point' && <p className="small">点击地图添加点位。Esc 退出。</p>}
          {(mode === 'line' || mode === 'polygon') && <p className="small">单击添加顶点，双击或 Enter 完成，Backspace 撤回顶点，Esc 取消。</p>}
          {!drawingMode && mode !== 'inspect' && selectedDrawing && feature && <div className="actions wrap">
            <button onClick={() => useDrawing(selectedDrawing, feature)}>{copy.conversation.attach}</button>
            <button disabled={selectedDrawing.locked} aria-pressed={mode === 'edit'} onClick={() => mapMode('edit')}>编辑顶点</button>
            <button disabled={selectedDrawing.locked} aria-pressed={mode === 'move'} onClick={() => mapMode('move')}>拖动</button>
            <IconButton name="trash" label={`删除 ${feature.name}`} disabled={selectedDrawing.locked} onClick={() => removeDrawing(selectedDrawing, feature)} />
          </div>}
          {mode === 'inspect' && !inspection && !inspecting && <p className="small">点击地图，读取选中图层的值。</p>}
          {mapNotice && <p className="warning small" role="status">{mapNotice}</p>}
          {analysisNotice && <p className="warning small" role="status">{analysisNotice}</p>}
          {inspecting && <p className="small" role="status">正在读取点位…</p>}
          {inspection && <><strong>{inspection.title}</strong><p className="small muted">{inspection.lon.toFixed(5)}, {inspection.lat.toFixed(5)}
              {inspection.scale ? ` · ${Number(inspection.scale.toPrecision(4))} m` : ''}</p>
            <dl className="preview-info">{Object.entries(inspection.values).slice(0, 20).map(([key, value]) =>
              <div key={key}><dt>{key}</dt><dd>{value == null ? '无数据' : typeof value === 'object' ? JSON.stringify(value) : String(value)}</dd></div>)}</dl>
            {!Object.values(inspection.values).some(value => value != null) && <p className="small muted">这里没有有效数据。</p>}
          </>}
          {draft && !inspecting && <div className="actions wrap">
            <button className="primary" onClick={() => void useInspectionPoint(false)}>{copy.conversation.attach}</button>
            <button onClick={() => void useInspectionPoint(true)}>保存为资产</button>
          </div>}
        </div>
      </div>}
      {agentOpen && <AgentPane workspaceId={id} active={current} activeSummary={history.find(item => item.id === runId)}
        runId={runId} ancestors={ancestors} refs={refs} savedAssets={assets} openingLocked={sending}
        hasOlder={hasOlder} loadingOlder={loadingOlder} loadOlder={loadOlderTurns} historyError={historyError}
        pending={sending || working && !current} message={message} now={now} error={agentError} onMessage={setMessage} send={send} onFollowUp={text => void submitMessage(text, runId ? {source_run_id: runId, text} : undefined)}
        options={[...choices.values()]} onReference={attachReference} onViewReference={viewReference}
        onViewSource={showSource} onPickGeometry={pickGeometry} onPickPlace={pickPlace}
        onViewOutput={(id, item) => {
          void saveAsset(outputRequest(id, item)).then(asset => showSource({asset_id: asset.id, title: item.title}))
            .catch(e => toast(getError(e)));
        }}
        removeRef={id => setRefs(old => old.filter(item => item.id !== id))} open={setFigure}
        pin={value => {void saveAsset(value).then(asset => toast(`已保存：${asset.title}`)).catch(e => toast(getError(e)));}}
        readConversations={(before, signal) => api<ConversationPage>(
          `${workspace}/conversations${before ? `?before=${encodeURIComponent(before)}` : ''}`, undefined, signal)}
        deleteThread={deleteThread}
        onDropAttach={handleDropAttach}
        onWidth={setAgentWidth} onResize={endResize} openThread={openThread} close={() => setAgentOpen(false)} />}
      {figure && <Figure workspaceId={id} key={`${figure.runId}:${figure.table.id}:${figure.title ?? ''}`} view={figure} close={() => setFigure(null)}
        save={(chart, title) => saveAsset({ref: 'chart', run_id: figure.runId, output_id: figure.table.id, title, chart}).then(() => {})} />}
      {evidence.length > 0 && <button className="evidence-close surface" onClick={() => {++evidenceRequest.current; setEvidence([]);}}>清除图形高亮</button>}
      {notice && <p role="status" className="toast surface">{notice}</p>}
    </div>
  </main>;
}
