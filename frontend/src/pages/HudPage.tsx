import { useState } from 'react'
import { Bell, Maximize2, Mic, Send, ShieldCheck, Square, Volume2, VolumeX, X } from 'lucide-react'
import CoreOrb from '../components/CoreOrb'
import type { ConnectionState, CoreState, Message, Provider, Settings } from '../types'

interface HudPageProps {
  coreState: CoreState
  connection: ConnectionState
  running: boolean
  messages: Message[]
  provider?: Provider
  settings: Settings
  dueReminderCount: number
  onSend: (content: string) => void | Promise<void>
  onCancel: () => void
  onToggleVoice: () => void
  onOpenMain: () => void
  onClose: () => void
}

export default function HudPage({ coreState, connection, running, messages, provider, settings, dueReminderCount, onSend, onCancel, onToggleVoice, onOpenMain, onClose }: HudPageProps) {
  const [input, setInput] = useState('')
  const lastReply = [...messages].reverse().find((message) => message.role === 'assistant' && message.content)
  const submit = () => {
    if (!input.trim() || running) return
    void onSend(input.trim())
    setInput('')
  }

  return (
    <div className={`hud-page hud-page--${coreState}`}>
      <div className="hud-topbar" data-tauri-drag-region><span className="hud-brand"><i /> ULTRON ONE</span><div><button onClick={onToggleVoice} aria-label="Toggle voice">{settings.voice_replies ? <Volume2 size={14} /> : <VolumeX size={14} />}</button><button onClick={onOpenMain} aria-label="Open main window"><Maximize2 size={14} /></button><button onClick={onClose} aria-label="Close floating HUD"><X size={14} /></button></div></div>
      <CoreOrb state={coreState} energy={running ? 0.9 : 0.3} compact />
      <div className="hud-status"><span className={`status-dot status-dot--${connection === 'online' ? 'ok' : 'error'}`} /><strong>{running ? coreState.toUpperCase() : connection === 'online' ? 'CORE ONLINE' : 'RECONNECTING'}</strong><small>{provider?.demo ? 'LOCAL DEMO' : provider?.model || 'NO PROVIDER'}</small></div>
      {running && coreState === 'awaiting_approval' && <button type="button" className="hud-approval" onClick={onOpenMain}><ShieldCheck size={13} /><span>Exact tool plan awaiting review</span><Maximize2 size={12} /></button>}
      {dueReminderCount > 0 ? <button type="button" className="hud-due-reminders" onClick={onOpenMain} aria-label={`${dueReminderCount} due reminder${dueReminderCount === 1 ? '' : 's'}; open main window to review and acknowledge`}><Bell size={13} /><span>{dueReminderCount} due · open main to review</span><Maximize2 size={12} /></button> : lastReply && <p className="hud-last-reply">{lastReply.content.slice(0, 180)}{lastReply.content.length > 180 ? '…' : ''}</p>}
      <form className="hud-composer" onSubmit={(event) => { event.preventDefault(); submit() }}><Mic size={14} /><input value={input} onChange={(event) => setInput(event.target.value)} placeholder={`Ask ${settings.assistant_name}…`} aria-label="HUD message" />{running ? <button type="button" onClick={onCancel} aria-label="Stop"><Square size={13} /></button> : <button type="submit" disabled={!input.trim()} aria-label="Send"><Send size={14} /></button>}</form>
      <div className="hud-shortcut">CTRL + SHIFT + U · SWITCH WINDOW</div>
    </div>
  )
}
