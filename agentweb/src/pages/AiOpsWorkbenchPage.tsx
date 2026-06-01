import { useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { format } from 'date-fns'
import ThemeToggle from '../components/ThemeToggle'
import { useChatStore } from '../store'
import {
  type AiOpsEvidenceItem,
  type AiOpsGpuItem,
  type AiOpsIncident,
  type AiOpsResourceItem,
  type AiOpsServer,
  fetchPrometheusGpus,
  fetchPrometheusEvidence,
  fetchPrometheusResources,
  fetchServerStatus,
  listAiOpsServers,
  listAiOpsIncidents,
} from '../utils/api'
import logoUrl from '../icons/logo.svg'
import styles from './AiOpsWorkbenchPage.module.css'

type Severity = 'critical' | 'warning' | 'info'
type WorkbenchTab = 'overview' | 'servers' | 'resources' | 'rca' | 'topology' | 'slo' | 'runbooks' | 'approvals'

const tabLabels: Record<WorkbenchTab, string> = {
  overview: '态势总览',
  servers: '服务器状态',
  resources: '资源态势',
  rca: 'RCA 报告',
  topology: '拓扑视图',
  slo: 'SLO/错误预算',
  runbooks: 'Runbook',
  approvals: '审批流',
}

const timeline = [
  { at: 'T+00', type: 'alert', title: '收到事故', meta: '已从 Alertmanager 告警归一化' },
  { at: 'T+01', type: 'metric', title: '请求 Prometheus 证据', meta: '通过 AIOps 后端执行只读查询' },
  { at: 'T+03', type: 'change', title: '变更关联待接入', meta: '等待发布/变更数据源连接器' },
  { at: 'T+05', type: 'log', title: '日志聚类待接入', meta: '等待日志数据源连接器' },
  { at: 'T+08', type: 'runbook', title: 'Runbook 候选动作待确认', meta: '高风险动作执行前需要人工审批' },
]

const runbooks = [
  { name: 'checkout 回滚', status: '等待审批', step: '3/5', duration: '06m 24s' },
  { name: '扩容 payment 实例', status: '预检通过', step: '2/4', duration: '02m 10s' },
  { name: '清理 inventory 缓存', status: '已完成', step: '4/4', duration: '01m 45s' },
]

const approvals = [
  { title: '回滚服务到上一个版本', risk: '中', requester: '虚拟 SRE', status: '待审批' },
  { title: 'Deployment 扩容 2 个副本', risk: '低', requester: 'SRE 值班', status: '已批准' },
]

const topologyNodes = [
  { name: 'gateway', x: 14, y: 40, state: 'ok' },
  { name: 'checkout', x: 38, y: 40, state: 'bad' },
  { name: 'payment', x: 62, y: 26, state: 'warn' },
  { name: 'inventory', x: 62, y: 56, state: 'ok' },
  { name: 'postgres', x: 84, y: 40, state: 'ok' },
]

function severityKind(severity: string): Severity {
  const value = severity.toLowerCase()
  if (value.includes('critical') || value === 'p1') return 'critical'
  if (value.includes('warn') || value === 'p2') return 'warning'
  return 'info'
}

function severityText(severity: string) {
  const kind = severityKind(severity)
  return kind === 'critical' ? 'P1' : kind === 'warning' ? 'P2' : 'P3'
}

function incidentTime(incident: AiOpsIncident) {
  const startsAt = incident.alerts?.[0]?.starts_at
  const raw = startsAt || incident.received_at
  const parsed = raw ? new Date(raw) : null
  return parsed && !Number.isNaN(parsed.getTime()) ? parsed.getTime() : Date.now()
}

function displayLabel(label: string) {
  const labels: Record<string, string> = {
    '5xx rate': '5xx 错误率',
    'P99 latency': 'P99 延迟',
    'CPU usage': 'CPU 使用',
    'Service up': '服务存活',
    CPU: 'CPU',
    Memory: '内存',
    GPU: 'GPU',
    'GPU Memory': 'GPU 显存',
    Storage: '存储',
    'Pod Restarts': 'Pod 重启',
    Load1: '1分钟负载',
    Containers: '容器数',
  }
  return labels[label] || label
}

function displayStatus(status: string) {
  const statuses: Record<string, string> = {
    firing: '告警中',
    resolved: '已恢复',
    triaging: '诊断中',
    mitigated: '已缓解',
    unknown: '未知',
  }
  return statuses[status] || status
}

function displayRisk(risk: string) {
  const risks: Record<string, string> = {
    Normal: '正常',
    Watch: '需要观察',
    'Capacity risk': '容量风险',
    'No matching Prometheus series': 'Prometheus 无匹配指标',
    'High memory footprint': '内存占用偏高',
    'CPU saturation possible': 'CPU 可能饱和',
    'Recent restarts detected': '检测到近期重启',
  }
  return risks[risk] || risk
}

export default function AiOpsWorkbenchPage() {
  const navigate = useNavigate()
  const { auth, profile, health, logout } = useChatStore()
  const [incidents, setIncidents] = useState<AiOpsIncident[]>([])
  const [incidentsLoading, setIncidentsLoading] = useState(true)
  const [activeIncidentId, setActiveIncidentId] = useState<string>('')
  const [evidence, setEvidence] = useState<AiOpsEvidenceItem[]>([])
  const [resources, setResources] = useState<AiOpsResourceItem[]>([])
  const [gpus, setGpus] = useState<AiOpsGpuItem[]>([])
  const [servers, setServers] = useState<AiOpsServer[]>([])
  const [activeServer, setActiveServer] = useState('')
  const [serverStatus, setServerStatus] = useState<AiOpsResourceItem[]>([])
  const [evidenceLoading, setEvidenceLoading] = useState(false)
  const [resourcesLoading, setResourcesLoading] = useState(false)
  const [resourceUpdatedAt, setResourceUpdatedAt] = useState<number | null>(null)
  const [tab, setTab] = useState<WorkbenchTab>('overview')

  useEffect(() => {
    let cancelled = false
    async function load() {
      if (!auth.username) return
      setIncidentsLoading(true)
      const rows = await listAiOpsIncidents(auth.username, 100)
      if (cancelled) return
      setIncidents(rows)
      setActiveIncidentId((current) => current || rows[0]?.id || '')
      setIncidentsLoading(false)
    }
    load()
    const timer = setInterval(load, 30000)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [auth.username])

  useEffect(() => {
    let cancelled = false
    async function loadServers() {
      if (!auth.username) return
      const rows = await listAiOpsServers(auth.username)
      if (cancelled) return
      setServers(rows)
      setActiveServer((current) => current || rows[0]?.host || '')
    }
    loadServers()
    const timer = setInterval(loadServers, 30000)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [auth.username])

  const activeIncident = useMemo(
    () => incidents.find((incident) => incident.id === activeIncidentId) ?? incidents[0],
    [activeIncidentId, incidents],
  )

  useEffect(() => {
    let cancelled = false
    async function loadPrometheus() {
      if (!auth.username) {
        setEvidence([])
        setResources([])
        return
      }
      const service = activeIncident?.service || '__all__'
      setEvidenceLoading(true)
      setResourcesLoading(true)
      const [evidenceRows, resourceRows, gpuRows] = await Promise.all([
        fetchPrometheusEvidence(auth.username, service, '5m'),
        fetchPrometheusResources(auth.username, service, '5m'),
        fetchPrometheusGpus(auth.username, activeServer),
      ])
      if (cancelled) return
      setEvidence(evidenceRows)
      setResources(resourceRows)
      setGpus(gpuRows)
      setResourceUpdatedAt(Date.now())
      setEvidenceLoading(false)
      setResourcesLoading(false)
    }
    loadPrometheus()
    const timer = setInterval(loadPrometheus, 15000)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [auth.username, activeIncident?.service, activeIncident?.id, activeServer])

  useEffect(() => {
    let cancelled = false
    async function loadServerStatus() {
      if (!auth.username || !activeServer) {
        setServerStatus([])
        return
      }
      const rows = await fetchServerStatus(auth.username, activeServer)
      if (!cancelled) setServerStatus(rows)
    }
    loadServerStatus()
    const timer = setInterval(loadServerStatus, 15000)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [auth.username, activeServer])

  const healthOk = health.status === 'ok' || health.status === 'healthy'
  const p1Count = incidents.filter((incident) => severityKind(incident.severity) === 'critical').length
  const firingCount = incidents.filter((incident) => incident.status === 'firing').length

  return (
    <div className={styles.root}>
      <header className={styles.header}>
        <button className={styles.brand} onClick={() => navigate('/aiops')} title="AiOpsClaw">
          <span className={styles.logoBox}><img src={logoUrl} width={34} height={34} alt="AiOpsClaw" /></span>
          <span className={styles.brandText}>AiOpsClaw</span>
        </button>
        <nav className={styles.nav}>
          <button className={styles.navItem} onClick={() => navigate('/chat')}>诊断对话</button>
          <button className={`${styles.navItem} ${styles.navActive}`}>AIOps 工作台</button>
          <button className={styles.navItem} onClick={() => navigate('/files')}>工作区</button>
        </nav>
        <div className={styles.headerSpacer} />
        <span className={`${styles.liveBadge} ${healthOk ? styles.good : styles.bad}`}>
          <span className={styles.liveDot} />
          {healthOk ? '后端在线' : '后端离线'}
        </span>
        <ThemeToggle />
        <button className={styles.userButton} title={profile?.user_id || auth.username || ''}>
          {(profile?.display_name || auth.username || 'A').slice(0, 1).toUpperCase()}
        </button>
        <button className={styles.iconButton} onClick={() => { logout(); navigate('/login', { replace: true }) }} title="退出">
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
            <path d="M6 2H3a1 1 0 00-1 1v10a1 1 0 001 1h3M11 11l3-3-3-3M14 8H6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
        </button>
      </header>

      <main className={styles.shell}>
        <section className={styles.heroBand}>
          <div>
            <p className={styles.eyebrow}>AIOps 指挥中心</p>
            <h1>事故态势、证据链、RCA 与受控处置</h1>
          </div>
            <div className={styles.kpis}>
              <div><span>未关闭 P1</span><strong>{p1Count}</strong></div>
              <div><span>告警中</span><strong>{firingCount}</strong></div>
              <div><span>事故总数</span><strong>{incidents.length}</strong></div>
              <div><span>资源信号</span><strong>{resources.length}</strong></div>
            </div>
        </section>

        <section className={styles.layout}>
          <aside className={styles.incidentPane}>
            <div className={styles.sectionHead}>
              <div>
                <h2>事故列表</h2>
                <p>来自 /v1/aiops/incidents</p>
              </div>
              <span>{incidentsLoading ? '...' : incidents.length}</span>
            </div>
            <div className={styles.incidentList}>
              {incidentsLoading && <div className={styles.emptyPanel}>正在加载事故...</div>}
              {!incidentsLoading && incidents.length === 0 && (
                <div className={styles.emptyPanel}>暂无事故。接入 Alertmanager webhook 后，这里会显示真实事故。</div>
              )}
              {incidents.map((incident) => (
                <button
                  key={incident.id}
                  className={`${styles.incidentItem} ${incident.id === activeIncidentId ? styles.selected : ''}`}
                  onClick={() => setActiveIncidentId(incident.id)}
                >
                  <div className={styles.incidentTopline}>
                    <span className={`${styles.severity} ${styles[severityKind(incident.severity)]}`}>{severityText(incident.severity)}</span>
                    <span className={styles.service}>{incident.service}</span>
                    <span className={styles.time}>{format(incidentTime(incident), 'HH:mm')}</span>
                  </div>
                  <strong>{incident.title}</strong>
                  <p>{incident.common_annotations?.description || incident.common_annotations?.summary || incident.source || 'AIOps 事故'}</p>
                  <div className={styles.incidentFoot}>
                    <span>{displayStatus(incident.status)}</span>
                    <span>{incident.id}</span>
                  </div>
                </button>
              ))}
            </div>
          </aside>

          <section className={styles.mainPane}>
            <AlwaysOnResourceStrip
              resources={resources}
              gpus={gpus}
              servers={servers}
              activeServer={activeServer}
              onServerChange={setActiveServer}
              loading={resourcesLoading}
              service={activeIncident?.service}
              updatedAt={resourceUpdatedAt}
              onOpen={() => setTab('resources')}
            />

            <div className={styles.tabs}>
              {(Object.keys(tabLabels) as WorkbenchTab[]).map((key) => (
                <button
                  key={key}
                  className={`${styles.tab} ${tab === key ? styles.tabActive : ''}`}
                  onClick={() => setTab(key)}
                >
                  {tabLabels[key]}
                </button>
              ))}
            </div>

            {tab === 'overview' && (
              <div className={styles.overviewGrid}>
                <Panel title="告警时间线" subtitle={activeIncident?.id || '暂无选中事故'}>
                  <div className={styles.timeline}>
                    {timeline.map((item) => (
                      <div className={styles.timelineItem} key={`${item.at}-${item.title}`}>
                        <span className={`${styles.timelineIcon} ${styles[item.type]}`}>{item.at}</span>
                        <div>
                          <strong>{item.title}</strong>
                          <p>{item.meta}</p>
                        </div>
                      </div>
                    ))}
                  </div>
                </Panel>

                <Panel title="证据面板" subtitle={activeIncident ? `Prometheus · ${activeIncident.service}` : 'Prometheus'}>
                  <EvidenceGrid evidence={evidence} loading={evidenceLoading} service={activeIncident?.service} />
                </Panel>

                <Panel title="AI 归因摘要" subtitle={activeIncident ? `服务 ${activeIncident.service}` : '等待事故'}>
                  <div className={styles.rcaSummary}>
                    <strong>{activeIncident ? `${activeIncident.service}: ${activeIncident.title}` : '请选择一个事故开始 RCA。'}</strong>
                    <p>后端已经接入 Prometheus 指标证据和服务资源态势。下一步可以继续接入日志、发布变更和链·追踪数据源。</p>
                    <button onClick={() => setTab('rca')}>查看 RCA 报告</button>
                  </div>
                </Panel>

                <Panel title="资源说明" subtitle={activeIncident ? `当前监控服务 · ${activeIncident.service}` : '服务'}>
                  <div className={styles.rcaSummary}>
                    <strong>CPU、GPU、内存和存储已经固定在上方常驻展示。</strong>
                    <p>这些资源指标每 15 秒刷新一次。选择左侧不同事故后，资源态势会自动切换到对应服务。</p>
                    <button onClick={() => setTab('resources')}>查看资源详情</button>
                  </div>
                </Panel>
              </div>
            )}

            {tab === 'servers' && (
              <Panel title="服务器状态" subtitle={activeServer || '请选择服务器'}>
                <ServerStatusView
                  servers={servers}
                  activeServer={activeServer}
                  onServerChange={setActiveServer}
                  status={serverStatus}
                  gpus={gpus}
                  loading={resourcesLoading}
                />
              </Panel>
            )}

            {tab === 'resources' && (
              <Panel title="服务资源态势" subtitle={activeIncident ? `Prometheus · ${activeIncident.service}` : 'Prometheus'}>
                <ResourcePosture resources={resources} loading={resourcesLoading} service={activeIncident?.service} />
                <GpuGrid gpus={gpus} loading={resourcesLoading} />
              </Panel>
            )}
            {tab === 'rca' && <RcaReport incident={activeIncident} evidence={evidence} />}
            {tab === 'topology' && <TopologyView />}
            {tab === 'slo' && <BudgetView />}
            {tab === 'runbooks' && <RunbookView />}
            {tab === 'approvals' && <ApprovalView />}
          </section>
        </section>
      </main>
    </div>
  )
}

function EvidenceGrid({
  evidence,
  loading,
  service,
}: {
  evidence: AiOpsEvidenceItem[]
  loading: boolean
  service?: string
}) {
  if (loading) return <div className={styles.emptyPanel}>正在查询 Prometheus： {service}...</div>
  if (!service) return <div className={styles.emptyPanel}>请选择一个事故后查询 Prometheus 证据。</div>
  if (evidence.length === 0) return <div className={styles.emptyPanel}>Prometheus 暂无证据数据：{service}</div>
  return (
    <div className={styles.evidenceGrid}>
      {evidence.map((item) => (
        <div className={`${styles.evidenceItem} ${styles[item.state]}`} key={item.label} title={item.query}>
          <span>{displayLabel(item.label)}</span>
          <strong>{item.value}</strong>
          <em>{item.ok ? 'Prometheus' : item.error || '查询失败'}</em>
        </div>
      ))}
    </div>
  )
}

function AlwaysOnResourceStrip({
  resources,
  gpus,
  servers,
  activeServer,
  onServerChange,
  loading,
  service,
  updatedAt,
  onOpen,
}: {
  resources: AiOpsResourceItem[]
  gpus: AiOpsGpuItem[]
  servers: AiOpsServer[]
  activeServer: string
  onServerChange: (host: string) => void
  loading: boolean
  service?: string
  updatedAt: number | null
  onOpen: () => void
}) {
  const primary = ['CPU', 'Memory', 'Storage', 'Pod Restarts']
    .map((label) => resources.find((item) => item.label === label))
    .filter(Boolean) as AiOpsResourceItem[]
  const cards = primary.length > 0 ? primary : resources.slice(0, 6)
  const busyGpus = gpus.filter((gpu) => (gpu.util ?? 0) >= 75).length
  const highMemoryGpus = gpus.filter((gpu) => (gpu.memory_ratio ?? 0) >= 0.9).length
  return (
    <section className={styles.alwaysResource}>
      <div className={styles.alwaysResourceHead}>
        <div>
          <h2>资源态势常驻监控</h2>
          <p>{activeServer ? `当前服务器：${activeServer}` : service ? `当前服务：${service}` : '当前范围：全部服务'}</p>
        </div>
        <div className={styles.alwaysResourceActions}>
          <select value={activeServer} onChange={(event) => onServerChange(event.target.value)}>
            <option value="">全部服务器</option>
            {servers.map((server) => (
              <option value={server.host} key={server.host}>{server.name}</option>
            ))}
          </select>
          <span>{loading ? '刷新中...' : updatedAt ? `更新于 ${format(updatedAt, 'HH:mm:ss')}` : '等待数据'}</span>
          <button onClick={onOpen}>详情</button>
        </div>
      </div>
      {cards.length === 0 && (
        <div className={styles.resourceStripEmpty}>{loading ? '正在查询资源指标...' : 'Prometheus 暂无资源数据，请确认 cAdvisor、DCGM Exporter、kube-state-metrics 或存储指标已接入。'}</div>
      )}
      {cards.length > 0 && (
        <div className={styles.resourceStripGrid}>
          {gpus.length > 0 && (
            <>
              <div className={`${styles.resourceStripCard} ${busyGpus > 0 ? styles.warn : styles.good}`}>
                <span>GPU 忙碌</span>
                <strong>{busyGpus}/{gpus.length}</strong>
                <em>{busyGpus > 0 ? '需要观察' : '正常'}</em>
              </div>
              <div className={`${styles.resourceStripCard} ${highMemoryGpus > 0 ? styles.bad : styles.good}`}>
                <span>显存高水位</span>
                <strong>{highMemoryGpus}/{gpus.length}</strong>
                <em>{highMemoryGpus > 0 ? '容量风险' : '正常'}</em>
              </div>
            </>
          )}
          {cards.map((item) => (
            <div className={`${styles.resourceStripCard} ${styles[item.state]}`} key={item.label} title={item.query}>
              <span>{displayLabel(item.label)}</span>
              <strong>{item.value}</strong>
              <em>{item.ok ? displayRisk(item.risk) : '查询失败'}</em>
            </div>
          ))}
        </div>
      )}
      <GpuGrid gpus={gpus} loading={loading} compact />
    </section>
  )
}

function ServerStatusView({
  servers,
  activeServer,
  onServerChange,
  status,
  gpus,
  loading,
}: {
  servers: AiOpsServer[]
  activeServer: string
  onServerChange: (host: string) => void
  status: AiOpsResourceItem[]
  gpus: AiOpsGpuItem[]
  loading: boolean
}) {
  return (
    <div className={styles.serverView}>
      <div className={styles.serverToolbar}>
        <label>
          <span>服务器</span>
          <select value={activeServer} onChange={(event) => onServerChange(event.target.value)}>
            <option value="">请选择服务器</option>
            {servers.map((server) => (
              <option value={server.host} key={server.host}>{server.name}</option>
            ))}
          </select>
        </label>
        <div className={styles.serverChips}>
          {servers.map((server) => (
            <button
              key={server.host}
              className={server.host === activeServer ? styles.serverChipActive : ''}
              onClick={() => onServerChange(server.host)}
            >
              {server.host}
            </button>
          ))}
        </div>
      </div>
      {!activeServer && <div className={styles.emptyPanel}>请选择一台服务器查看 CPU、内存、磁盘、容器和 GPU 状态。</div>}
      {activeServer && (
        <>
          <div className={styles.resourceGrid}>
            {status.map((item) => (
              <div className={`${styles.resourceCard} ${styles[item.state]}`} key={item.label} title={item.query}>
                <div className={styles.resourceCardTop}>
                  <span>{displayLabel(item.label)}</span>
                  <em>{item.ok ? displayRisk(item.risk) : '查询失败'}</em>
                </div>
                <strong>{item.value}</strong>
                <p>{item.ok ? displayRisk(item.risk) : item.error || 'Prometheus 查询失败'}</p>
              </div>
            ))}
          </div>
          <GpuGrid gpus={gpus} loading={loading} />
        </>
      )}
    </div>
  )
}

function GpuGrid({ gpus, loading, compact = false }: { gpus: AiOpsGpuItem[]; loading: boolean; compact?: boolean }) {
  if (loading && gpus.length === 0) return null
  if (gpus.length === 0) return <div className={styles.resourceStripEmpty}>暂无 GPU 单卡数据，请确认 DCGM Exporter 已接入 Prometheus。</div>
  return (
    <div className={compact ? styles.gpuGridCompact : styles.gpuGrid}>
      {gpus.map((gpu) => (
        <div className={`${styles.gpuCard} ${styles[gpu.state]}`} key={gpu.uuid || gpu.gpu}>
          <div className={styles.gpuCardHead}>
            <strong>GPU {gpu.gpu}</strong>
            <span>{gpu.device}</span>
          </div>
          <p>{gpu.model}</p>
          <div className={styles.gpuMetrics}>
            <div><span>实时算力</span><strong>{gpu.util_text}</strong></div>
            <div><span>5分钟峰值</span><strong>{gpu.util_peak_text}</strong></div>
            <div><span>显存</span><strong>{gpu.memory_text}</strong></div>
            <div><span>显存率</span><strong>{gpu.memory_percent_text}</strong></div>
            <div><span>温度</span><strong>{gpu.temperature_text}</strong></div>
            <div><span>功耗</span><strong>{gpu.power_text}</strong></div>
          </div>
          <em>{displayRisk(gpu.risk)}</em>
        </div>
      ))}
    </div>
  )
}

function ResourcePosture({
  resources,
  loading,
  service,
  compact = false,
}: {
  resources: AiOpsResourceItem[]
  loading: boolean
  service?: string
  compact?: boolean
}) {
  if (loading) return <div className={styles.emptyPanel}>正在查询资源指标： {service}...</div>
  if (!service) return <div className={styles.emptyPanel}>请选择一个事故后查看服务资源。</div>
  if (resources.length === 0) return <div className={styles.emptyPanel}>暂无 CPU/GPU/内存/存储指标：{service}</div>
  const highRisk = resources.filter((item) => item.state === 'bad' || item.state === 'warn')
  return (
    <div className={compact ? styles.resourceCompact : styles.resourcePosture}>
      <div className={styles.resourceSummary}>
        <div>
          <span>服务</span>
          <strong>{service}</strong>
        </div>
        <div>
          <span>风险信号</span>
          <strong>{highRisk.length}</strong>
        </div>
        <div>
          <span>数据源</span>
          <strong>Prometheus</strong>
        </div>
      </div>
      <div className={styles.resourceGrid}>
        {resources.map((item) => (
          <div className={`${styles.resourceCard} ${styles[item.state]}`} key={item.label} title={item.query}>
            <div className={styles.resourceCardTop}>
              <span>{displayLabel(item.label)}</span>
              <em>{item.ok ? displayRisk(item.risk) : '查询失败'}</em>
            </div>
            <strong>{item.value}</strong>
            <p>{item.ok ? displayRisk(item.risk) : item.error || 'Prometheus 查询失败'}</p>
          </div>
        ))}
      </div>
    </div>
  )
}

function Panel({ title, subtitle, children }: { title: string; subtitle?: string; children: ReactNode }) {
  return (
    <article className={styles.panel}>
      <div className={styles.panelHead}>
        <div>
          <h3>{title}</h3>
          {subtitle && <p>{subtitle}</p>}
        </div>
      </div>
      {children}
    </article>
  )
}

function RcaReport({ incident, evidence }: { incident?: AiOpsIncident; evidence: AiOpsEvidenceItem[] }) {
  return (
    <div className={styles.report}>
      <Panel title="RCA 报告" subtitle={incident?.id || '暂无选中事故'}>
        <div className={styles.reportHero}>
          <span className={`${styles.severity} ${styles[severityKind(incident?.severity || 'info')]}`}>{severityText(incident?.severity || 'info')}</span>
          <div>
            <h2>{incident?.title || '暂无选中事故'}</h2>
            <p>{incident ? `${incident.service} · 状态 ${displayStatus(incident.status)}` : '请从左侧事故列表选择一个事故。'}</p>
          </div>
        </div>
        <div className={styles.reportColumns}>
          <section>
            <h4>结论</h4>
            <p>RCA 会结合事故上下文、实时 Prometheus 证据，以及后续接入的日志/变更连接器。</p>
          </section>
          <section>
            <h4>指标证据</h4>
            <p>{evidence.length ? evidence.map((item) => `${displayLabel(item.label)}: ${item.value}`).join('; ') : '暂无 Prometheus 证据。'}</p>
          </section>
          <section>
            <h4>建议动作</h4>
            <p>当证据置信度达到阈值后，生成 Runbook 处置建议并进入审批。</p>
          </section>
        </div>
      </Panel>
    </div>
  )
}

function TopologyView() {
  return (
    <Panel title="拓扑视图" subtitle="服务依赖与影响范围">
      <div className={styles.topology}>
        <svg viewBox="0 0 100 70" className={styles.edges} aria-hidden="true">
          <path d="M18 40H34" />
          <path d="M42 38L58 28" />
          <path d="M42 43L58 56" />
          <path d="M66 28L80 38" />
          <path d="M66 56L80 43" />
        </svg>
        {topologyNodes.map((node) => (
          <div
            key={node.name}
            className={`${styles.topologyNode} ${styles[node.state]}`}
            style={{ left: `${node.x}%`, top: `${node.y}%` }}
          >
            <span />
            {node.name}
          </div>
        ))}
      </div>
    </Panel>
  )
}

function BudgetView({ compact = false }: { compact?: boolean }) {
  return (
    <div className={compact ? styles.budgetCompact : styles.budgetPage}>
      <div className={styles.budgetRing}>
        <svg viewBox="0 0 120 120">
          <circle cx="60" cy="60" r="48" />
          <circle cx="60" cy="60" r="48" pathLength="100" strokeDasharray="68 100" />
        </svg>
        <div><strong>68%</strong><span>剩余</span></div>
      </div>
      <div className={styles.budgetMetrics}>
        <div><span>可用性 SLO</span><strong>99.90%</strong></div>
        <div><span>当前燃烧率</span><strong>14.2x</strong></div>
        <div><span>预计耗尽时间</span><strong>3h 12m</strong></div>
      </div>
    </div>
  )
}

function RunbookView() {
  return (
    <Panel title="Runbook 执行记录" subtitle="带审批门禁的受控自动化">
      <div className={styles.table}>
        {runbooks.map((runbook) => (
          <div className={styles.tableRow} key={runbook.name}>
            <strong>{runbook.name}</strong>
            <span>{runbook.status}</span>
            <span>{runbook.step}</span>
            <span>{runbook.duration}</span>
          </div>
        ))}
      </div>
    </Panel>
  )
}

function ApprovalView() {
  return (
    <Panel title="审批流" subtitle="高风险动作需要人工审批">
      <div className={styles.approvals}>
        {approvals.map((approval) => (
          <div className={styles.approvalItem} key={approval.title}>
            <div>
              <strong>{approval.title}</strong>
              <p>{approval.requester} · 风险 {approval.risk}</p>
            </div>
            <span className={approval.status === '待审批' ? styles.pending : styles.approved}>{approval.status}</span>
          </div>
        ))}
      </div>
    </Panel>
  )
}

