import {useEffect, useRef, useState, type FormEvent, type MouseEvent} from 'react';
import {Composer} from './Composer';
import {IconButton} from './Icon';
import {DataTable, Plot, formatCell, suggestChart, type PlotView} from './Charts';
import {MarkdownText} from './ui/MarkdownText';
import {copy} from './copy';
import {PanelResize} from './PanelResize';
import {FloatingPopover, type FloatingMenuGroup} from './ui';
import {runsUrl, scopedUrl, type AnalysisSource, type Asset, type ComposerReference, type ConversationPage, type ConversationSummary, type NewAsset, type PlaceChoice, type RunOutput, type RunStatus, type RunSummary, type Table, type TaskRun} from './api';

export const statusNames: Record<RunStatus, string> = copy.run.statuses;
export function busyRun(status?: RunStatus) {
  return status === 'queued' || status === 'running';
}

export function friendlyStepTitle(title: string): string {
  const t = title.trim();
  if (t === '匹配任务和参数') return '理解分析需求';
  if (t === '生成 Earth Engine 分析代码') return '准备空间分析方案';
  if (t === '整理分析结论与地图引导') return '整理分析结果与图层';
  if (/在沙箱中执行.*第\s*1\s*轮/.test(t)) return '正在计算空间数据';
  if (/在沙箱中执行.*第\s*[2-9]\d*\s*轮/.test(t)) return '重新计算空间数据';
  if (/修正.*代码/.test(t)) return '正在自动优化计算方案';
  if (/沙箱/.test(t)) return '正在计算空间数据';
  return t;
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
  return friendlyStepTitle(steps[0].title);
}

interface Props {
  workspaceId?: string;
  active: TaskRun | null;
  activeSummary?: RunSummary;
  ancestors: TaskRun[];
  runId: string;
  savedAssets?: Asset[];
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
  onDropAttach?: (payload: {kind: 'layer' | 'workspace-asset' | 'remote-asset'; layerId?: string; assetId?: string; geeId?: string}) => void;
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

/** Extracts a concise single-line error reason from a potentially multi-line Python traceback. */
function extractCoreError(raw: string): {summary: string; hasMore: boolean} {
  const lines = raw.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  if (!lines.length) return {summary: raw.trim(), hasMore: false};
  const exceptionLine = [...lines].reverse().find(line =>
    /^(?:[A-Za-z_][\w.]*(?:Error|Exception)|Timeout|SyntaxError|TypeError|ValueError|KeyError|AttributeError)/i.test(line),
  );
  const chosen = exceptionLine ?? lines[0];
  const summary = chosen.length > 120 ? `${chosen.slice(0, 117)}...` : chosen;
  return {summary, hasMore: lines.length > 1 || chosen.length > 120};
}

function isOutputSaved(savedAssets: Asset[] | undefined, req: NewAsset): boolean {
  if (!savedAssets?.length) return false;
  return savedAssets.some(asset =>
    asset.saved &&
    asset.ref === req.ref &&
    (asset.run_id ?? null) === (req.run_id ?? null) &&
    (asset.output_id ?? null) === (req.output_id ?? null),
  );
}

function tableToTsv(table: Table): string {
  const escape = (val: unknown) => String(val ?? '').replace(/\t/g, ' ').replace(/\r?\n/g, ' ');
  return [
    table.headers.map(escape).join('\t'),
    ...table.rows.map(row => row.map(cell => escape(formatCell(cell))).join('\t')),
  ].join('\n');
}

function tableToMarkdown(table: Table): string {
  const escape = (val: unknown) => String(val ?? '').replace(/\|/g, '\\|').replace(/\r?\n/g, ' ');
  const header = `| ${table.headers.map(escape).join(' | ')} |`;
  const sep = `| ${table.headers.map(() => '---').join(' | ')} |`;
  const body = table.rows.map(row => `| ${row.map(cell => escape(formatCell(cell))).join(' | ')} |`);
  return [header, sep, ...body].join('\n');
}

function StepErrorBlock({error, repaired}: {error: string; repaired: boolean}) {
  const [expanded, setExpanded] = useState(false);
  const {summary, hasMore} = extractCoreError(error);
  return (
    <div className={`step-error-box ${repaired ? 'is-repaired' : ''}`}>
      <div className="step-error-head">
        <span className="step-error-summary">{summary}</span>
        {hasMore && (
          <button type="button" className="step-log-toggle" onClick={() => setExpanded(v => !v)}>
            {expanded ? '收起日志' : '查看完整日志'}
          </button>
        )}
      </div>
      {expanded && <pre className="step-traceback">{error}</pre>}
    </div>
  );
}

function InlineTableCard({
  table,
  runId,
  workspaceId,
  showPlot,
  draft,
  savedAssets,
  otherTables,
  onPlot,
  onPin,
}: {
  table: Table;
  runId: string;
  workspaceId?: string;
  showPlot: boolean;
  draft: ReturnType<typeof suggestChart>;
  savedAssets?: Asset[];
  otherTables: Table[];
  onPlot: (item?: Table) => void;
  onPin: (asset: NewAsset) => void;
}) {
  const [expandedRows, setExpandedRows] = useState(false);
  const [copied, setCopied] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [contextPoint, setContextPoint] = useState<{x: number; y: number} | null>(null);
  const moreBtnRef = useRef<HTMLButtonElement>(null);

  const shouldTruncate = table.rows.length > 8 && !expandedRows;
  const visibleLimit = shouldTruncate ? 5 : undefined;
  const saveReq: NewAsset = {ref: 'run_table', run_id: runId, output_id: table.id};
  const alreadySaved = isOutputSaved(savedAssets, saveReq);
  const csvHref = scopedUrl(workspaceId, `${runsUrl}/${runId}/tables/${table.id}.csv`);

  function copyText(text: string) {
    void navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    }).catch(() => undefined);
  }

  const menuGroups: FloatingMenuGroup[] = [
    {
      id: 'view',
      items: [
        {
          id: 'plot',
          label: showPlot ? '展开大图 / 绘图' : '查看表格 / 绘图',
          icon: <svg viewBox="0 0 16 16" width="14" height="14"><path d="M2.5 13.5h11M4 11V7m4 4V4.5m4 6.5V6" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" /></svg>,
          onSelect: () => onPlot(table),
        },
      ],
    },
    {
      id: 'export',
      items: [
        {
          id: 'csv',
          label: '导出 CSV',
          icon: <svg viewBox="0 0 16 16" width="14" height="14"><path d="M8 2.5v7m0 0-2.5-2.5M8 9.5l2.5-2.5M3 12.5h10" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>,
          onSelect: () => {
            const link = document.createElement('a');
            link.href = csvHref;
            link.download = `gee-${runId}-${table.id}.csv`;
            document.body.appendChild(link);
            link.click();
            link.remove();
          },
        },
        {
          id: 'save',
          label: alreadySaved ? '已保存到工作区' : '保存为统计表',
          disabled: alreadySaved,
          icon: alreadySaved
            ? <svg viewBox="0 0 16 16" width="14" height="14"><path d="M3.5 8.5 6.5 11.5 12.5 4.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>
            : <svg viewBox="0 0 16 16" width="14" height="14"><path d="M8 3.25v9.5M3.25 8h9.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
          onSelect: () => onPin(saveReq),
        },
        {
          id: 'markdown',
          label: '复制为 Markdown',
          icon: <svg viewBox="0 0 16 16" width="14" height="14"><rect x="3" y="3" width="10" height="10" rx="2" fill="none" stroke="currentColor" strokeWidth="1.3" /><path d="M5.5 6.5h5M5.5 9.5h3.5" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" /></svg>,
          onSelect: () => copyText(tableToMarkdown(table)),
        },
      ],
    },
  ];

  function handleContextMenu(event: MouseEvent<HTMLDivElement>) {
    event.preventDefault();
    setContextPoint({x: event.clientX, y: event.clientY});
    setMenuOpen(true);
  }

  return (
    <div
      className={`result-card inline-table-card ${menuOpen ? 'is-menu-open' : ''}`}
      onContextMenu={handleContextMenu}
    >
      <header className="inline-table-head">
        <strong className="inline-table-title" title={table.title}>{table.title}</strong>
        <div className="inline-table-right">
          <span className="inline-table-count small muted">{table.rows.length} 行</span>
          <div className="table-hover-tools">
            <button
              type="button"
              className={`table-tool-btn ${copied ? 'is-copied' : ''}`}
              aria-label={copied ? '已复制表格' : '复制表格'}
              title={copied ? '已复制' : '复制表格'}
              onClick={() => copyText(tableToTsv(table))}
            >
              {copied ? (
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                  <path d="M3.5 8.5 6.5 11.5 12.5 4.5" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              ) : (
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                  <rect x="5.5" y="5.5" width="7.5" height="7.5" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.35" />
                  <path d="M10.5 5.5V4A1.5 1.5 0 0 0 9 2.5H4A1.5 1.5 0 0 0 2.5 4v5A1.5 1.5 0 0 0 4 10.5h1.5" fill="none" stroke="currentColor" strokeWidth="1.35" />
                </svg>
              )}
            </button>
            <button
              type="button"
              className="table-tool-btn"
              aria-label={showPlot ? '展开图表' : '展开大图 / 绘图'}
              title={showPlot ? '展开图表' : '展开大图 / 绘图'}
              onClick={() => onPlot(table)}
            >
              <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                <path d="M9.5 2.5h4v4M13.5 2.5 8.5 7.5M6.5 13.5h-4v-4M2.5 13.5l5-5" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
            <button
              ref={moreBtnRef}
              type="button"
              className="table-tool-btn table-more-btn"
              aria-label="更多表格操作"
              aria-haspopup="menu"
              aria-expanded={menuOpen}
              title="更多操作"
              onClick={() => {
                setContextPoint(null);
                setMenuOpen(open => !open);
              }}
            >
              <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                <circle cx="3.5" cy="8" r="1.2" fill="currentColor" />
                <circle cx="8" cy="8" r="1.2" fill="currentColor" />
                <circle cx="12.5" cy="8" r="1.2" fill="currentColor" />
              </svg>
            </button>
          </div>
        </div>
      </header>
      {showPlot && draft ? (
        <Plot table={table} spec={draft} compact />
      ) : (
        <div className={`table-fade-wrap ${shouldTruncate ? 'is-truncated' : ''}`}>
          <DataTable table={table} limit={visibleLimit} />
          {table.rows.length > 8 && (
            <button
              type="button"
              className="table-expand-btn"
              onClick={() => setExpandedRows(v => !v)}
            >
              {expandedRows ? '收起表格' : `展开全部 ${table.rows.length} 行`}
            </button>
          )}
        </div>
      )}
      {otherTables.length > 0 && (
        <details className="other-tables">
          <summary>其他结果表（{otherTables.length}）</summary>
          {otherTables.map(item => (
            <button key={item.id} type="button" onClick={() => onPlot(item)}>{item.title}</button>
          ))}
        </details>
      )}
      <FloatingPopover
        open={menuOpen}
        onClose={() => {
          setMenuOpen(false);
          setContextPoint(null);
        }}
        anchorEl={contextPoint ? null : moreBtnRef.current}
        point={contextPoint}
        align="end"
        groups={menuGroups}
        ariaLabel={`表格操作 · ${table.title}`}
      />
    </div>
  );
}

interface SaveableOutput {
  key: string;
  label: string;
  req: NewAsset;
}

function Turn({run, workspaceId, savedAssets, now, open, pin, onViewSource, onPickGeometry, onPickPlace, onFollowUp, followUpDisabled}: Pick<Props, 'workspaceId' | 'savedAssets' | 'now' | 'open' | 'pin' | 'onViewSource' | 'onViewOutput'> & Partial<Pick<Props, 'onPickGeometry' | 'onPickPlace' | 'onFollowUp'>> & {run: TaskRun; followUpDisabled?: boolean}) {
  const running = busyRun(run.status);
  const coverageWarning = run.error_code === 'event_no_matching_scene' || run.error_code === 'no_scenes';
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

  // Compute merged status bar label & tone
  const failedSteps = run.steps.filter(step => step.status === 'failed');
  const repairedCount = run.status === 'complete' ? failedSteps.length : 0;
  const totalSec = run.model_seconds != null || run.execution_seconds != null
    ? Number(((run.model_seconds ?? 0) + (run.execution_seconds ?? 0)).toFixed(1))
    : null;
  const hasArtifacts = run.layers.length > 0 || run.tables.length > 0;
  const hasDetails = run.steps.length > 0 || run.total_tokens != null || run.model_seconds != null;

  let statusTone: 'running' | 'complete' | 'repaired' | 'subtle' | 'needs_input' | 'failed' = 'complete';
  let statusSummary = '';
  if (run.status === 'queued') {
    statusTone = 'running';
    statusSummary = '排队中';
  } else if (run.status === 'running') {
    statusTone = 'running';
    statusSummary = `${taskStatus(run, false)} · ${elapsed}s`;
  } else if (coverageWarning || run.status === 'needs_input') {
    statusTone = 'needs_input';
    statusSummary = coverageWarning ? '区域内无可用影像' : '需要补充信息';
  } else if (run.status === 'failed') {
    statusTone = 'failed';
    const failRaw = failedSteps.at(-1)?.error || reply;
    const shortReason = failRaw ? extractCoreError(failRaw).summary : '';
    statusSummary = shortReason ? `执行失败 · ${shortReason}` : '执行失败';
  } else {
    const parts: string[] = [];
    if (repairedCount > 0) {
      statusTone = 'repaired';
      parts.push(`已完成（经 ${repairedCount} 次自动修复）`);
    } else {
      statusTone = hasArtifacts ? 'complete' : 'subtle';
      parts.push('已完成');
    }
    if (run.layers.length > 0) parts.push(`${run.layers.length} 图层`);
    if (run.tables.length > 0) parts.push(`${run.tables.length} 表格`);
    if (totalSec != null && totalSec > 0) parts.push(`${totalSec}s`);
    statusSummary = parts.join(' · ');
  }

  const showStatusBar = running || run.status !== 'complete' || hasArtifacts || hasDetails;

  // Build saveable analysis outputs (layers / rasters / points / legacy EVI)
  const saveables: SaveableOutput[] = [];
  for (const item of run.rasters.filter(r => !run.layers.some(layer => layer.url === `${runsUrl}/${run.id}/rasters/${r.id}`))) {
    saveables.push({key: `raster:${item.id}`, label: item.title, req: {ref: 'run_raster', run_id: run.id, output_id: item.id}});
  }
  for (const layer of run.layers.filter(l => l.url.includes('/rasters/'))) {
    const outId = layer.url.split('/').at(-1)!;
    saveables.push({key: `layer:${layer.url}`, label: layer.title, req: {ref: 'run_raster', run_id: run.id, output_id: outId}});
  }
  if (run.sample_run_id && run.layers.some(layer => layer.kind === 'points')) {
    saveables.push({key: `points:${run.sample_run_id}`, label: '样本点', req: {ref: 'run_points', run_id: run.sample_run_id}});
  }
  if (run.product_id && run.layers.some(layer => layer.kind === 'raster')) {
    saveables.push({key: `evi:${run.product_id}`, label: '年度 EVI', req: {ref: 'legacy_evi', output_id: run.product_id}});
  }

  const debugMetrics = [
    run.model_calls ? `${run.model_calls} calls` : '',
    run.total_tokens != null ? `${run.total_tokens.toLocaleString()} tokens` : '',
    run.model_seconds != null ? `model ${run.model_seconds}s` : '',
    run.execution_seconds != null ? `exec ${run.execution_seconds}s` : '',
  ].filter(Boolean).join(' · ');

  return <article className="turn">
    {/* 1. Sent reference chips above user query bubble (right-aligned) */}
    {Boolean(run.references?.length) && (
      <div className="turn-references" aria-label="已发引用">
        {run.references!.map(source => (
          <button
            key={`${source.asset_id}:${source.feature_id ?? ''}`}
            type="button"
            className="turn-ref-chip"
            title={source.dataset ? `${source.title} · ${source.dataset}` : source.title}
            onClick={() => onViewSource(source)}
          >
            <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
              <path d="M2.5 5.5 8 2.5l5.5 3L8 8.5l-5.5-3Zm0 3.25L8 11.75l5.5-3M2.5 11.5 8 14.5l5.5-3" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" />
            </svg>
            <span>{source.title}</span>
          </button>
        ))}
      </div>
    )}

    {/* 2. User query bubble */}
    <div className="user-message">{run.message}</div>

    <div className="agent-answer">
      {/* 3. Merged execution status & run details bar (between query and reply) */}
      {showStatusBar && (hasDetails ? (
        <details className="run-status-bar" data-tone={statusTone}>
          <summary className="run-status-summary" aria-live="polite">
            <i className={running ? 'working' : 'status-dot'} aria-hidden="true" />
            <span className="run-status-text">{statusSummary}</span>
            <svg className="run-status-chevron" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
              <path d="M5.5 4.25 9.75 8 5.5 11.75" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </summary>
          <div className="run-status-body">
            {run.steps.length > 0 && (
              <ol className="run-steps-list">
                {run.steps.map(step => {
                  const isRepairedStep = step.status === 'failed' && run.status === 'complete';
                  return (
                    <li
                      key={step.id}
                      data-status={isRepairedStep ? 'repaired' : step.status}
                    >
                      <div className="run-step-row">
                        <span className="run-step-title">
                          <i className="run-step-mark" aria-hidden="true">
                            {step.status === 'complete' ? '✓' : isRepairedStep ? '↻' : step.status === 'failed' ? '!' : '◌'}
                          </i>
                          <span>{friendlyStepTitle(step.title)}</span>
                          {isRepairedStep && <span className="step-repaired-badge">已自动修复</span>}
                        </span>
                        {step.seconds != null && <small className="run-step-sec">{step.seconds}s</small>}
                      </div>
                      {step.error && <StepErrorBlock error={step.error} repaired={isRepairedStep} />}
                      {(Boolean(step.inputs?.length) || Object.keys(step.parameters ?? {}).some(key => key in parameterLabels)) && (
                        <details className="step-parameters">
                          <summary>数据与参数</summary>
                          {Boolean(step.inputs?.length) && (
                            <div className="run-inputs">
                              {step.inputs?.map(source => (
                                <SourceLink key={`${source.asset_id}:${source.feature_id}`} source={source} open={onViewSource} />
                              ))}
                            </div>
                          )}
                          <dl className="preview-info">
                            {Object.entries(step.parameters ?? {})
                              .filter(([key, value]) => key in parameterLabels && value != null && (!Array.isArray(value) || value.length > 0))
                              .map(([key, value]) => (
                                <div key={key}><dt>{parameterLabels[key]}</dt><dd>{parameterValue(value)}</dd></div>
                              ))}
                          </dl>
                        </details>
                      )}
                    </li>
                  );
                })}
              </ol>
            )}
            {debugMetrics && <p className="run-debug-line">{debugMetrics}</p>}
          </div>
        </details>
      ) : (
        <div className="run-status-bar is-static" data-tone={statusTone} aria-live="polite">
          <div className="run-status-summary">
            <i className={running ? 'working' : 'status-dot'} aria-hidden="true" />
            <span className="run-status-text">{statusSummary}</span>
          </div>
        </div>
      ))}

      {/* 4. Reply text, sources, choices, quality, and inline table */}
      {reply && (
        coverageWarning || run.status === 'failed'
          ? <p className={coverageWarning ? 'warning' : 'error'}>{reply}</p>
          : <MarkdownText text={reply} className="reply reply-markdown" />
      )}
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
      {quality && <details className="quality">
        <summary>分类质量 · {qualityNames[quality.status]} · {qualityPct}</summary>
        <p className="small">标签 {quality.label_year ?? '年份未注明'} · 影像 {quality.image_period}</p>
        <p className="small">Kappa {quality.kappa?.toFixed(4) ?? '—'}</p>
        {quality.findings.map(finding => <p className="small error" key={finding}>{finding}</p>)}
        <DataTable table={{id: 'coverage', title: '各类样本数', headers: ['地类', '训练点', '留出点'], sources: [],
                           rows: quality.class_support.map(row => [row.code, row.training, row.held_out])}} />
      </details>}
      {table && (
        <InlineTableCard
          table={table}
          runId={run.id}
          workspaceId={workspaceId}
          showPlot={showPlot}
          draft={draft}
          savedAssets={savedAssets}
          otherTables={run.tables.slice(0, -1)}
          onPlot={plot}
          onPin={pin}
        />
      )}

      {/* 5. Save analysis outputs (ABOVE follow-up suggestions, with bidirectional saved state) */}
      {saveables.length > 0 && (
        saveables.length > 2 ? (
          <details className="save-outputs-fold">
            <summary>保存分析产物 ({saveables.length})</summary>
            <div className="save-outputs-list">
              {saveables.map(item => {
                const saved = isOutputSaved(savedAssets, item.req);
                return (
                  <button
                    key={item.key}
                    type="button"
                    disabled={saved}
                    className={`save-output-btn ${saved ? 'is-saved' : ''}`}
                    onClick={() => pin(item.req)}
                  >
                    <span aria-hidden="true">{saved ? '✓' : '+'}</span>
                    <span>{saved ? `已保存到工作区 · ${item.label}` : item.label}</span>
                  </button>
                );
              })}
            </div>
          </details>
        ) : (
          <div className="save-outputs-bar" aria-label="保存分析产物">
            {saveables.map(item => {
              const saved = isOutputSaved(savedAssets, item.req);
              return (
                <button
                  key={item.key}
                  type="button"
                  disabled={saved}
                  className={`save-output-btn ${saved ? 'is-saved' : ''}`}
                  onClick={() => pin(item.req)}
                >
                  <span aria-hidden="true">{saved ? '✓' : '+'}</span>
                  <span>{saved ? `已保存到工作区 · ${item.label}` : `保存 ${item.label}`}</span>
                </button>
              );
            })}
          </div>
        )
      )}

      {/* 6. Follow-up suggestions (closest to composer) */}
      {onFollowUp && run.status === 'complete' && Boolean(run.suggested_next_steps?.length) && (
        <div className="actions wrap next-steps" aria-label="建议下一步">
          {run.suggested_next_steps!.map(step => (
            <button key={step} type="button" disabled={followUpDisabled} onClick={() => onFollowUp(step)}>
              {step} ↗
            </button>
          ))}
        </div>
      )}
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
  const [dropActive, setDropActive] = useState(false);
  const dragDepth = useRef(0);
  useEffect(() => {
    const clearDrop = () => {
      dragDepth.current = 0;
      setDropActive(false);
    };
    window.addEventListener('dragend', clearDrop);
    window.addEventListener('drop', clearDrop);
    return () => {
      window.removeEventListener('dragend', clearDrop);
      window.removeEventListener('drop', clearDrop);
    };
  }, []);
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

  return <aside
    className={`agent-pane surface ${dropActive ? 'is-drop-target' : ''}`}
    aria-label={copy.conversation.title}
    onDragEnter={event => {
      if (!event.dataTransfer.types.includes('application/x-nadir-drag')) return;
      event.preventDefault();
      dragDepth.current += 1;
      setDropActive(true);
    }}
    onDragOver={event => {
      if (!event.dataTransfer.types.includes('application/x-nadir-drag')) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'copy';
    }}
    onDragLeave={() => {
      dragDepth.current = Math.max(0, dragDepth.current - 1);
      if (dragDepth.current === 0) setDropActive(false);
    }}
    onDrop={event => {
      dragDepth.current = 0;
      setDropActive(false);
      const raw = event.dataTransfer.getData('application/x-nadir-drag');
      if (!raw || !props.onDropAttach) return;
      event.preventDefault();
      try {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed.kind === 'string') props.onDropAttach(parsed);
      } catch { /* ignore malformed drag payload */ }
    }}
  >
    {dropActive && (
      <div className="drop-overlay-hint" aria-live="polite">
        <span>释放以引用到对话</span>
      </div>
    )}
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
      {props.ancestors.map(run => <Turn workspaceId={props.workspaceId} savedAssets={props.savedAssets} key={run.id} run={run} now={props.now} open={props.open} pin={props.pin} onViewSource={props.onViewSource} onPickGeometry={props.onPickGeometry} onPickPlace={props.onPickPlace} onViewOutput={props.onViewOutput} />)}
      {props.active && <Turn workspaceId={props.workspaceId} savedAssets={props.savedAssets} run={props.active} now={props.now} open={props.open} pin={props.pin} onViewSource={props.onViewSource} onPickGeometry={props.onPickGeometry} onPickPlace={props.onPickPlace} onViewOutput={props.onViewOutput} onFollowUp={props.onFollowUp} followUpDisabled={busy || props.pending} />}
      {!props.active && props.pending && <div className="run-status-bar is-static" data-tone="running"><div className="run-status-summary"><i className="working" aria-hidden="true" /><span className="run-status-text">{copy.run.submitting}</span></div></div>}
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
