import { describe, expect, it } from 'vitest'
import {
  appendTranscript,
  plainTextForSpeech,
  recognitionErrorMessage,
  selectVoice,
  transcriptFromResults,
  voiceIdentifier,
  withoutModelReasoning,
} from './browserSpeech'

function result(transcript: string, isFinal: boolean) {
  return Object.assign([{ transcript }], { isFinal, length: 1 })
}

describe('browser speech transcripts', () => {
  it('keeps final and interim segments in recognition order', () => {
    const results = [result('Hello ', true), result('world', false)]
    expect(transcriptFromResults(results)).toEqual({ final: 'Hello ', interim: 'world', draft: 'Hello world' })
  })

  it('appends a dictation session to an existing editable draft once', () => {
    expect(appendTranscript('Existing draft', 'new words')).toEqual({ text: 'Existing draft new words', truncated: false })
    expect(appendTranscript('', '  new words  ')).toEqual({ text: 'new words', truncated: false })
  })

  it('enforces the message limit and reports truncation', () => {
    const combined = appendTranscript('a'.repeat(9), 'b'.repeat(9), 10)
    expect(combined.text).toHaveLength(10)
    expect(combined.truncated).toBe(true)
  })
})

describe('model reasoning suppression', () => {
  it('removes complete, unmatched, and repeated thinking blocks from display text', () => {
    expect(withoutModelReasoning('<think>plan</think>\nParis.')).toBe('Paris.')
    expect(withoutModelReasoning('Sure. <think>x</think>ok')).toBe('Sure. ok')
    expect(withoutModelReasoning('private</think>Paris')).toBe('Paris')
    expect(withoutModelReasoning('<think>unfinished')).toBe('')
    expect(withoutModelReasoning('Before <think>one</think> middle <think>two</think> after')).not.toMatch(/think|one|two/)
  })

  it('preserves ordinary markup, comparisons, and whitespace', () => {
    expect(withoutModelReasoning('Done <b>now</b>.')).toBe('Done <b>now</b>.')
    expect(withoutModelReasoning('3 < 4 and 5 > 4')).toBe('3 < 4 and 5 > 4')
    expect(withoutModelReasoning('  ordinary\n')).toBe('  ordinary\n')
  })
})

describe('spoken reply text', () => {
  it('never speaks model reasoning', () => {
    expect(plainTextForSpeech('<think>private plan</think>**Paris**')).toBe('Paris')
    expect(plainTextForSpeech('private plan</think>Paris')).toBe('Paris')
  })

  it('removes Markdown controls and omits code blocks', () => {
    expect(plainTextForSpeech('**Hello** [world](https://example.com)\n```js\nsecret()\n``` `done`')).toBe('Hello world Code block omitted. done')
  })

  it('bounds long replies with an ellipsis', () => {
    const text = plainTextForSpeech('x'.repeat(5000), 100)
    expect(text).toHaveLength(100)
    expect(text.endsWith('…')).toBe(true)
  })
})

describe('browser voice selection', () => {
  const voices = [
    { name: 'Local', lang: 'en-US', voiceURI: 'local-id', default: false },
    { name: 'Default', lang: 'en-GB', voiceURI: '', default: true },
  ] as SpeechSynthesisVoice[]

  it('uses stable browser identifiers and does not invent a missing voice', () => {
    expect(voiceIdentifier(voices[0])).toBe('local-id')
    expect(voiceIdentifier(voices[1])).toBe('Default|en-GB')
    expect(selectVoice(voices, 'missing')).toBeUndefined()
    expect(selectVoice(voices, '')).toBe(voices[1])
    expect(selectVoice(voices, 'Default|en-GB')).toBe(voices[1])
  })
})

describe('recognition errors', () => {
  it('distinguishes permission, hardware, network, and cancellation', () => {
    expect(recognitionErrorMessage('not-allowed')).toContain('permission was denied')
    expect(recognitionErrorMessage('audio-capture')).toContain('microphone')
    expect(recognitionErrorMessage('network')).toContain('recognition service')
    expect(recognitionErrorMessage('aborted')).toBe('')
    expect(recognitionErrorMessage('other')).toContain('stopped unexpectedly')
  })
})
