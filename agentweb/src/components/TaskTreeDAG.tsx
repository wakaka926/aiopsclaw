import { useMemo } from 'react'
import {
  ReactFlow,
  Background,
  Controls,
  MiniMap,
  Node,
  Edge,
  useNodesState,
  useEdgesState,
  NodeProps,
  Handle,
  Position,
  MarkerType,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import dagre from 'dagre'
import { TaskNode } from '../types/orchestrator'
import styles from './TaskTreeDAG.module.css'

const NODE_WIDTH = 180
const NODE_HEIGHT = 60

const STATUS_CONFIG: Record<string, { bg: string; border: string; label: string }> = {
  pending: { bg: '#1a1a2e', border: '#3a3a5c', label: 'pending' },
  in_progress: { bg: '#0a2a4a', border: '#1890ff', label: 'running' },
  done: { bg: '#0a2e1a', border: '#22c55e', label: 'done' },
  failed: { bg: '#2e0a0a', border: '#ef4444', label: 'failed' },
  cancelled: { bg: '#1a1a2e', border: '#6b7280', label: 'cancelled' },
}

const NODE_TYPE_ICONS: Record<string, string> = {
  auto_task: '⚡',
  human_gate: '👤',
  conditional: '🔀',
}

function TaskNodeComponent({ data }: NodeProps) {
  const d = data as Record<string, unknown>
  const cfg = STATUS_CONFIG[d.status as string] || STATUS_CONFIG.pending
  const icon = NODE_TYPE_ICONS[d.nodeType as string] || '⚡'
  return (
    <div
      className={styles.node}
      style={{
        background: cfg.bg,
        borderColor: cfg.border,
        width: NODE_WIDTH,
        minHeight: NODE_HEIGHT,
      }}
      title={`${data.instruction || ''}\n${data.resultSummary ? `→ ${data.resultSummary}` : ''}${data.error ? `\n✗ ${data.error}` : ''}`}
    >
      <Handle type="target" position={Position.Left} style={{ background: '#555' }} />
      <div className={styles.nodeContent}>
        <span className={styles.nodeIcon}>{icon}</span>
        <span className={styles.nodeLabel}>{data.label as string}</span>
      </div>
      {data.status === 'in_progress' && <span className={styles.spinner} />}
      {data.nodeType === 'human_gate' && <span className={styles.gateBadge}>审批</span>}
      <Handle type="source" position={Position.Right} style={{ background: '#555' }} />
    </div>
  )
}

const nodeTypes = { taskNode: TaskNodeComponent }

interface Props {
  nodes: TaskNode[]
}

export default function TaskTreeDAG({ nodes: taskNodes }: Props) {
  const { reactFlowNodes, reactFlowEdges } = useMemo(() => {
    if (!taskNodes.length) return { reactFlowNodes: [], reactFlowEdges: [] }

    const dagreGraph = new dagre.graphlib.Graph()
    dagreGraph.setDefaultEdgeLabel(() => ({}))
    dagreGraph.setGraph({ rankdir: 'LR', nodesep: 40, ranksep: 80 })

    const flowNodes: Node[] = taskNodes.map((tn) => {
      dagreGraph.setNode(tn.id, { width: NODE_WIDTH, height: NODE_HEIGHT })
      return {
        id: tn.id,
        type: 'taskNode',
        position: { x: 0, y: 0 },
        data: {
          label: tn.instruction.length > 30 ? tn.instruction.slice(0, 28) + '…' : tn.instruction,
          status: tn.status,
          nodeType: tn.node_type,
          resultSummary: tn.result_summary,
          error: tn.error,
        },
      }
    })

    const flowEdges: Edge[] = []
    const addedEdges = new Set<string>()

    for (const tn of taskNodes) {
      for (const dep of tn.depends_on) {
        const key = `${dep}-${tn.id}`
        if (!addedEdges.has(key)) {
          addedEdges.add(key)
          flowEdges.push({
            id: key,
            source: dep,
            target: tn.id,
            animated: true,
            style: { stroke: '#4a5568', strokeWidth: 2 },
            markerEnd: { type: MarkerType.ArrowClosed, color: '#4a5568' },
          })
        }
      }
      for (const dep of tn.soft_depends_on) {
        const key = `soft-${dep}-${tn.id}`
        if (!addedEdges.has(key)) {
          addedEdges.add(key)
          flowEdges.push({
            id: key,
            source: dep,
            target: tn.id,
            animated: false,
            style: { stroke: '#6b7280', strokeWidth: 1.5, strokeDasharray: '5 5' },
            markerEnd: { type: MarkerType.ArrowClosed, color: '#6b7280' },
          })
        }
      }
    }

    dagre.layout(dagreGraph)
    for (const node of flowNodes) {
      const pos = dagreGraph.node(node.id)
      node.position = {
        x: pos.x - NODE_WIDTH / 2,
        y: pos.y - NODE_HEIGHT / 2,
      }
    }

    return { reactFlowNodes: flowNodes, reactFlowEdges: flowEdges }
  }, [taskNodes])

  const [flowNodes, setFlowNodes, onNodesChange] = useNodesState(reactFlowNodes)
  const [flowEdges, setFlowEdges, onEdgesChange] = useEdgesState(reactFlowEdges)

  // Sync when taskNodes change
  if (JSON.stringify(flowNodes.map(n => n.id).sort()) !== JSON.stringify(reactFlowNodes.map(n => n.id).sort())) {
    // Use setTimeout to avoid setState during render
    setTimeout(() => {
      setFlowNodes(reactFlowNodes)
      setFlowEdges(reactFlowEdges)
    }, 0)
  }

  return (
    <div className={styles.container}>
      {taskNodes.length === 0 ? (
        <div className={styles.empty}>等待任务分配…</div>
      ) : (
        <ReactFlow
          nodes={flowNodes}
          edges={flowEdges}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          nodeTypes={nodeTypes}
          fitView
          minZoom={0.3}
          maxZoom={2}
          attributionPosition="bottom-left"
        >
          <Background color="#333" gap={16} />
          <Controls showInteractive={false} className={styles.controls} />
          <MiniMap
            nodeColor={(n) => {
              const s = (n.data as Record<string, unknown>)?.status as string
              return STATUS_CONFIG[s]?.bg || '#1a1a2e'
            }}
            maskColor="rgba(0,0,0,0.6)"
            className={styles.minimap}
          />
        </ReactFlow>
      )}
    </div>
  )
}
