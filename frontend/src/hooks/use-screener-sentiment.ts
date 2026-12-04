import { useEffect, useState } from 'react'
import { screenerApi, type SentimentHistoryResponse, type SentimentResponse } from '@panwatch/api'

export function useScreenerSentiment(date?: string, days = 0) {
  const [sentiment, setSentiment] = useState<SentimentResponse | null>(null)
  const [history, setHistory] = useState<SentimentHistoryResponse | null>(null)
  const [status, setStatus] = useState<'loading' | 'ready' | 'empty' | 'error'>('loading')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let currentPending = false
    let historyPending = false
    setStatus('loading')
    function load() {
      if (!currentPending) {
        currentPending = true
        void screenerApi.sentiment(date, signal).then(result => {
          if (signal.aborted) return
          if (result.available) setSentiment(result)
          setStatus(result.available ? 'ready' : 'empty')
        }).catch(() => { if (!signal.aborted) setStatus('error') })
          .finally(() => { currentPending = false })
      }
      if (days > 0 && !historyPending) {
        historyPending = true
        void screenerApi.sentimentHistory(days, date, signal)
          .then(result => { if (!signal.aborted && result.points.length) setHistory(result) })
          .catch(() => undefined)
          .finally(() => { historyPending = false })
      }
    }
    load()
    const timer = window.setInterval(() => { if (!document.hidden) load() }, 60000)
    return () => {
      controller.abort()
      window.clearInterval(timer)
    }
  }, [date, days, revision])

  return { sentiment, history, status, refresh: () => setRevision(value => value + 1) }
}
