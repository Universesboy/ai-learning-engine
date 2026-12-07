// Speaking a note instead of typing it.
//
// Online (iPhone home-screen app included) the recording is sent to the app's own speech-to-text (Workers AI
// Whisper, about $0.0005 a minute): the browser's built-in SpeechRecognition is not dependable in an iOS
// home-screen app, while recording with MediaRecorder is. The recording is decoded by the browser and
// re-encoded as 16 kHz mono WAV before sending, so it works whatever container the browser recorded in
// (Safari: MP4/AAC, Chrome: WebM/Opus). The recording is kept with the note (voice_key).
//
// Elsewhere (the app on the PC, where there is no Worker) the browser's SpeechRecognition is used if it has
// one; otherwise the box says to use the keyboard's microphone (iPhone) or Win+H (Windows).
import { useEffect, useRef, useState } from 'react'
import { api, post } from './api'

const MAX_SECONDS = 300
let config: Promise<{ voice: boolean }> | null = null
const getConfig = () => (config ??= api<{ voice: boolean }>('/upload/config').catch(() => ({ voice: false })))

type Rec = { lang: string; continuous: boolean; interimResults: boolean; start(): void; stop(): void
  onresult: ((e: any) => void) | null; onerror: ((e: any) => void) | null; onend: (() => void) | null }
const SpeechCtor = (): (new () => Rec) | undefined => (window as any).SpeechRecognition ?? (window as any).webkitSpeechRecognition

function pickMime() {
  const MR = (window as any).MediaRecorder
  if (!MR) return null
  for (const t of ['audio/mp4', 'audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus']) if (MR.isTypeSupported?.(t)) return t
  return ''
}

/** Decodes any recording and writes 16 kHz mono 16-bit WAV (what speech models expect). */
async function toWav16k(blob: Blob): Promise<Blob> {
  const AC = (window as any).AudioContext ?? (window as any).webkitAudioContext
  const ctx: AudioContext = new AC()
  const decoded = await ctx.decodeAudioData(await blob.arrayBuffer())
  ctx.close().catch(() => {})
  const rate = 16000
  const off = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * rate)), rate)
  const src = off.createBufferSource()
  src.buffer = decoded
  src.connect(off.destination)
  src.start()
  const pcm = (await off.startRendering()).getChannelData(0)
  const buf = new ArrayBuffer(44 + pcm.length * 2)
  const v = new DataView(buf)
  const str = (o: number, s: string) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)) }
  str(0, 'RIFF'); v.setUint32(4, 36 + pcm.length * 2, true); str(8, 'WAVE'); str(12, 'fmt ')
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true)
  v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, 'data'); v.setUint32(40, pcm.length * 2, true)
  for (let i = 0; i < pcm.length; i++) v.setInt16(44 + i * 2, Math.max(-1, Math.min(1, pcm[i])) * 0x7fff, true)
  return new Blob([buf], { type: 'audio/wav' })
}

export type VoiceMode = 'server' | 'browser' | 'none'

/** How a note can be spoken here: the app's own speech-to-text, the browser's, or not at all. */
export const detectMode = (): Promise<VoiceMode> => getConfig().then(c => {
  const canRecord = !!navigator.mediaDevices?.getUserMedia && pickMime() !== null
  return c.voice && canRecord ? 'server' : SpeechCtor() ? 'browser' : 'none'
})

/** The voice mode, for a button outside the note box (null until known). */
export function useVoiceMode() {
  const [mode, setMode] = useState<VoiceMode | null>(null)
  useEffect(() => { let live = true; detectMode().then(m => { if (live) setMode(m) }); return () => { live = false } }, [])
  return mode
}
export interface VoiceResult { text: string; key?: string }

/** known: the mode when the caller already has it, so start() works in the very tap that opens the box */
export function useVoice(onText: (r: VoiceResult) => void, known?: VoiceMode | null) {
  const [mode, setMode] = useState<VoiceMode | null>(known ?? null)
  const [state, setState] = useState<'idle' | 'recording' | 'transcribing'>('idle')
  const [seconds, setSeconds] = useState(0)
  const [interim, setInterim] = useState('')
  const [error, setError] = useState<string | null>(null)
  const cb = useRef(onText); cb.current = onText
  const stopRef = useRef<() => void>(() => {})

  useEffect(() => {
    let live = true
    detectMode().then(m => { if (live) setMode(m) })
    return () => { live = false; stopRef.current() }
  }, [])

  const startServer = async () => {
    let stream: MediaStream
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }) }
    catch { setError('没有麦克风权限：在系统设置里允许这个网页使用麦克风，或者用键盘上的麦克风听写。'); return }
    const mime = pickMime() || undefined
    const rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined)
    const chunks: Blob[] = []
    const started = Date.now()
    const timer = setInterval(() => {
      const s = Math.floor((Date.now() - started) / 1000)
      setSeconds(s)
      if (s >= MAX_SECONDS) stop()
    }, 250)
    // iOS home-screen apps can keep the microphone busy unless every track is stopped
    const release = () => { clearInterval(timer); stream.getTracks().forEach(t => t.stop()) }
    const stop = () => { if (rec.state !== 'inactive') rec.stop(); else release() }
    stopRef.current = stop
    rec.ondataavailable = e => { if (e.data.size) chunks.push(e.data) }
    rec.onstop = async () => {
      release()
      const blob = new Blob(chunks, { type: rec.mimeType || mime || 'audio/mp4' })
      if (Date.now() - started < 700 || blob.size < 1000) { setState('idle'); return }
      setState('transcribing')
      try {
        const wav = await toWav16k(blob)
        const r = await fetch('/api/voice/transcribe', { method: 'POST', headers: { 'content-type': 'audio/wav' }, body: wav })
        const j = await r.json().catch(() => ({}))
        if (!r.ok && !j.key) throw new Error(j.detail || `识别失败（${r.status}）`)
        let text: string = j.text || ''
        if (text) text = (await post<{ text: string }>('/voice/simplify', { text }).catch(() => ({ text }))).text
        if (!text) setError(j.detail || '没听清，再说一次，或者用键盘上的麦克风听写。')
        cb.current({ text, key: j.key })
      } catch (e: any) {
        setError(`${e.message || e}。可以改用键盘上的麦克风听写。`)
      } finally { setState('idle') }
    }
    rec.start(1000)
    setSeconds(0); setError(null); setState('recording')
  }

  const startBrowser = () => {
    const Ctor = SpeechCtor()
    if (!Ctor) return
    const r = new Ctor()
    r.lang = 'zh-CN'; r.continuous = true; r.interimResults = true
    r.onresult = (e: any) => {
      let tmp = ''
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const res = e.results[i]
        if (res.isFinal) cb.current({ text: res[0].transcript }); else tmp += res[0].transcript
      }
      setInterim(tmp)
    }
    r.onerror = (e: any) => setError(e.error === 'not-allowed' ? '没有麦克风权限。' : `语音识别出错（${e.error}），可以用 Win+H 或键盘上的麦克风听写。`)
    r.onend = () => { setState('idle'); setInterim('') }
    stopRef.current = () => r.stop()
    try { r.start(); setError(null); setState('recording') } catch (e: any) { setError(e.message) }
  }

  const start = () => { setError(null); if (mode === 'server') void startServer(); else if (mode === 'browser') startBrowser() }
  const stop = () => stopRef.current()
  return { mode, state, seconds, interim, error, start, stop, setError }
}
