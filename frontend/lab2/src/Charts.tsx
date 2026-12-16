import {useEffect, useMemo, useRef, useState} from 'react';
import type {Chart as ChartInstance} from 'chart.js';
import {scopedUrl, type Cell, type ChartSpec, type Table} from './api';

const colors = ['#087b86', '#de8865', '#7571ca', '#489d7d', '#9e5a8f', '#946c38', '#4b8ccf', '#ac6856'];

export function formatCell(cell: Cell) {
  return typeof cell === 'number' && !Number.isInteger(cell)
    ? new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 6}).format(cell)
    : cell ?? '—';
}

export function DataTable({table, limit}: {table: Table; limit?: number}) {
  return <div className="table-scroll"><table><thead><tr>{table.headers.map((name, i) => <th key={i}>{name}</th>)}</tr></thead>
    <tbody>{table.rows.slice(0, limit).map((row, i) => <tr key={i}>{row.map((value, j) => <td key={j}>{formatCell(value)}</td>)}</tr>)}</tbody>
  </table></div>;
}

const numeric = (table: Table, index: number) =>
  table.rows.some(row => typeof row[index] === 'number') && table.rows.every(row => row[index] == null || typeof row[index] === 'number');

export function suggestChart(table: Table, kind?: ChartSpec['kind'] | null): ChartSpec | null {
  const n = table.headers.findIndex((_, index) => index > 0 && numeric(table, index));
  if (n < 0 || !table.rows.length) return null;
  const preferred = table.headers.findIndex((name, index) => numeric(table, index) && /mean|均值|平均/.test(name));
  const t = table.headers.findIndex(name => /时段|日期|年份|date|time|year/i.test(name));
  const r = table.headers.findIndex(name => /区域|地类$|类别|名称|region/i.test(name));
  const series = t >= 0 && new Set(table.rows.map(row => row[t])).size > 1;
  const distinct = (index: number) => new Set(table.rows.map(row => row[index])).size;
  const category = table.headers.findIndex((_, index) => !numeric(table, index) && distinct(index) > 1);
  const x = series ? t : r >= 0 && distinct(r) > 1 ? r : Math.max(0, category);
  const y = preferred >= 0 ? preferred : n;
  if (x === y) return null;
  return {kind: kind ?? (series ? 'line' : 'bar'), x: table.headers[x], y: table.headers[y], group: series && r >= 0 ? table.headers[r] : null};
}

export function Plot({table, spec, compact = false}: {table: Table; spec: ChartSpec; compact?: boolean}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const prepared = useMemo(() => {
    const x = table.headers.indexOf(spec.x), y = table.headers.indexOf(spec.y);
    const group = spec.group ? table.headers.indexOf(spec.group) : -1;
    const groups = new Map<string, Map<string, number | null>>();
    const categories = new Set<string>();
    let duplicate = false;
    for (const row of table.rows) {
      if (row[x] == null) continue;
      const label = String(row[x]);
      categories.add(label);
      const name = group >= 0 ? String(row[group] ?? '未分组') : spec.y;
      const points = groups.get(name) ?? new Map();
      if (points.has(label)) duplicate = true;
      points.set(label, typeof row[y] === 'number' ? row[y] : null);
      groups.set(name, points);
    }
    const labels = [...categories];
    if (spec.kind === 'line' && labels.every(label => /^\d{4}(-\d{2}(-\d{2})?)?$/.test(label))) labels.sort();
    return {duplicate, labels, groups};
  }, [table, spec]);
  useEffect(() => {
    if (!canvas.current || prepared.duplicate) return;
    let chart: ChartInstance | undefined;
    let cancelled = false;
    const {groups, labels} = prepared;
    void import('chart.js/auto').then(({default: Chart}) => {
      if (cancelled || !canvas.current) return;
      chart = new Chart(canvas.current, {
      type: spec.kind,
      data: {labels, datasets: [...groups].map(([label, values], index) => ({
        label, data: labels.map(value => values.get(value) ?? null),
        backgroundColor: colors[index % colors.length], borderColor: colors[index % colors.length],
        borderRadius: 3, tension: .12, pointRadius: compact ? 2 : 4, spanGaps: false,
      }))},
      options: {responsive: true, maintainAspectRatio: false, animation: false,
        interaction: {mode: 'index', intersect: false},
        plugins: {legend: {display: groups.size > 1, labels: {boxWidth: 10, color: '#51626a'}}},
        scales: {x: {grid: {display: false}, ticks: {maxTicksLimit: compact ? 5 : 12}},
                 y: {beginAtZero: spec.kind === 'bar', title: {display: !compact, text: spec.y},
                     grid: {color: '#e8eeef'}, ticks: {maxTicksLimit: 5}}},
      },
      });
    });
    return () => {cancelled = true; chart?.destroy();};
  }, [compact, prepared, spec.kind, spec.y]);
  if (prepared.duplicate) return <p className="small muted">有重复的横轴值。请选择分组或更换横轴。</p>;
  return <div className={compact ? 'chart-plot compact' : 'chart-plot'}><canvas ref={canvas} role="img" aria-label={`${spec.y} 按 ${spec.x} 的${spec.kind === 'line' ? '折线图' : '柱状图'}`} /></div>;
}

export interface PlotView {
  table: Table;
  runId: string;
  spec: ChartSpec | null;
  title?: string;
}

export function Figure({view, close, save, workspaceId}: {
  workspaceId?: string;
  view: PlotView; close: () => void; save: (spec: ChartSpec, name?: string) => Promise<void>;
}) {
  const {table} = view;
  const [spec, setSpec] = useState(view.spec ?? suggestChart(table));
  const [mode, setMode] = useState<'chart' | 'table'>(spec ? 'chart' : 'table');
  const [naming, setNaming] = useState(false);
  const [name, setName] = useState('');
  const [notice, setNotice] = useState('');
  const fields = table.headers.filter((_, index) => numeric(table, index));
  const csv = scopedUrl(workspaceId, `/api/workbench/runs/${view.runId}/tables/${table.id}.csv`);
  return <section className="figure" aria-label="展开的结果图表">
    <header className="pane-head"><div><div className="eyebrow">分析结果</div><h2>{view.title ?? table.title}</h2></div>
      <button className="icon" aria-label="关闭图表" onClick={close}>×</button></header>
    <div className="figure-body">
      <div className="figure-tabs"><button aria-pressed={mode === 'chart'} onClick={() => setMode('chart')} disabled={!spec}>图表</button>
        <button aria-pressed={mode === 'table'} onClick={() => setMode('table')}>原始数据</button></div>
      {mode === 'chart' && spec ? <>
        <div className="chart-controls">
          <label>图型<select value={spec.kind} onChange={e => setSpec({...spec, kind: e.target.value as ChartSpec['kind']})}><option value="line">折线图</option><option value="bar">柱状图</option></select></label>
          <label>横轴<select value={spec.x} onChange={e => setSpec({...spec, x: e.target.value})}>{table.headers.map(name => <option key={name}>{name}</option>)}</select></label>
          <label>纵轴<select value={spec.y} onChange={e => setSpec({...spec, y: e.target.value})}>{fields.map(name => <option key={name}>{name}</option>)}</select></label>
          <label>分组<select value={spec.group ?? ''} onChange={e => setSpec({...spec, group: e.target.value || null})}><option value="">不分组</option>{table.headers.map(name => <option key={name}>{name}</option>)}</select></label>
        </div>
        <Plot table={table} spec={spec} />
      </> : <DataTable table={table} />}
      {naming && spec && <form className="inline-form" onSubmit={e => {e.preventDefault(); void save(spec, name.trim() || undefined).then(() => {setNotice('已加入资产库'); setNaming(false);}).catch(err => setNotice(err.message));}}>
        <input aria-label="图表名称" placeholder={table.title} value={name} onChange={e => setName(e.target.value)} maxLength={120} /><button className="primary">保存</button>
      </form>}
      {notice && <p className="small" role="status">{notice}</p>}
    </div>
    <footer className="figure-foot"><a className="button" href={csv}>下载 CSV</a>{spec && <button className="primary" onClick={() => setNaming(true)}>保存图表</button>}</footer>
  </section>;
}
