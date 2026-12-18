import { useEffect, useState } from 'react'

export function useSpeechVoices() {
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([])
  const [supported, setSupported] = useState(false)

  useEffect(() => {
    if (!('speechSynthesis' in window)) return
    const synthesis = window.speechSynthesis
    const load = () => {
      setVoices(synthesis.getVoices())
      setSupported(true)
    }
    load()
    synthesis.addEventListener('voiceschanged', load)
    // Some browsers populate voices asynchronously without reliably emitting
    // voiceschanged on the first page load.
    const retry = window.setInterval(() => {
      if (synthesis.getVoices().length > 0) {
        load()
        window.clearInterval(retry)
      }
    }, 250)
    const timeout = window.setTimeout(() => window.clearInterval(retry), 5_000)
    return () => {
      synthesis.removeEventListener('voiceschanged', load)
      window.clearInterval(retry)
      window.clearTimeout(timeout)
    }
  }, [])

  return { voices, supported }
}
