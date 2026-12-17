<template>
  <canvas ref="canvas" class="starfield" aria-hidden="true"></canvas>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'

const canvas = ref<HTMLCanvasElement | null>(null)
const layers = [
  { count: 64, size: .85, speed: 7, parallax: 4, opacity: .44, palette: ['160,182,207', '140,178,202', '197,208,221'] },
  { count: 40, size: 1.35, speed: 17, parallax: 11, opacity: .63, palette: ['173,221,227', '179,201,230', '222,237,248'] },
  { count: 15, size: 2, speed: 31, parallax: 23, opacity: .83, palette: ['225,251,252', '158,220,214', '221,234,255'] },
]
const random = Math.random
const stars = layers.flatMap((layer, depth) => Array.from({ length: layer.count }, () => ({
  layer, depth, x: random(), y: random(), phase: random() * Math.PI * 2,
  radius: layer.size * (.52 + random() * .48),
  color: layer.palette[Math.floor(random() * layer.palette.length)],
})))

let width = 0
let height = 0
let context: CanvasRenderingContext2D | null = null
let motion: MediaQueryList
let animation = 0
let previous = 0
let elapsed = 0
let nextMeteor = 6
let meteor: { at: number; x: number; y: number } | null = null
const pointer = { x: 0, y: 0, smoothX: 0, smoothY: 0 }
const wrap = (value: number, size: number) => ((value + 24) % (size + 48) + size + 48) % (size + 48) - 24

function draw() {
  const ctx = context
  if (!ctx || !width || !height) return
  ctx.clearRect(0, 0, width, height)

  for (const star of stars) {
    const { layer } = star
    const x = wrap(star.x * width + layer.speed * elapsed + pointer.smoothX * layer.parallax, width)
    const y = wrap(star.y * height - layer.speed * elapsed * .42 + pointer.smoothY * layer.parallax, height)
    const alpha = layer.opacity * (.78 + .22 * Math.sin(elapsed * .65 + star.phase))
    ctx.fillStyle = `rgba(${star.color},${alpha})`
    ctx.beginPath()
    ctx.arc(x, y, star.radius, 0, Math.PI * 2)
    ctx.fill()
    if (star.depth === 2 && star.radius > 1.5) {
      ctx.fillStyle = `rgba(${star.color},${alpha * .36})`
      ctx.fillRect(x - star.radius * 2.6, y - .45, star.radius * 5.2, .9)
      ctx.fillRect(x - .45, y - star.radius * 2.6, .9, star.radius * 5.2)
    }
  }

  if (elapsed >= nextMeteor) {
    meteor = { at: elapsed, x: width * (.16 + random() * .5), y: height * (.08 + random() * .36) }
    nextMeteor = elapsed + 6 + random() * 5
  }
  if (meteor) {
    const age = elapsed - meteor.at
    if (age > 1.05) {
      meteor = null
    } else {
      const x = meteor.x + age * 440
      const y = meteor.y + age * 148
      const tail = ctx.createLinearGradient(x - 103, y - 35, x, y)
      tail.addColorStop(0, 'rgba(145,210,224,0)')
      tail.addColorStop(1, `rgba(210,247,255,${Math.sin(age / 1.05 * Math.PI) * .82})`)
      ctx.strokeStyle = tail
      ctx.lineWidth = 1.5
      ctx.beginPath()
      ctx.moveTo(x - 103, y - 35)
      ctx.lineTo(x, y)
      ctx.stroke()
    }
  }
}

function frame(now: number) {
  animation = 0
  if (motion.matches || document.hidden) return
  const delta = now - previous
  if (delta >= 45) {
    previous = now
    elapsed += Math.min(delta, 65) / 1000
    pointer.smoothX += (pointer.x - pointer.smoothX) * .07
    pointer.smoothY += (pointer.y - pointer.smoothY) * .07
    draw()
  }
  animation = requestAnimationFrame(frame)
}

function updateAnimation() {
  cancelAnimationFrame(animation)
  animation = 0
  if (!motion.matches && !document.hidden) {
    previous = performance.now()
    animation = requestAnimationFrame(frame)
  }
}

function resize() {
  const node = canvas.value
  if (!node || !context) return
  const ratio = Math.min(1, Math.sqrt(1600000 / Math.max(1, node.clientWidth * node.clientHeight)))
  width = node.clientWidth
  height = node.clientHeight
  node.width = Math.round(width * ratio)
  node.height = Math.round(height * ratio)
  context.setTransform(ratio, 0, 0, ratio, 0, 0)
  draw()
}

function track(event: PointerEvent) {
  if (event.pointerType !== 'mouse') return
  pointer.x = event.clientX / Math.max(1, width) * 2 - 1
  pointer.y = event.clientY / Math.max(1, height) * 2 - 1
}

onMounted(() => {
  context = canvas.value?.getContext('2d') ?? null
  if (!context) return
  motion = window.matchMedia('(prefers-reduced-motion: reduce)')
  motion.addEventListener('change', updateAnimation)
  document.addEventListener('visibilitychange', updateAnimation)
  document.addEventListener('fullscreenchange', resize)
  window.addEventListener('resize', resize)
  window.addEventListener('pointermove', track, { passive: true })
  resize()
  updateAnimation()
})
onUnmounted(() => {
  cancelAnimationFrame(animation)
  motion?.removeEventListener('change', updateAnimation)
  document.removeEventListener('visibilitychange', updateAnimation)
  document.removeEventListener('fullscreenchange', resize)
  window.removeEventListener('resize', resize)
  window.removeEventListener('pointermove', track)
})
</script>

<style scoped>
.starfield { position:fixed; z-index:-2; inset:0; width:100%; height:100%; pointer-events:none }
</style>
