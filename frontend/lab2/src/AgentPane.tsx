import {useEffect, useRef, useState, type FormEvent} from 'react';
import {Composer} from './Composer';
import {IconButton} from './Icon';
import {DataTable, Plot, suggestChart, type PlotView} from './Charts';
import {copy} from './copy';
import {PanelResize} from './PanelResize';
import {runsUrl, scopedUrl, type AnalysisSource, type ComposerReference, type ConversationPage, type ConversationSummary, type NewAsset, type PlaceChoice, type RunOutput, type RunStatus, type RunSummary, type TaskRun} from './api';

export const statusNames: Record<RunStatus, string> = copy.run.statuses;
export function busyRun(status?: RunStatus) {
  return status === 'queued' || status === 'running';
}

export function taskStatus(run: TaskRun | null, pending: boolean) {
  if (!run) return pending ? copy.run.submitting : '';
  if (run.status === 'queued') return copy.run.submitted;
  if (run.error_code === 'event_no_matching_scene') return copy.run.noMatchingScene;
  if (run.error_code === 'no_scenes') return copy.run.noScenes;
  if (run.status !== 'running') return statusNames[run.status];
  const steps = run.steps.filter(step => step.status === 'running');
  if (steps.length > 1) return copy.run.parallel(steps.length);
  if (!steps.length) return copy.run.awaitingResult;
  return steps[0].title === '匹配任务和参数' ? copy.run.planning : steps[0].title;
}

interface Props {
  workspaceId?: string;
  active: TaskRun | null;
  activeSummary?: RunSummary;
  ancestors: TaskRun[];
  runId: string;
  openingLocked: boolean;
  hasOlder: boolean;
  loadingOlder: boolean;
  loadOlder: () => Promise<void>;
  historyError: string;
  refs: ComposerReference[];
  options: ComposerReference[];
  onReference: (value: ComposerReference) => void;
  onViewReference: (value: ComposerReference) => void;
  onViewSource: (value: AnalysisSource) => void;
  onPickGeometry: (value: AnalysisSource) => void;
  onPickPlace: (place: PlaceChoice, run: TaskRun) => void;
  onViewOutput: (id: string, output: RunOutput) => void;
  pending: boolean;
  message: string;
  now: number;
  error: string;
  onMessage: (message: string) => void;
  send: (event: FormEvent) => void;
  onFollowUp?: (message: string) => void;
  removeRef: (id: string) => void;
  open: (view: PlotView) => void;
  pin: (asset: NewAsset) => void;
  readConversations: (before: string | null, signal: AbortSignal) => Promise<ConversationPage>;
  deleteThread: (conversation: ConversationSummary) => Promise<void>;
  onWidth: (width: number) => void;
  onResize: () => void;
  openThread: (id?: string, status?: RunStatus) => void;
  close: () => void;
}

const qualityNames = {unassessed: '待评估', measured: '已测量 · 待设标准', pass: '达到指定标准',
                      below_threshold: '低于指定标准', insufficient_evidence: '留出证据不足'};

const parameterLabels: Record<string, string> = {
  dataset: '数据集', bands: '波段', periods: '时段', start: '开始', end: '结束（不含）', reducer: '聚合',
  metrics: '指标', scale: '尺度（m）', scale_m: '尺度（m）', crs: '坐标系', processing: '处理', regions: '范围',
  coordinates: '经纬度', class_band: '分类波段', band: '波段', grid: '像元网格', exclude_codes: '排除分类', scene: '影像 ID', acquired: '过境时间', observations: '连续观测日期',
  values: '观测值', valid_fraction: '有效像元比例', scan_scale_m: '筛选尺度（m）', windows: '检查窗口',
  rejected_parameter: '待修正参数', rejected_value: '提交值', allowed_options: '目录选项',
  metric: '信号', unit: '单位', tolerance_days: '允许相差天数',
  prior_bands: '原显示波段', visualization: '显示样式',
  scope_method: '范围类型', scope_source: '范围来源', scope_id: '范围标识', bounds: '经纬度范围',
  split: '样本划分', source_run_id: '来源运行', sources: '数据来源',
  reference_field: '参考字段', prediction_field: '预测字段', valid_pairs: '有效配对数',
  input_rows: '输入记录数', in_scope: '范围内记录数', total_points: '总点数', preview_rows: '预览行数',
};

function parameterValue(value: unknown): string {
  if (Array.isArray(value)) return value.map(parameterValue).join(' · ');
  if (value !== null && typeof value === 'object') {
    return Object.entries(value).map(([key, item]) => `${key} — ${parameterValue(item)}`).join(' · ');
  }
  return String(value);
}

// Some saved replies have a redundant heading. Only trim a leading heading with body text after it.
const legacyReplyHeading = /^[ \t]*(?:#{1,6}[ \t]+)?(?:\*\*)?(?:直接回答|核查资料)[：:]?(?:\*\*)?[ \t]*(?:[：:][ \t]*|\r?\n[ \t\r\n]*)(?=\S)/u;

function SourceLink({source, open}: {source: AnalysisSource; open: (source: AnalysisSource) => void}) {
  return <button className="source-link" onClick={() => open(source)}>
    {source.title}{source.revision && <small> · {source.revision.slice(0, 8)}</small>}
  </button>;
}

function Turn({run, workspaceId, now, open, pin, onViewSource, onPickGeometry, onPickPlace, onViewOutput, onFollowUp, followUpDisabled}: Pick<Props, 'workspaceId' | 'now' | 'open' | 'pin' | 'onViewSource' | 'onViewOutput'> & Partial<Pick<Props, 'onPickGeometry' | 'onPickPlace' | 'onFollowUp'>> & {run: TaskRun; followUpDisabled?: boolean}) {
  const running = busyRun(run.status);
  const coverageWarning = run.error_code === 'event_no_matching_scene' || run.error_code === 'no_scenes';
  const mapReady = run.status === 'complete' && run.layers.length > 0;
  const reply = run.reply.replace(legacyReplyHeading, '');
  const elapsed = Math.max(0, Math.floor((now - Date.parse(run.created_at)) / 1000));
  const table = run.tables.at(-1);
  const kind = run.analysis_plan?.chart;
  const draft = table ? suggestChart(table, kind) : null;
  const showPlot = Boolean(kind && draft);
  const quality = run.quality;
  const qualityPct = quality?.overall_accuracy == null ? '—' : `${(quality.overall_accuracy * 100).toFixed(2)}%`;
  const plot = (item = table) => {
    if (item) open({table: item, runId: run.id, spec: suggestChart(item, kind)});
  };
  return <article className="turn">
    <div className="user-message">{run.message}</div>
    <div className="agent-answer">
      {(run.status !== 'complete' || mapReady) && <div className="turn-status" data-status={coverageWarning ? 'needs_input' : run.status} aria-live="polite">
        <i className={running ? 'working' : 'finished'} aria-hidden="true" />
        <strong>{mapReady ? copy.run.mapReady : taskStatus(run, false)}</strong>
        {running && <span className="elapsed">已运行 {elapsed} 秒</span>}
      </div>}
      {reply && <p className={coverageWarning ? 'warning' : run.status === 'failed' ? 'error' : 'reply'}>{reply}</p>}
      {Boolean(run.sources?.length) && <div className="knowledge-sources" aria-label={copy.run.sources}>
        {run.sources?.map(source => <a key={source.url} href={source.url} target="_blank" rel="noreferrer">
          {source.index && `[${source.index}] `}{source.title} ↗</a>)}
      </div>}
      {run.geometry_choices && run.geometry_choices.length > 0 && <div className="actions wrap" aria-label="候选图形">
        {run.geometry_choices.map(source => <button key={source.feature_id} onClick={() => (onPickGeometry ?? onViewSource)(source)}>{source.title}</button>)}
      </div>}
      {run.place_choices && run.place_choices.length > 0 && <div className="actions wrap" aria-label="候选地点">
        {run.place_choices.map(place => onPickPlace ? <button key={place.bounds.join(',')} title={place.source}
          onClick={() => onPickPlace(place, run)}>{place.label}</button> : <span key={place.bounds.join(',')}>{place.label}</span>)}
        <small><a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">© OpenStreetMap contributors</a></small>
      </div>}
      {Boolean(run.steps.length || run.references?.length || run.outputs?.length) && <details className="run-details">
        <summary>{copy.run.details}</summary>
        {Boolean(run.references?.length) && <div className="run-inputs"><strong>输入引用</strong>
          {run.references?.map(source => <SourceLink key={source.asset_id} source={source} open={onViewSource} />)}</div>}
        <ol>{run.steps.map(step => <li key={step.id} data-status={step.status}>
          <span>{step.status === 'complete' ? '✓' : step.status === 'failed' ? '!' : '◌'} {step.title}</span>
          {step.seconds != null && <small>{step.seconds} 秒</small>}
          {step.error && <p className="error small">{step.error}</p>}
          {(Boolean(step.inputs?.length) || Object.keys(step.parameters ?? {}).some(key => key in parameterLabels)) &&
            <details className="step-parameters"><summary>数据与参数</summary>
              <div className="run-inputs">{step.inputs?.map(source => <SourceLink
                key={`${source.asset_id}:${source.feature_id}`} source={source} open={onViewSource} />)}</div>
              <dl className="preview-info">{Object.entries(step.parameters ?? {}).filter(([key, value]) => key in parameterLabels && value != null &&
                (!Array.isArray(value) || value.length > 0)).map(([key, value]) =>
                <div key={key}><dt>{parameterLabels[key]}</dt><dd>{parameterValue(value)}</dd></div>)}</dl>
            </details>}
        </li>)}</ol>
        {Boolean(run.outputs?.length) && <div className="run-inputs"><strong>结果</strong>{run.outputs?.map(item =>
          <button className="source-link" key={`${item.ref}:${item.output_id ?? item.source_run_id}`}
            onClick={() => onViewOutput(run.id, item)}>{item.title}</button>)}</div>}
        {run.total_tokens != null && <p className="small muted">{run.model_calls} 次模型调用 · {run.total_tokens} tokens</p>}
        {run.model_seconds != null && <p className="small muted">模型 {run.model_seconds} 秒 · 执行 {run.execution_seconds ?? '—'} 秒</p>}
      </details>}
      {quality && <details className="quality">
        <summary>分类质量 · {qualityNames[quality.status]} · {qualityPct}</summary>
        <p className="small">标签 {quality.label_year ?? '年份未注明'} · 影像 {quality.image_period}</p>
        <p className="small">Kappa {quality.kappa?.toFixed(4) ?? '—'}</p>
        {quality.findings.map(finding => <p className="small error" key={finding}>{finding}</p>)}
        <DataTable table={{id: 'coverage', title: '各类样本数', headers: ['地类', '训练点', '留出点'], sources: [],
                           rows: quality.class_support.map(row => [row.code, row.training, row.held_out])}} />
      </details>}
      {table && (table.rows.length === 1 && Boolean(reply) && !showPlot ? (
        <details className="other-tables">
          <summary>数据表 · {table.title}（{table.rows.length} 行）</summary>
          <DataTable table={table} limit={3} />
          <div className="actions wrap"><button onClick={() => plot()}>查看表格／绘图</button>
            <a className="button" href={scopedUrl(workspaceId, `${runsUrl}/${run.id}/tables/${table.id}.csv`)}>CSV</a>
            <button onClick={() => pin({ref: 'run_table', run_id: run.id, output_id: table.id})}>保存统计表</button></div>
          {run.tables.length > 1 && <details className="other-tables"><summary>其他结果表</summary>
            {run.tables.slice(0, -1).map(item => <button key={item.id} onClick={() => plot(item)}>{item.title}</button>)}</details>}
        </details>
      ) : (
        <div className="result-card">
          <header><strong>{table.title}</strong><span className="small muted">{table.rows.length} 行</span></header>
          {showPlot && draft ? <Plot table={table} spec={draft} compact /> : <DataTable table={table} limit={3} />}
          <div className="actions wrap"><button onClick={() => plot()}>{showPlot ? '展开图表' : '查看表格／绘图'}</button>
            <a className="button" href={scopedUrl(workspaceId, `${runsUrl}/${run.id}/tables/${table.id}.csv`)}>CSV</a>
            <button onClick={() => pin({ref: 'run_table', run_id: run.id, output_id: table.id})}>保存统计表</button></div>
          {run.tables.length > 1 && <details className="other-tables"><summary>其他结果表</summary>
            {run.tables.slice(0, -1).map(item => <button key={item.id} onClick={() => plot(item)}>{item.title}</button>)}</details>}
        </div>
      ))}
      {onFollowUp && run.status === 'complete' && Boolean(run.suggested_next_steps?.length) && (
        <div className="actions wrap next-steps" aria-label="建议下一步">
          {run.suggested_next_steps!.map(step => (
            <button key={step} type="button" disabled={followUpDisabled} onClick={() => onFollowUp(step)}>
              {step} ↗
            </button>
          ))}
        </div>
      )}
      {(run.rasters.length > 0 || run.sample_run_id && run.layers.some(layer => layer.kind === 'points') || run.product_id && run.layers.some(layer => layer.kind === 'raster') ||
        run.layers.some(layer => layer.url.includes('/rasters/'))) && <details className="other-tables">
        <summary>保存分析产物</summary>
        {run.rasters.filter(item => !run.layers.some(layer => layer.url === `${runsUrl}/${run.id}/rasters/${item.id}`)).map(item =>
          <button key={item.id} onClick={() => pin({ref: 'run_raster', run_id: run.id, output_id: item.id})}>{item.title}</button>)}
        {run.layers.filter(layer => layer.url.includes('/rasters/')).map(layer => <button key={layer.url}
          onClick={() => pin({ref: 'run_raster', run_id: run.id, output_id: layer.url.split('/').at(-1)})}>{layer.title}</button>)}
        {run.sample_run_id && run.layers.some(layer => layer.kind === 'points') && <button onClick={() => pin({ref: 'run_points', run_id: run.sample_run_id!})}>保存样本点</button>}
        {run.product_id && run.layers.some(layer => layer.kind === 'raster') && <button onClick={() => pin({ref: 'legacy_evi', output_id: run.product_id!})}>保存年度 EVI</button>}
      </details>}
    </div>
  </article>;
}

export function AgentPane(props: Props) {
  const [view, setView] = useState<'thread' | 'history'>('thread');
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [nextPage, setNextPage] = useState<string | null>(null);
  const [historyRequest, setHistoryRequest] = useState<{before: string | null} | null>(null);
  const [listError, setListError] = useState('');
  const [deleteTarget, setDeleteTarget] = useState('');
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState('');
  const hasThread = props.active || props.ancestors.length;
  const busy = props.pending || busyRun(props.active?.status);
  const active = props.active ?? props.activeSummary;
  const conversationTitle = active ? runTitle(active) : copy.conversation.title;
  const heading = view === 'thread' ? conversationTitle : '历史对话';
  const listedCurrent = conversations.some(item => item.latest.id === props.runId);
  const headingElement = useRef<HTMLHeadingElement>(null);
  const previousView = useRef(view);
  const thread = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const currentId = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (previousView.current !== view) headingElement.current?.focus({preventScroll: true});
    previousView.current = view;
  }, [view]);
  useEffect(() => {
    if (view !== 'history' || !historyRequest) return;
    const request = new AbortController();
    const {before} = historyRequest;
    props.readConversations(before, request.signal).then(page => {
      if (request.signal.aborted) return;
      setConversations(existing => {
        if (!before) return page.items;
        const seen = new Set(existing.map(item => item.id));
        return [...existing, ...page.items.filter(item => !seen.has(item.id))];
      });
      setNextPage(page.before);
    }).catch(error => {if (!request.signal.aborted) setListError(error.message);})
      .finally(() => {if (!request.signal.aborted) setHistoryRequest(null);});
    return () => request.abort();
  }, [view, historyRequest]);
  useEffect(() => {
    const pane = thread.current;
    if (!pane || view !== 'thread') return;
    if (currentId.current !== props.active?.id) follow.current = true;
    currentId.current = props.active?.id;
    if (follow.current) pane.scrollTop = pane.scrollHeight;
  }, [view, props.active?.id, props.active?.status, props.active?.steps.length, props.ancestors.length]);
  function showHistory() {
    setView('history');
    setListError('');
    setNextPage(null);
    setDeleteTarget('');
    setDeleteError('');
    setHistoryRequest({before: null});
  }

  function openConversation(id?: string, status?: RunStatus) {
    props.openThread(id, status);
    setView('thread');
  }

  async function confirmDelete(conversation: ConversationSummary) {
    setDeleting(true);
    setDeleteError('');
    try {
      await props.deleteThread(conversation);
      setConversations(items => items.filter(item => item.id !== conversation.id));
      setDeleteTarget('');
    } catch (error) {
      setDeleteError(error instanceof Error ? error.message : '删除对话失败。');
    } finally {
      setDeleting(false);
    }
  }

  return <aside className="agent-pane surface" aria-label={copy.conversation.title}>
    <PanelResize side="right" onWidth={props.onWidth} onFinish={props.onResize} />
    <header className="pane-head agent-pane-head">
      {view === 'thread' && <IconButton name="back" label="查看历史对话" onClick={showHistory} />}
      <h2 ref={headingElement} tabIndex={-1} title={heading}>{heading}</h2>
      <div className="actions">
        <IconButton name="add" label={copy.conversation.new} disabled={props.openingLocked || deleting} onClick={() => openConversation()} />
        <IconButton name="collapse" label={copy.conversation.close} onClick={props.close} />
      </div>
    </header>
    {view === 'history' && <div className="history-list pane-scroll pad">
      {!listedCurrent && <button type="button" aria-current="true" disabled={deleting} onClick={() => setView('thread')}>
        <span>{active ? conversationTitle : props.message.trim() || props.refs.length ? '对话草稿' : '新对话'}
          {active && <time dateTime={active.created_at}>{new Date(active.created_at).toLocaleString()}</time>}</span>
        {active && <small className="run-tag" data-status={active.status}>{statusNames[active.status]}</small>}
      </button>}
      {conversations.map(conversation => {
        const {id, latest, first_message} = conversation;
        const title = runTitle({...latest, message: first_message});
        return <div className="history-entry" key={id}>
          <div className="history-row">
            <button className="history-open" type="button" title={title}
              aria-current={latest.id === props.runId} disabled={props.openingLocked || deleting}
              onClick={() => openConversation(latest.id, latest.status)}>
              <span>{title}<time dateTime={latest.created_at}>{new Date(latest.created_at).toLocaleString()}</time></span>
              <small className="run-tag" data-status={latest.status}>{statusNames[latest.status]}</small>
            </button>
            <IconButton name="trash" label={`删除对话 · ${title}`} disabled={props.openingLocked || deleting}
              onClick={() => {setDeleteTarget(id); setDeleteError('');}} />
          </div>
          {deleteTarget === id && <div className="history-confirm" role="group" aria-label="确认删除对话">
            <p className="small">删除「{title}」？已保存的资产仍可使用。</p>
            {deleteError && <p className="small error" role="alert">{deleteError}</p>}
            <div className="actions">
              <button type="button" disabled={deleting} onClick={() => setDeleteTarget('')}>取消</button>
              <button type="button" className="error" disabled={deleting} onClick={() => void confirmDelete(conversation)}>
                {deleting ? '删除中…' : '删除'}
              </button>
            </div>
          </div>}
        </div>;
      })}
      {listError && <p className="small error" role="alert">{listError}</p>}
      {historyRequest ? <p className="small" role="status">正在读取对话…</p> :
        (nextPage || listError) && <button type="button" onClick={() => {
          setListError('');
          setHistoryRequest({before: nextPage});
        }}>{listError ? '重试' : '加载更多对话'}</button>}
    </div>}
    <div className="thread live-thread" hidden={view !== 'thread'} ref={thread} onScroll={event => {
      const {scrollHeight, scrollTop, clientHeight} = event.currentTarget;
      follow.current = scrollHeight - scrollTop - clientHeight < 45;
    }}>
      {props.hasOlder && <button type="button" className="older-turns" disabled={props.loadingOlder}
        onClick={() => {follow.current = false; void props.loadOlder();}}>{props.loadingOlder ? '正在加载…' : '加载更早的消息'}</button>}
      {props.historyError && <p className="small error" role="alert">{props.historyError}</p>}
      {props.ancestors.map(run => <Turn workspaceId={props.workspaceId} key={run.id} run={run} now={props.now} open={props.open} pin={props.pin} onViewSource={props.onViewSource} onPickGeometry={props.onPickGeometry} onPickPlace={props.onPickPlace} onViewOutput={props.onViewOutput} />)}
      {props.active && <Turn workspaceId={props.workspaceId} run={props.active} now={props.now} open={props.open} pin={props.pin} onViewSource={props.onViewSource} onPickGeometry={props.onPickGeometry} onPickPlace={props.onPickPlace} onViewOutput={props.onViewOutput} onFollowUp={props.onFollowUp} followUpDisabled={busy || props.pending} />}
      {!props.active && props.pending && <div className="turn-status"><i className="working" aria-hidden="true" />{copy.run.submitting}</div>}
      {!hasThread && !props.pending && <div className="thread-empty">
        <p>{copy.conversation.empty}</p>
        <button onClick={() => props.onMessage('基于已引用的影像和研究区计算平均值，给出统计表和柱状图。')}>用影像和选区做统计 ↗</button>
      </div>}
    </div>
    {view === 'thread' && <Composer message={props.message} refs={props.refs} options={props.options}
      disabled={busy || Boolean(props.runId && !props.active)} error={props.error} onMessage={props.onMessage} send={props.send} removeRef={props.removeRef}
      onReference={props.onReference} onViewReference={props.onViewReference} />}
  </aside>;
}

function runTitle(run: RunSummary) {
  const fallback = run.message.replace(/\s+/g, ' ').trim();
  return run.conversation_title || (fallback.length <= 48 ? fallback : `${fallback.slice(0, 48)}…`) || copy.conversation.title;
}
