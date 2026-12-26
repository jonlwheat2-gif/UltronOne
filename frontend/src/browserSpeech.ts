export const MAX_TRANSCRIPT_CHARACTERS = 30_000
export const MAX_SPOKEN_CHARACTERS = 4_000

/** Defense in depth for legacy/imported replies; new backend replies are filtered too. */
export function withoutModelReasoning(content: string) {
  if (!/<\/?think\s*>/i.test(content)) return content
  let text = content.replace(/<think\s*>[\s\S]*?(?:<\/think\s*>|$)/gi, '')
  const closing = [...text.matchAll(/<\/think\s*>/gi)]
  if (closing.length) {
    const last = closing[closing.length - 1]
    text = text.slice((last.index || 0) + last[0].length)
  }
  const opening = text.search(/<think\s*>/i)
  if (opening >= 0) text = text.slice(0, opening)
  return text.trim()
}

export interface TranscriptResultLike {
  readonly isFinal: boolean
  readonly length: number
  readonly [index: number]: { readonly transcript: string }
}

export function transcriptFromResults(results: ArrayLike<TranscriptResultLike>) {
  let final = ''
  let interim = ''
  for (let index = 0; index < results.length; index += 1) {
    const result = results[index]
    const text = result[0]?.transcript || ''
    if (result.isFinal) final += text
    else interim += text
  }
  return { final, interim, draft: `${final}${interim}`.trim().slice(0, MAX_TRANSCRIPT_CHARACTERS) }
}

export function appendTranscript(current: string, draft: string, maximum = MAX_TRANSCRIPT_CHARACTERS) {
  const left = current.trim()
  const right = draft.trim()
  const combined = `${left}${left && right ? ' ' : ''}${right}`
  return { text: combined.slice(0, maximum), truncated: combined.length > maximum }
}

export function plainTextForSpeech(content: string, maximum = MAX_SPOKEN_CHARACTERS) {
  const text = withoutModelReasoning(content)
    .replace(/```[\s\S]*?```/g, ' Code block omitted. ')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/[*_#>|]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  if (text.length <= maximum) return text
  return `${text.slice(0, Math.max(0, maximum - 1)).trimEnd()}…`
}

export function voiceIdentifier(voice: SpeechSynthesisVoice) {
  return voice.voiceURI || `${voice.name}|${voice.lang}`
}

export function selectVoice(voices: SpeechSynthesisVoice[], identifier: string) {
  if (!identifier) return voices.find((voice) => voice.default) || voices[0]
  return voices.find((voice) => voiceIdentifier(voice) === identifier)
}

export function recognitionErrorMessage(code: string) {
  switch (code) {
    case 'not-allowed':
    case 'service-not-allowed':
      return 'Microphone or recognition permission was denied. You can still type every command.'
    case 'audio-capture':
      return 'No working microphone was found. Check the browser’s default input device.'
    case 'no-speech':
      return 'No speech was detected. Try again or edit the transcript manually.'
    case 'network':
      return 'The browser’s recognition service could not be reached. Typing remains available.'
    case 'aborted':
      return ''
    default:
      return 'Browser voice input stopped unexpectedly. You can still type every command.'
  }
}
