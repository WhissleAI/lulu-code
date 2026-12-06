export interface TranscriptSegment {
  text: string
  is_final: boolean
  metadata?: {
    emotion?: string
    intent?: string
    gender?: string
    age?: string
  }
  metadata_probs?: {
    emotion?: Array<{ token: string; probability: number }>
    intent?: Array<{ token: string; probability: number }>
  }
  speech_rate?: {
    words_per_minute: number
    filler_count: number
    filler_rate: number
    pause_count: number
  }
  speaker_change?: boolean
  speaker_embedding?: number[]
}

/** A name for the Arc ear's biasing list (whissle-model-server WS /v1/stream?ear=arc `context` message). */
export interface EarName {
  name: string
  kind?: string
  aliases?: string[]
}

/** True when `url` is a whissle-model-server ear (local Arc Transcriber), not the cloud ASR. */
export function isArcEar(url: string): boolean {
  return /\/v1\/stream(\?|$)/.test(url)
}

export class AsrStreamClient {
  private ws: WebSocket | null = null
  private url: string
  private local: boolean
  private names: EarName[]
  private lastArc: Record<string, any> | null = null
  private language: string
  private sampleRate: number
  private endResolve: (() => void) | null = null

  onTranscript: ((seg: TranscriptSegment) => void) | null = null
  onError: ((err: Error) => void) | null = null

  private token: string

  constructor(opts?: { url?: string; language?: string; sampleRate?: number; token?: string; names?: EarName[] }) {
    const base = opts?.url ?? process.env.WHISSLE_ASR_URL ?? "wss://api.whissle.ai/asr/stream"
    this.local = isArcEar(base)
    this.names = opts?.names ?? []
    // The local ear authenticates with the model server's per-install token in a header, never in the URL.
    this.token = this.local ? (opts?.token ?? process.env.WMS_TOKEN ?? "") : (opts?.token ?? process.env.WHISSLE_AUTH_TOKEN ?? "")
    this.url = this.token && !this.local ? `${base}?token=${encodeURIComponent(this.token)}` : base
    this.language = opts?.language ?? process.env.WHISSLE_ASR_LANGUAGE ?? "en"
    this.sampleRate = opts?.sampleRate ?? 16000
  }

  get connected(): boolean {
    return this.ws?.readyState === WebSocket.OPEN
  }

  connect(): Promise<void> {
    return new Promise((resolve, reject) => {
      if (this.connected) {
        resolve()
        return
      }

      // Node's WebSocket (undici) accepts headers as a non-standard init option.
      const ws = this.local && this.token
        ? new (WebSocket as any)(this.url, { headers: { "x-wms-token": this.token } }) as WebSocket
        : new WebSocket(this.url)
      ws.binaryType = "arraybuffer"

      const timeout = setTimeout(() => {
        reject(new Error("Voice server connection timed out"))
        try {
          ws.close()
        } catch {}
      }, 10_000)

      ws.addEventListener("open", () => {
        clearTimeout(timeout)
        this.ws = ws
        this.sendConfig()
        resolve()
      })

      ws.addEventListener("message", (ev: MessageEvent) => {
        if (typeof ev.data !== "string") return
        try {
          const msg = JSON.parse(ev.data)
          if (this.local) {
            this.handleEar(msg)
            return
          }
          if (msg.type === "transcript") {
            this.onTranscript?.({
              text: msg.text ?? "",
              is_final: msg.is_final !== false,
              metadata: msg.metadata,
              metadata_probs: msg.metadata_probs,
              speech_rate: msg.speech_rate,
              speaker_change: msg.speakerChange ?? false,
              speaker_embedding: msg.speakerEmbedding ?? undefined,
            })
          } else if (msg.type === "end") {
            this.endResolve?.()
            this.endResolve = null
            this.close()
          } else if (msg.type === "error") {
            this.onError?.(new Error(msg.message ?? "ASR error"))
          }
        } catch {}
      })

      ws.addEventListener("error", () => {
        clearTimeout(timeout)
        const err = new Error("Voice server connection failed")
        reject(err)
        this.onError?.(err)
      })

      ws.addEventListener("close", () => {
        clearTimeout(timeout)
        this.endResolve?.()
        this.endResolve = null
        this.ws = null
      })
    })
  }

  /** The Arc ear's messages -> the same TranscriptSegment flow the cloud ASR feeds. */
  private handleEar(msg: Record<string, any>): void {
    switch (msg.t) {
      case "ear":
        if (msg.available === false) this.onError?.(new Error(`Local Arc ear unavailable: ${msg.reason ?? "unknown"}`))
        break
      case "arc":
        this.lastArc = msg
        break
      case "words": {
        const arc = this.lastArc ?? {}
        const act = typeof arc.act === "string" ? arc.act : Array.isArray(arc.act) ? arc.act[0] : undefined
        this.onTranscript?.({
          text: msg.text ?? "",
          is_final: msg.final === true,
          metadata: msg.final ? { intent: act } : undefined,
        })
        if (msg.final) this.lastArc = null
        break
      }
      case "error":
        this.onError?.(new Error(msg.message ?? msg.code ?? "Arc ear error"))
        break
    }
  }

  private sendConfig(): void {
    if (this.local) {
      // Bias the ear toward this project's vocabulary: symbols, files, people from the Lulu ledger.
      if (this.names.length) this.ws?.send(JSON.stringify({ t: "context", names: this.names.slice(0, 80) }))
      return
    }
    this.ws?.send(
      JSON.stringify({
        type: "config",
        language: this.language,
        use_lm: true,
        sample_rate: this.sampleRate,
        metadata_prob: true,
        word_timestamps: true,
        speaker_embedding: true,
      }),
    )
  }

  sendPcm(pcm: Buffer): void {
    if (!this.connected || !this.ws) return
    const ab = pcm.buffer.slice(pcm.byteOffset, pcm.byteOffset + pcm.byteLength)
    this.ws.send(ab)
  }

  end(): Promise<void> {
    if (!this.connected || !this.ws) return Promise.resolve()
    return new Promise((resolve) => {
      this.endResolve = resolve
      this.ws!.send(JSON.stringify(this.local ? { t: "stop" } : { type: "end" }))
      setTimeout(() => {
        this.endResolve?.()
        this.endResolve = null
        this.close()
      }, 5_000)
    })
  }

  close(): void {
    try {
      this.ws?.close()
    } catch {}
    this.ws = null
  }
}
