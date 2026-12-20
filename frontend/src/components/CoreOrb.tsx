import { useEffect, useRef } from 'react'
import type { CoreState } from '../types'

interface CoreOrbProps {
  state: CoreState
  energy?: number
  compact?: boolean
}

type Particle = { lat: number; lon: number; radius: number; phase: number; speed: number }

const colors: Record<CoreState, [number, number, number]> = {
  idle: [255, 90, 73],
  thinking: [255, 90, 73],
  awaiting_approval: [255, 184, 107],
  acting: [255, 184, 107],
  responding: [103, 232, 249],
}

export default function CoreOrb({ state, energy = 0.25, compact = false }: CoreOrbProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const wrapRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const canvas = canvasRef.current
    const wrap = wrapRef.current
    if (!canvas || !wrap) return
    const context = canvas.getContext('2d')
    if (!context) return
    let width = 0
    let height = 0
    let frame = 0
    let animation = 0
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const particles: Particle[] = Array.from({ length: compact ? 46 : 76 }, (_, index) => ({
      lat: Math.acos(2 * ((index + 0.5) / (compact ? 46 : 76)) - 1),
      lon: index * 2.399963,
      radius: 0.82 + ((index * 17) % 13) / 100,
      phase: index * 0.71,
      speed: 0.65 + (index % 7) * 0.07,
    }))

    const resize = () => {
      const rect = wrap.getBoundingClientRect()
      const ratio = Math.min(window.devicePixelRatio || 1, 2)
      width = Math.max(1, rect.width)
      height = Math.max(1, rect.height)
      canvas.width = Math.round(width * ratio)
      canvas.height = Math.round(height * ratio)
      canvas.style.width = `${width}px`
      canvas.style.height = `${height}px`
      context.setTransform(ratio, 0, 0, ratio, 0, 0)
    }
    const observer = new ResizeObserver(resize)
    observer.observe(wrap)
    resize()

    const draw = (milliseconds: number) => {
      const time = reduced ? 0 : milliseconds * 0.001
      const [red, green, blue] = colors[state]
      const rgb = `${red}, ${green}, ${blue}`
      const centerX = width / 2
      const centerY = height / 2
      const radius = Math.min(width, height) * (compact ? 0.31 : 0.34)
      const pulse = 1 + Math.sin(time * (state === 'thinking' ? 4 : 2)) * 0.025 * (0.4 + energy)
      context.clearRect(0, 0, width, height)

      const background = context.createRadialGradient(centerX, centerY, 0, centerX, centerY, radius * 1.8)
      background.addColorStop(0, `rgba(${rgb}, ${0.13 + energy * 0.08})`)
      background.addColorStop(0.45, `rgba(${rgb}, 0.035)`)
      background.addColorStop(1, `rgba(${rgb}, 0)`)
      context.fillStyle = background
      context.fillRect(0, 0, width, height)

      context.save()
      context.translate(centerX, centerY)
      context.strokeStyle = `rgba(${rgb}, 0.18)`
      context.lineWidth = 1
      context.setLineDash([2, 8])
      context.beginPath()
      context.arc(0, 0, radius * 1.35, 0, Math.PI * 2)
      context.stroke()
      context.setLineDash([1, 12])
      context.beginPath()
      context.arc(0, 0, radius * 1.58, time * 0.08, Math.PI * 1.55 + time * 0.08)
      context.stroke()
      context.setLineDash([])
      context.restore()

      const rotation = time * (state === 'thinking' ? 0.32 : 0.12)
      const projected = particles.map((particle) => {
        const lon = particle.lon + rotation * particle.speed
        const lat = particle.lat + Math.sin(time * 0.35 + particle.phase) * 0.035
        const x3 = Math.sin(lat) * Math.cos(lon) * particle.radius
        const y3 = Math.cos(lat) * particle.radius
        const z3 = Math.sin(lat) * Math.sin(lon) * particle.radius
        const perspective = 1 + z3 * 0.16
        return {
          x: centerX + x3 * radius * perspective * pulse,
          y: centerY + y3 * radius * perspective * pulse,
          z: z3,
          phase: particle.phase,
        }
      })

      context.lineWidth = 0.65
      for (let i = 0; i < projected.length; i += 1) {
        for (let j = i + 1; j < projected.length; j += 1) {
          const a = projected[i]
          const b = projected[j]
          const distance = Math.hypot(a.x - b.x, a.y - b.y)
          if (distance < radius * 0.43 && (i + j) % 3 !== 0) {
            const alpha = (1 - distance / (radius * 0.43)) * 0.17 * ((a.z + b.z + 2) / 4)
            context.strokeStyle = `rgba(${rgb}, ${alpha})`
            context.beginPath()
            context.moveTo(a.x, a.y)
            context.lineTo(b.x, b.y)
            context.stroke()
          }
        }
      }

      projected.sort((a, b) => a.z - b.z).forEach((point) => {
        const alpha = 0.22 + ((point.z + 1) / 2) * 0.7
        const size = 0.65 + ((point.z + 1) / 2) * 1.45 + Math.sin(time * 2 + point.phase) * 0.25
        context.fillStyle = `rgba(${rgb}, ${alpha})`
        context.beginPath()
        context.arc(point.x, point.y, Math.max(0.35, size), 0, Math.PI * 2)
        context.fill()
      })

      const coreRadius = radius * (0.37 + energy * 0.035) * pulse
      const core = context.createRadialGradient(centerX - coreRadius * 0.2, centerY - coreRadius * 0.25, 0, centerX, centerY, coreRadius)
      core.addColorStop(0, `rgba(255, 238, 224, ${0.8 + energy * 0.15})`)
      core.addColorStop(0.12, `rgba(${rgb}, 0.95)`)
      core.addColorStop(0.48, `rgba(${rgb}, 0.32)`)
      core.addColorStop(1, `rgba(${rgb}, 0)`)
      context.fillStyle = core
      context.beginPath()
      context.arc(centerX, centerY, coreRadius, 0, Math.PI * 2)
      context.fill()

      context.strokeStyle = `rgba(${rgb}, ${0.45 + energy * 0.3})`
      context.lineWidth = 1.2
      context.beginPath()
      context.arc(centerX, centerY, radius * 0.72, time * 0.4, time * 0.4 + Math.PI * 0.68)
      context.stroke()
      context.beginPath()
      context.arc(centerX, centerY, radius * 0.72, time * 0.4 + Math.PI, time * 0.4 + Math.PI * 1.42)
      context.stroke()

      if (!reduced) animation = requestAnimationFrame(draw)
    }

    animation = requestAnimationFrame(draw)
    return () => {
      observer.disconnect()
      cancelAnimationFrame(animation)
      frame += 1
    }
  }, [state, energy, compact])

  return (
    <div ref={wrapRef} className={`core-orb ${compact ? 'core-orb--compact' : ''}`} data-state={state}>
      <canvas ref={canvasRef} role="img" aria-label={`Ultron core is ${state}`} />
      <div className="core-orb__reticle core-orb__reticle--one" />
      <div className="core-orb__reticle core-orb__reticle--two" />
    </div>
  )
}
