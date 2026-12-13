import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Workflow } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'
import { api, type ResearchPipelineDetail, type ResearchStep } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { PageHeader } from '@/components/PageHeader'

const STEP_LABEL: Record<string, string> = {
  data: '数据更新',
  signal: '策略扫描',
  backtest: '回测批跑',
  report: '报告落盘',
}

const STATUS_LABEL: Record<string, string> = {
  pending: '等待',
  running: '运行中',
  succeeded: '成功',
  failed: '失败',
  skipped: '因上游失败未运行',
  cancelled: '已取消',
}

const TRIGGER_LABEL: Record<string, string> = {
  schedule: '定时',
  manual: '手动',
  retry: '重试',
}

function statusClass(status: string): string {
  if (status === 'succeeded') return 'border-emerald-500/30 bg-emerald-500/10 text-emerald-400'
  if (status === 'failed') return 'border-red-500/30 bg-red-500/10 text-red-400'
  if (status === 'skipped') return 'border-amber-500/30 bg-amber-500/10 text-amber-400'
  if (status === 'running') return 'border-accent/40 bg-accent/10 text-accent'
  return 'border-border bg-surface text-muted'
}

function formatBj(value?: string | null): string {
  if (!value) return '—'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
}

function shortHash(value?: string | null): string {
  if (!value) return '—'
  return value.slice(0, 12)
}

function PipelinePage() {
  const [statusFilter, setStatusFilter] = useState('all')
  const [dateFilter, setDateFilter] = useState('')
  const [selected, setSelected] = useState<string | null>(null)

  const pipelines = useQuery({
    queryKey: QK.researchPipelines,
    queryFn: () => api.researchPipelines(),
    refetchInterval: query => {
      const rows = query.state.data?.pipelines ?? []
      return rows.some(row => row.status === 'running' || row.status === 'pending') ? 2000 : 30000
    },
  })

  const filtered = useMemo(() => {
    return (pipelines.data?.pipelines ?? []).filter(row => {
      if (statusFilter !== 'all' && row.status !== statusFilter) return false
      if (dateFilter && row.trade_date !== dateFilter) return false
      return true
    })
  }, [pipelines.data, statusFilter, dateFilter])

  useEffect(() => {
    if (selected && filtered.some(row => row.pipeline_run_id === selected)) return
    setSelected(filtered[0]?.pipeline_run_id ?? null)
  }, [filtered, selected])

  const detail = useQuery({
    queryKey: QK.researchPipeline(selected ?? ''),
    queryFn: () => api.researchPipeline(selected!),
    enabled: !!selected,
    refetchInterval: query => {
      const status = query.state.data?.status
      return status === 'running' || status === 'pending' ? 2000 : 30000
    },
  })

  const latest = pipelines.data?.pipelines[0]
  const current = detail.data

  return (
    <div className="min-h-full">
      <PageHeader
        title="流水线运行台"
        subtitle="A 股 · 研究"
        right={<Link to="/data" className="text-xs text-accent hover:underline">数据同步</Link>}
      />
      <div className="space-y-4 px-4 py-4 sm:px-6">
        <p className="text-xs text-muted">
          模式固定为研究。数据快照发布成功后自动开始，结果停在研究报告。时间按北京时间显示。
        </p>

        {pipelines.isLoading && <div className="text-sm text-muted">加载中…</div>}
        {pipelines.isError && (
          <div className="rounded-btn border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-400">
            运行记录读取失败
          </div>
        )}

        {latest && (
          <section className="rounded-btn border border-border bg-surface px-3 py-3">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
              <span className="text-muted">最近运行</span>
              <span>{latest.trade_date}</span>
              <span>A 股</span>
              <span className={`rounded border px-1.5 py-0.5 ${statusClass(latest.status)}`}>
                {STATUS_LABEL[latest.status] ?? latest.status}
              </span>
              <span className="font-mono text-[11px] text-secondary">{latest.snapshot_id || '尚无快照'}</span>
              <span>{TRIGGER_LABEL[latest.trigger] ?? latest.trigger}</span>
              <span>研究</span>
            </div>
          </section>
        )}

        <section className="grid grid-cols-1 gap-2 md:grid-cols-4">
          {(current?.steps ?? []).map(step => (
            <StepCard key={step.run_id} step={step} />
          ))}
        </section>

        <section className="flex flex-wrap items-end gap-3">
          <label className="text-xs text-muted">
            交易日
            <input
              type="date"
              value={dateFilter}
              onChange={event => setDateFilter(event.target.value)}
              className="mt-1 block h-8 rounded-btn border border-border bg-base px-2 text-xs text-foreground"
            />
          </label>
          <label className="text-xs text-muted">
            状态
            <select
              value={statusFilter}
              onChange={event => setStatusFilter(event.target.value)}
              className="mt-1 block h-8 rounded-btn border border-border bg-base px-2 text-xs text-foreground"
            >
              <option value="all">全部</option>
              {Object.entries(STATUS_LABEL).map(([value, label]) => (
                <option key={value} value={value}>{label}</option>
              ))}
            </select>
          </label>
        </section>

        {!pipelines.isLoading && filtered.length === 0 && (
          <div className="rounded-btn border border-dashed border-border px-3 py-8 text-center text-sm text-muted">
            还没有研究流水线记录。盘后数据快照发布成功后会自动出现在这里。
          </div>
        )}

        {filtered.length > 0 && (
          <div className="overflow-x-auto rounded-btn border border-border">
            <table className="min-w-full text-left text-xs">
              <thead className="bg-surface text-muted">
                <tr>
                  <th className="px-3 py-2 font-medium">交易日</th>
                  <th className="px-3 py-2 font-medium">市场</th>
                  <th className="px-3 py-2 font-medium">触发</th>
                  <th className="px-3 py-2 font-medium">状态</th>
                  <th className="px-3 py-2 font-medium">开始</th>
                  <th className="px-3 py-2 font-medium">耗时</th>
                  <th className="px-3 py-2 font-medium">报告</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map(row => {
                  const active = row.pipeline_run_id === selected
                  return (
                    <tr
                      key={row.pipeline_run_id}
                      onClick={() => setSelected(row.pipeline_run_id)}
                      className={`cursor-pointer border-t border-border ${active ? 'bg-accent/10' : 'hover:bg-elevated/60'}`}
                    >
                      <td className="px-3 py-2">{row.trade_date}</td>
                      <td className="px-3 py-2">A 股</td>
                      <td className="px-3 py-2">{TRIGGER_LABEL[row.trigger] ?? row.trigger}</td>
                      <td className="px-3 py-2">
                        <span className={`rounded border px-1.5 py-0.5 ${statusClass(row.status)}`}>
                          {STATUS_LABEL[row.status] ?? row.status}
                        </span>
                        {row.reused && <span className="ml-1 text-muted">复用</span>}
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap">{formatBj(row.started_at)}</td>
                      <td className="px-3 py-2 font-mono">{row.duration_ms ?? 0} ms</td>
                      <td className="px-3 py-2">{row.report_available ? '可查看' : '—'}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}

        {current && <Detail detail={current} loading={detail.isFetching} />}
      </div>
    </div>
  )
}

function StepCard({ step }: { step: ResearchStep }) {
  return (
    <article className={`rounded-btn border px-3 py-2 ${statusClass(step.status)}`}>
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs font-medium text-foreground">{STEP_LABEL[step.step] ?? step.step}</h3>
        <span className="text-[10px]">{STATUS_LABEL[step.status] ?? step.status}</span>
      </div>
      <dl className="mt-2 space-y-1 text-[10px] text-secondary">
        <div className="flex justify-between gap-2"><dt>耗时</dt><dd className="font-mono">{step.duration_ms ?? 0} ms</dd></div>
        <div className="flex justify-between gap-2"><dt>输入快照</dt><dd className="truncate font-mono">{step.input_snapshot_id || '—'}</dd></div>
        <div className="flex justify-between gap-2"><dt>输出哈希</dt><dd className="font-mono">{shortHash(step.output_hash)}</dd></div>
        <div className="flex justify-between gap-2"><dt>尝试</dt><dd>{step.attempt ?? 1}</dd></div>
      </dl>
      {step.reuse_label && (
        <p className="mt-2 text-[10px] text-foreground">
          {step.reuse_label}{step.reused_from ? ` · ${step.reused_from}` : ''}
        </p>
      )}
      {step.error && <p className="mt-2 text-[10px] leading-snug">{step.error}</p>}
    </article>
  )
}

function Detail({ detail, loading }: { detail: ResearchPipelineDetail; loading: boolean }) {
  const report = detail.report
  return (
    <section className="space-y-3 rounded-btn border border-border bg-surface px-3 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-medium">运行详情</h2>
        {loading && <span className="text-[11px] text-muted">刷新中</span>}
      </div>
      <p className="break-all font-mono text-[11px] text-muted">{detail.pipeline_run_id}</p>
      <div className="space-y-2">
        {detail.steps.map(step => (
          <div key={step.run_id} className="rounded border border-border px-2 py-2 text-[11px]">
            <div className="flex flex-wrap gap-x-3 gap-y-1">
              <span className="font-medium text-foreground">{STEP_LABEL[step.step] ?? step.step}</span>
              <span className={statusClass(step.status) + ' rounded border px-1'}>{STATUS_LABEL[step.status] ?? step.status}</span>
              <span className="font-mono text-muted">{step.run_id}</span>
            </div>
            <div className="mt-1 grid grid-cols-1 gap-1 text-secondary sm:grid-cols-2">
              <span>输入快照 {step.input_snapshot_id || '—'}</span>
              <span>参数哈希 {shortHash(step.params_hash)}</span>
              <span>代码版本 {step.code_version || '—'}</span>
              <span>输出哈希 {shortHash(step.output_hash)}</span>
              <span>开始 {formatBj(step.started_at)}</span>
              <span>结束 {formatBj(step.finished_at)}</span>
            </div>
            {step.reuse_label && <p className="mt-1 text-foreground">{step.reuse_label}{step.reused_from ? `，来源 ${step.reused_from}` : ''}</p>}
            {step.error && <p className="mt-1 text-red-400">{step.error}</p>}
          </div>
        ))}
      </div>

      <div>
        <h3 className="text-xs font-medium">信号 {detail.signals_count}</h3>
        {detail.signals.length === 0 ? (
          <p className="mt-1 text-[11px] text-muted">这次运行没有信号摘要。</p>
        ) : (
          <ul className="mt-1 max-h-40 space-y-1 overflow-y-auto text-[11px] text-secondary">
            {detail.signals.map((signal, index) => (
              <li key={`${signal.strategy_id}-${signal.symbol}-${index}`}>
                {signal.strategy_id} · {signal.symbol} · {signal.as_of} · {signal.snapshot_id}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div>
        <h3 className="text-xs font-medium">报告</h3>
        {detail.report_available && report ? (
          <div className="mt-1 space-y-1 text-[11px] text-secondary">
            <p>报告 {report.report_id} · 快照 {report.snapshot_id}</p>
            <p>{report.fee_disclosure?.note}</p>
            <p>指标门槛 {report.metric_thresholds?.note || '未设置'}</p>
            <p>订单 {report.orders?.length ?? 0} 笔。结果停在研究报告。</p>
            {report.backtest_scope_note && <p>{report.backtest_scope_note}</p>}
            {report.t_plus_note && <p>{report.t_plus_note}</p>}
            {report.lot_size_note && <p>{report.lot_size_note}</p>}
          </div>
        ) : (
          <p className="mt-1 text-[11px] text-muted">
            {detail.steps.find(step => step.step === 'report')?.error || '报告尚未生成'}
          </p>
        )}
      </div>
    </section>
  )
}

const extension: FrontendExtension = {
  id: 'quant.ops',
  apiVersion: 1,
  routes: [
    { id: 'quant-ops-pipeline', path: '/pipeline', component: PipelinePage },
  ],
  navigation: [
    {
      id: 'quant-ops-pipeline',
      routeId: 'quant-ops-pipeline',
      label: '流水线运行台',
      icon: Workflow,
      order: 80,
    },
  ],
}

export default extension
