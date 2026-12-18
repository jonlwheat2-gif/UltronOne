import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import {
  Bot,
  Brain,
  Calculator,
  HelpCircle,
  Mic,
  Radio,
  Send,
  Sparkles,
  Square,
  User,
  Volume2,
  VolumeX,
  WifiOff,
  Wrench,
} from 'lucide-react'
import Markdown from '../components/Markdown'
import type { ConnectionState, CoreState, Message, Provider, Session, Settings } from '../types'

interface ChatPageProps {
  session?: Session
  messages: Message[]
  running: boolean
  streaming: { content: string; runId: string } | null
  coreState: CoreState
  connection: ConnectionState
  provider?: Provider
  settings: Settings
  prefill: string
  onPrefillConsumed: () => void
  onSend: (content: string) => void | Promise<void>
  onCancel: () => void
  onToggleVoice: () => void
  onNavigateToProviders: () => void
}

const suggestions = [
  { icon: Brain, label: 'Teach me your preferences', prompt: 'Remember that I prefer concise, direct updates.' },
  { icon: Sparkles, label: 'Draft a new capability', prompt: 'Create a skill to research a topic and save a brief.' },
  { icon: Calculator, label: 'Run a safe calculation', prompt: 'Calculate (42 * 3) + sqrt(16).' },
  { icon: HelpCircle, label: 'Inspect the runtime', prompt: 'What can you do?' },
]

function MessageView({ message }: { message: Message }) {
  const isUser = message.role === 'user'
  const isTool = message.role === 'tool'
  const hasToolPlan = Boolean(message.tool_calls?.length)

  if (isTool) {
    return (
      <div className="tool-result message-enter">
        <div className="tool-result__header">
          <Wrench size={13} />
          <span>{message.name || 'tool'} result</span>
          <span className={`status-dot status-dot--${message.metadata?.status === 'error' ? 'error' : 'ok'}`} />
          <span className="tool-result__status">{message.metadata?.status || 'completed'}</span>
        </div>
        <details>
          <summary>Inspect tool output</summary>
          <pre>{message.content}</pre>
        </details>
      </div>
    )
  }

  if (!message.content && !hasToolPlan) return null

  return (
    <div className={`message-row ${isUser ? 'message-row--user' : ''} message-enter`}>
      <div className="message-avatar">{isUser ? <User size={15} /> : <Bot size={16} />}</div>
      <div className="message-stack">
        <div className="message-meta">
          <span>{isUser ? 'YOU' : 'ULTRON'}</span>
          <time>{new Date(message.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time>
          {message.metadata?.demo && <span className="mini-badge">DEMO</span>}
          {message.metadata?.error && <span className="mini-badge mini-badge--error">ERROR</span>}
        </div>
        {!!message.content && (
          <div className={`message-bubble ${isUser ? 'message-bubble--user' : ''} ${message.metadata?.error ? 'message-bubble--error' : ''}`}>
            <Markdown content={message.content} />
          </div>
        )}
        {hasToolPlan && (
          <div className="tool-plan">
            <span><Wrench size={12} /> Tool plan</span>
            {message.tool_calls!.map((call) => <code key={call.id}>{call.name}</code>)}
          </div>
        )}
      </div>
    </div>
  )
}

export default function ChatPage({
  session,
  messages,
  running,
  streaming,
  coreState,
  connection,
  provider,
  settings,
  prefill,
  onPrefillConsumed,
  onSend,
  onCancel,
  onToggleVoice,
  onNavigateToProviders,
}: ChatPageProps) {
  const [input, setInput] = useState('')
  const [listening, setListening] = useState(false)
  const [notice, setNotice] = useState('')
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const endRef = useRef<HTMLDivElement>(null)
  const recognitionRef = useRef<any>(null)
  const lastSpokenRef = useRef<string | null>(null)

  useEffect(() => {
    if (prefill) {
      setInput(prefill)
      onPrefillConsumed()
      textareaRef.current?.focus()
    }
  }, [prefill, onPrefillConsumed])

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, streaming, running])

  useEffect(() => {
    const textarea = textareaRef.current
    if (!textarea) return
    textarea.style.height = 'auto'
    textarea.style.height = `${Math.min(textarea.scrollHeight, 180)}px`
  }, [input])

  useEffect(() => {
    if (!settings.voice_replies || !('speechSynthesis' in window)) return
    const last = [...messages].reverse().find((message) => message.role === 'assistant' && message.content && !message.metadata?.welcome)
    if (!last || last.id === lastSpokenRef.current) return
    lastSpokenRef.current = last.id
    window.speechSynthesis.cancel()
    const utterance = new SpeechSynthesisUtterance(last.content.replace(/[*_`#>[\]]/g, ''))
    utterance.rate = 1.02
    utterance.pitch = 0.82
    window.speechSynthesis.speak(utterance)
  }, [messages, settings.voice_replies])

  useEffect(() => () => {
    recognitionRef.current?.stop()
    if ('speechSynthesis' in window) window.speechSynthesis.cancel()
  }, [])

  const submit = () => {
    const content = input.trim()
    if (!content || running) return
    setNotice('')
    setInput('')
    void onSend(content)
  }

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      submit()
    }
  }

  const toggleListening = () => {
    if (listening) {
      recognitionRef.current?.stop()
      setListening(false)
      return
    }
    const Recognition = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition
    if (!Recognition) {
      setNotice('Voice input is not supported by this browser. You can still type every command.')
      return
    }
    const recognition = new Recognition()
    recognitionRef.current = recognition
    recognition.lang = 'en-US'
    recognition.interimResults = true
    recognition.continuous = false
    recognition.onresult = (event: any) => {
      const transcript = Array.from(event.results).map((result: any) => result[0].transcript).join('')
      setInput(transcript)
    }
    recognition.onerror = () => setNotice('The microphone could not be accessed. Check browser permission and try again.')
    recognition.onend = () => setListening(false)
    setNotice('')
    setListening(true)
    recognition.start()
  }

  const stateLabel = running ? (coreState === 'acting' ? 'Executing tools' : coreState === 'responding' ? 'Composing response' : 'Reasoning through the request') : 'Core ready for your next directive'

  return (
    <div className="chat-page page-enter">
      <header className="chat-header">
        <div>
          <div className="eyebrow">DIRECT CHANNEL <span className="eyebrow-divider">/</span> {session?.title || 'NEW CONVERSATION'}</div>
          <h1>What should we make possible?</h1>
        </div>
        <div className={`run-state run-state--${coreState}`}>
          <span className="status-dot" />
          <span>{stateLabel}</span>
        </div>
      </header>

      {connection !== 'online' && (
        <div className="connection-banner"><WifiOff size={14} /> Live socket {connection}. Messages can still use the HTTP fallback.</div>
      )}

      <div className="conversation-scroll">
        <div className="conversation-inner">
          {messages.length === 0 && !streaming ? (
            <div className="empty-chat">
              <div className="empty-chat__glyph"><Radio size={28} /></div>
              <div className="eyebrow">A PERSONAL AGENT, NOT ANOTHER CHATBOX</div>
              <h2>Give me a directive.<br /><span>I’ll show you the work.</span></h2>
              <p>Ask a question, teach me something, or draft a new skill. Every tool call and evolution proposal stays visible.</p>
              <div className="suggestion-grid">
                {suggestions.map(({ icon: Icon, label, prompt }) => (
                  <button key={label} className="suggestion-card" onClick={() => { setInput(prompt); textareaRef.current?.focus() }}>
                    <Icon size={17} />
                    <span>{label}</span>
                    <span className="suggestion-card__arrow">↗</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="messages-list">
              {messages.map((message) => <MessageView key={message.id} message={message} />)}
              {streaming && (
                <div className="message-row message-enter">
                  <div className="message-avatar"><Bot size={16} /></div>
                  <div className="message-stack">
                    <div className="message-meta"><span>ULTRON</span><span className="mini-badge">LIVE</span></div>
                    <div className="message-bubble message-bubble--streaming">
                      {streaming.content ? <Markdown content={streaming.content} /> : <span className="thinking-dots"><i /><i /><i /></span>}
                      <span className="stream-cursor" />
                    </div>
                  </div>
                </div>
              )}
              {running && !streaming && (
                <div className="reasoning-row"><span className="thinking-dots"><i /><i /><i /></span><span>{coreState === 'acting' ? 'Tool execution in progress' : 'Model and runtime are working'}</span></div>
              )}
            </div>
          )}
          <div ref={endRef} />
        </div>
      </div>

      <footer className="composer-wrap">
        {notice && <div className="composer-notice">{notice}<button onClick={() => setNotice('')}>Dismiss</button></div>}
        <div className={`composer ${listening ? 'composer--listening' : ''}`}>
          <button className={`composer__mic ${listening ? 'is-active' : ''}`} onClick={toggleListening} aria-label={listening ? 'Stop voice input' : 'Start voice input'} aria-pressed={listening}>
            <Mic size={18} />
          </button>
          <textarea
            ref={textareaRef}
            value={input}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={onKeyDown}
            placeholder={`Message ${settings.assistant_name}…`}
            rows={1}
            aria-label="Message Ultron"
          />
          <button className={`icon-button composer__voice ${settings.voice_replies ? 'is-active' : ''}`} onClick={onToggleVoice} aria-label={settings.voice_replies ? 'Disable voice replies' : 'Enable voice replies'} title="Browser voice replies">
            {settings.voice_replies ? <Volume2 size={17} /> : <VolumeX size={17} />}
          </button>
          {running ? (
            <button className="send-button send-button--stop" onClick={onCancel} aria-label="Stop agent run"><Square size={15} fill="currentColor" /></button>
          ) : (
            <button className="send-button" onClick={submit} disabled={!input.trim()} aria-label="Send message"><Send size={17} /></button>
          )}
        </div>
        <div className="composer-footer">
          <span>Enter to send <b>·</b> Shift + Enter for a new line</span>
          <button className="provider-inline" onClick={onNavigateToProviders}>
            <span className={`status-dot status-dot--${provider?.demo ? 'warning' : 'ok'}`} />
            {provider?.demo ? 'DEMO · NO MODEL REQUESTS' : `${provider?.name || 'Provider'} · ${provider?.model || ''}`}
          </button>
        </div>
      </footer>
    </div>
  )
}
