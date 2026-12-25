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
import AgentPlanPanel from '../components/AgentPlanPanel'
import { appendTranscript, plainTextForSpeech, recognitionErrorMessage, selectVoice, transcriptFromResults, voiceIdentifier, withoutModelReasoning } from '../browserSpeech'
import { useSpeechVoices } from '../hooks/useSpeechVoices'
import type { AgentPlan, ConnectionState, CoreState, Message, Provider, Session, Settings } from '../types'

interface ChatPageProps {
  session?: Session
  messages: Message[]
  running: boolean
  streaming: { content: string; runId: string } | null
  coreState: CoreState
  connection: ConnectionState
  provider?: Provider
  settings: Settings
  plan: AgentPlan | null
  planBusy: boolean
  onReviewPlan: (plan: AgentPlan, approve: boolean) => void | Promise<void>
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

  const content = isUser ? message.content : withoutModelReasoning(message.content)
  if (!content && !hasToolPlan) return null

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
        {!!content && (
          <div className={`message-bubble ${isUser ? 'message-bubble--user' : ''} ${message.metadata?.error ? 'message-bubble--error' : ''}`}>
            <Markdown content={content} />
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
  plan,
  planBusy,
  onReviewPlan,
  prefill,
  onPrefillConsumed,
  onSend,
  onCancel,
  onToggleVoice,
  onNavigateToProviders,
}: ChatPageProps) {
  const [input, setInput] = useState('')
  const [listening, setListening] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const [notice, setNotice] = useState('')
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const endRef = useRef<HTMLDivElement>(null)
  const recognitionRef = useRef<any>(null)
  const transcriptBaseRef = useRef('')
  const lastSpokenRef = useRef<string | null>(null)
  const activeUtteranceRef = useRef<SpeechSynthesisUtterance | null>(null)
  const speechVoices = useSpeechVoices()

  useEffect(() => {
    if (prefill) {
      setInput(prefill)
      onPrefillConsumed()
      textareaRef.current?.focus()
    }
  }, [prefill, onPrefillConsumed])

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, streaming, running, plan])

  useEffect(() => {
    const textarea = textareaRef.current
    if (!textarea) return
    textarea.style.height = 'auto'
    textarea.style.height = `${Math.min(textarea.scrollHeight, 180)}px`
  }, [input])

  useEffect(() => {
    if (!('speechSynthesis' in window)) return
    const synthesis = window.speechSynthesis
    if (!settings.voice_replies) {
      activeUtteranceRef.current = null
      synthesis.cancel()
      setSpeaking(false)
      return
    }
    const last = [...messages].reverse().find((message) => message.role === 'assistant' && message.content && !message.metadata?.welcome && !message.metadata?.error && !message.metadata?.cancelled)
    if (!last) return
    const text = plainTextForSpeech(last.content)
    if (!text) return
    const voice = selectVoice(speechVoices.voices, settings.voice_reply_voice)
    const spokenKey = settings.voice_reply_voice ? `${last.id}\n${voice ? voiceIdentifier(voice) : ''}` : last.id
    if (lastSpokenRef.current === spokenKey) return
    activeUtteranceRef.current = null
    synthesis.cancel()
    const utterance = new SpeechSynthesisUtterance(text)
    utterance.rate = settings.voice_reply_rate
    utterance.pitch = settings.voice_reply_pitch
    if (voice) {
      utterance.voice = voice
      utterance.lang = voice.lang
    }
    const finished = () => {
      if (activeUtteranceRef.current !== utterance) return
      activeUtteranceRef.current = null
      setSpeaking(false)
    }
    utterance.onend = finished
    utterance.onerror = finished
    activeUtteranceRef.current = utterance
    setSpeaking(true)
    try {
      synthesis.speak(utterance)
      lastSpokenRef.current = spokenKey
    } catch {
      activeUtteranceRef.current = null
      setSpeaking(false)
      setNotice('The browser could not start voice replies. You can still read every response.')
    }
  }, [messages, settings.voice_replies, settings.voice_reply_rate, settings.voice_reply_pitch, settings.voice_reply_voice, speechVoices.voices])

  useEffect(() => {
    recognitionRef.current?.stop()
  }, [running, settings.voice_push_to_talk, settings.voice_input_language])

  useEffect(() => () => {
    const recognition = recognitionRef.current
    recognitionRef.current = null
    recognition?.stop()
    activeUtteranceRef.current = null
    if ('speechSynthesis' in window) window.speechSynthesis.cancel()
  }, [])

  const submit = () => {
    const content = input.trim()
    if (!content || running) return
    setNotice('')
    setInput('')
    if (listening) stopListening()
    if (speaking) stopSpeaking()
    void onSend(content)
  }

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      submit()
    }
  }

  const stopListening = () => {
    const recognition = recognitionRef.current
    recognitionRef.current = null
    setListening(false)
    recognition?.stop()
  }

  const startListening = () => {
    if (listening || running || recognitionRef.current) return
    const Recognition = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition
    if (!Recognition) {
      setNotice('Voice input is not supported by this browser. You can still type every command.')
      return
    }
    const recognition = new Recognition()
    stopSpeaking()
    transcriptBaseRef.current = input
    recognitionRef.current = recognition
    recognition.lang = settings.voice_input_language
    recognition.interimResults = true
    recognition.continuous = true
    recognition.onresult = (event: any) => {
      const transcript = transcriptFromResults(event.results)
      const combined = appendTranscript(transcriptBaseRef.current, transcript.draft)
      setInput(combined.text)
      if (combined.truncated) setNotice('The transcript reached the 30,000-character message limit. Review it before sending.')
    }
    recognition.onerror = (event: any) => {
      const message = recognitionErrorMessage(event.error || '')
      if (message) setNotice(message)
    }
    recognition.onend = () => {
      if (recognitionRef.current !== recognition) return
      recognitionRef.current = null
      setListening(false)
    }
    setNotice('Review the transcript before sending. Browser recognition may process audio through its vendor service.')
    try {
      recognition.start()
      setListening(true)
    } catch {
      recognitionRef.current = null
      setListening(false)
      setNotice('Voice input could not start. Check browser permission and try again.')
    }
  }

  const toggleListening = () => {
    if (listening) stopListening()
    else startListening()
  }

  const stopSpeaking = () => {
    activeUtteranceRef.current = null
    if ('speechSynthesis' in window) window.speechSynthesis.cancel()
    setSpeaking(false)
  }

  const stateLabel = !running
    ? 'Core ready for your next directive'
    : coreState === 'awaiting_approval'
      ? 'Waiting for your exact-plan decision'
      : coreState === 'acting'
        ? 'Executing tools'
        : coreState === 'responding'
          ? 'Composing response'
          : 'Reasoning through the request'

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
                      {withoutModelReasoning(streaming.content) ? <Markdown content={withoutModelReasoning(streaming.content)} /> : <span className="thinking-dots"><i /><i /><i /></span>}
                      <span className="stream-cursor" />
                    </div>
                  </div>
                </div>
              )}
              {running && !streaming && !plan && (
                <div className="reasoning-row"><span className="thinking-dots"><i /><i /><i /></span><span>{coreState === 'acting' ? 'Tool execution in progress' : 'Model and runtime are working'}</span></div>
              )}
            </div>
          )}
          {plan?.status === 'pending' && <AgentPlanPanel plan={plan} busy={planBusy} onReview={onReviewPlan} />}
          <div ref={endRef} />
        </div>
      </div>

      <footer className="composer-wrap">
        {notice && <div className="composer-notice" role="status">{notice}<button onClick={() => setNotice('')}>Dismiss</button></div>}
        <div className={`composer ${listening ? 'composer--listening' : ''}`}>
          <button
            className={`composer__mic ${listening ? 'is-active' : ''}`}
            onClick={() => { if (!settings.voice_push_to_talk) toggleListening() }}
            onPointerDown={(event) => {
              if (!settings.voice_push_to_talk || running) return
              event.preventDefault()
              event.currentTarget.setPointerCapture(event.pointerId)
              startListening()
            }}
            onPointerUp={() => { if (settings.voice_push_to_talk) stopListening() }}
            onPointerCancel={() => { if (settings.voice_push_to_talk) stopListening() }}
            onKeyDown={(event) => {
              if (settings.voice_push_to_talk && (event.key === ' ' || event.key === 'Enter') && !event.repeat) {
                event.preventDefault()
                startListening()
              }
            }}
            onKeyUp={(event) => {
              if (settings.voice_push_to_talk && (event.key === ' ' || event.key === 'Enter')) {
                event.preventDefault()
                stopListening()
              }
            }}
            disabled={running}
            aria-label={listening ? 'Stop voice input' : settings.voice_push_to_talk ? 'Hold to dictate' : 'Start voice input'}
            aria-pressed={listening}
            title={settings.voice_push_to_talk ? 'Hold the microphone button or Space/Enter to dictate' : 'Dictate into the editable message'}
          >
            <Mic size={18} />
          </button>
          <textarea
            ref={textareaRef}
            value={input}
            readOnly={listening}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={onKeyDown}
            placeholder={`Message ${settings.assistant_name}…`}
            rows={1}
            aria-label="Message Ultron"
          />
          <button className={`icon-button composer__voice ${settings.voice_replies ? 'is-active' : ''}`} onClick={onToggleVoice} aria-label={settings.voice_replies ? 'Disable voice replies' : 'Enable voice replies'} title="Browser voice replies">
            {settings.voice_replies ? <Volume2 size={17} /> : <VolumeX size={17} />}
          </button>
          {speaking && <button className="icon-button composer__voice is-active" onClick={stopSpeaking} aria-label="Stop voice reply" title="Stop speaking"><Square size={14} fill="currentColor" /></button>}
          {running ? (
            <button className="send-button send-button--stop" onClick={onCancel} aria-label="Stop agent run"><Square size={15} fill="currentColor" /></button>
          ) : (
            <button className="send-button" onClick={submit} disabled={!input.trim()} aria-label="Send message"><Send size={17} /></button>
          )}
        </div>
        <p className="composer-privacy">{settings.voice_push_to_talk ? 'Hold the microphone to talk.' : 'Select the microphone to dictate.'} Review before sending; browser recognition and some voices may use a vendor service.</p>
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
