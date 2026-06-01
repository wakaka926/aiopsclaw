import { useState, ReactNode, isValidElement } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import rehypeHighlight from 'rehype-highlight'
import 'highlight.js/styles/atom-one-dark.css'
import { Message, ToolCallState } from '../types/index'
import { writeText } from '../utils/clipboard'
import styles from './MessageBubble.module.css'

function formatTime(ts: number) {
  return new Date(ts).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
}

function isJsonString(str: string) {
  const trimmed = str.trim()
  return (trimmed.startsWith('{') || trimmed.startsWith('[')) && trimmed.length > 2
}

function extractText(node: ReactNode): string {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(extractText).join('')
  if (isValidElement(node)) {
    return extractText((node.props as { children?: ReactNode }).children)
  }
  return ''
}

function CopyButton({ text, className }: { text: string; className?: string }) {
  const [copied, setCopied] = useState(false)

  const onClick = async () => {
    const ok = await writeText(text)
    if (ok) {
      setCopied(true)
      setTimeout(() => setCopied(false), 1800)
    }
  }

  return (
    <button
      type="button"
      className={`${styles.copyBtn} ${copied ? styles.copied : ''} ${className ?? ''}`}
      onClick={onClick}
      aria-label={copied ? '已复制' : '复制'}
    >
      {copied ? '已复制' : '复制'}
    </button>
  )
}

function CodeBlock({ children, ...props }: { children?: ReactNode } & React.HTMLAttributes<HTMLPreElement>) {
  const text = extractText(children)
  return (
    <pre {...props} className={styles.codeWrap}>
      <CopyButton text={text} className={styles.blockCopy} />
      {children}
    </pre>
  )
}

function ContentRenderer({ content, isUser }: { content: string; isUser: boolean }) {
  if (isUser) return <span style={{ whiteSpace: 'pre-wrap' }}>{content}</span>

  if (isJsonString(content)) {
    try {
      const parsed = JSON.parse(content)
      const pretty = JSON.stringify(parsed, null, 2)
      return (
        <pre className={styles.codeWrap} style={{ margin: 0, fontFamily: 'var(--font-mono)', fontSize: '0.82em', whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
          <CopyButton text={pretty} className={styles.blockCopy} />
          {pretty}
        </pre>
      )
    } catch {
      // fall through to markdown
    }
  }

  return (
    <div className="md-content">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeHighlight]}
        components={{ pre: CodeBlock as never }}
      >
        {content}
      </ReactMarkdown>
    </div>
  )
}

function AskUserCard({ tool, onReply }: { tool: ToolCallState; onReply?: (text: string) => void }) {
  const [responded, setResponded] = useState(false)
  const [selected, setSelected] = useState('')

  const handleSelect = (option: string) => {
    if (responded) return
    setResponded(true)
    setSelected(option)
    onReply?.(option)
  }

  return (
    <div className={styles.askCard}>
      <div className={styles.askCardHeader}>
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
          <circle cx="8" cy="8" r="7" stroke="currentColor" strokeWidth="1.3" />
          <path d="M8 5v4M8 11v.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
        <span>AI 需要你确认</span>
      </div>
      <div className={styles.askCardBody}>
        <p className={styles.askQuestion}>{tool.question}</p>
        {tool.options && tool.options.length > 0 ? (
          <div className={styles.askOptions}>
            {tool.options.map((opt, i) => {
              const isSelected = responded && selected === opt
              return (
                <button
                  key={i}
                  className={`${styles.askOption} ${isSelected ? styles.askOptionSelected : ''} ${responded && !isSelected ? styles.askOptionDim : ''}`}
                  onClick={() => handleSelect(opt)}
                  disabled={responded}
                >
                  <span className={styles.askOptionText}>{opt}</span>
                  {isSelected && (
                    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" className={styles.askOptionCheck}>
                      <path d="M4 8l3 3 5-6" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                  )}
                </button>
              )
            })}
          </div>
        ) : (
          <div className={styles.askInputWrap}>
            <input
              className={styles.askInput}
              type="text"
              placeholder="请输入回答…"
              disabled={responded}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !responded) {
                  const val = (e.target as HTMLInputElement).value.trim()
                  if (val) handleSelect(val)
                }
              }}
            />
            <button
              className={styles.askInputBtn}
              disabled={responded}
              onClick={(e) => {
                const input = (e.target as HTMLElement).parentElement?.querySelector('input')
                if (input && input.value.trim()) handleSelect(input.value.trim())
              }}
            >
              发送
            </button>
          </div>
        )}
        {responded && (
          <div className={styles.askResponded}>
            <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
              <path d="M4 8l3 3 5-6" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
            已回复
          </div>
        )}
      </div>
    </div>
  )
}

function ToolCallList({ calls, onAskReply }: { calls: ToolCallState[]; onAskReply?: (text: string) => void }) {
  const askCall = calls.find((tc) => tc.status === 'ask' && tc.question)
  if (askCall) {
    return <AskUserCard tool={askCall} onReply={onAskReply} />
  }
  if (!calls.length) return null
  return (
    <div className={styles.toolList}>
      {calls.map((tc) => {
        const label =
          tc.status === 'running'
            ? `正在调用 ${tc.name}`
            : tc.status === 'done'
              ? `已调用 ${tc.name}`
              : `调用 ${tc.name} 失败`
        const argsStr = tc.arguments ? JSON.stringify(tc.arguments) : undefined
        return (
          <div key={tc.callId} className={`${styles.toolChip} ${styles[tc.status]}`} title={tc.error || (argsStr ? `${tc.name}(${argsStr})` : tc.name)}>
            <span className={styles.toolDot} />
            <span className={styles.toolName}>{label}</span>
            {argsStr && (
              <span className={styles.toolArgs}>({argsStr})</span>
            )}
            {tc.status === 'error' && tc.error && (
              <span className={styles.toolError}>· {tc.error}</span>
            )}
          </div>
        )
      })}
    </div>
  )
}

function ThinkingIndicator({ label }: { label: string }) {
  return (
    <div className={styles.thinking} aria-label={label}>
      <span className={styles.thinkingDots}>
        <span className={styles.thinkingDot} />
        <span className={styles.thinkingDot} />
        <span className={styles.thinkingDot} />
      </span>
      <span className={styles.thinkingLabel}>{label}</span>
    </div>
  )
}

export default function MessageBubble({ message, onAskReply }: { message: Message; onAskReply?: (text: string) => void }) {
  const isUser = message.role === 'user'
  const initials = isUser ? 'U' : 'AI'
  const showBubbleCopy = !isUser && !message.streaming && message.content.trim().length > 0
  const toolCalls = !isUser ? message.toolCalls ?? [] : []
  const hasContent = message.content.trim().length > 0
  const isThinking = !isUser && !!message.streaming && !hasContent
  const isStopped = !isUser && !!message.stopped
  const isEmpty = !isUser && !message.streaming && !hasContent && toolCalls.length === 0 && !isStopped

  const runningTool = toolCalls.find((tc) => tc.status === 'running' || tc.status === 'ask')
  const thinkingLabel = runningTool
    ? runningTool.status === 'ask' ? '等待你确认' : `调用 ${runningTool.name} 中`
    : toolCalls.length > 0
      ? '处理中'
      : '思考中'

  if (isEmpty) return null

  return (
    <div className={`${styles.wrap} ${isUser ? styles.user : styles.assistant}`}>
      <div className={styles.avatar}>{initials}</div>
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: isUser ? 'flex-end' : 'flex-start', minWidth: 0, maxWidth: '82%' }}>
        {toolCalls.length > 0 && <ToolCallList calls={toolCalls} onAskReply={onAskReply} />}
        {isThinking ? (
          <div className={`${styles.bubble} ${styles.thinkingBubble}`}>
            <ThinkingIndicator label={thinkingLabel} />
          </div>
        ) : (
          (hasContent || isUser || isStopped) && (
            <div className={`${styles.bubble} ${message.streaming ? styles.streaming : ''}`}>
              <ContentRenderer content={message.content} isUser={isUser} />
              {isStopped && <span className={styles.stoppedBadge}>已终止</span>}
              {showBubbleCopy && <CopyButton text={message.content} className={styles.bubbleCopy} />}
            </div>
          )
        )}
        <span className={styles.time}>{formatTime(message.timestamp)}</span>
      </div>
    </div>
  )
}
