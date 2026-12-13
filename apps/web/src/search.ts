import type { ChatSource } from './types/chat'

// A guess used only for the waiting label: the reply is not streamed, so the browser cannot
// know whether the server is searching. The server decides for itself.
const FRESHNESS =
  /\b(latest|news|headlines|weather|forecast|prices?|stocks?|scores?|who won|release date|search (for|the web|online)|look ?up|today|tonight|this week|right now)\b/i

export function likelyNeedsSearch(message: string): boolean {
  return FRESHNESS.test(message)
}

/** Only http(s) links are ever rendered. */
export function safeSources(sources: ChatSource[] | undefined): ChatSource[] {
  return (sources ?? []).filter((source) => /^https?:\/\//i.test(source.url))
}

export function sourceLabel(source: ChatSource): string {
  try {
    return new URL(source.url).hostname.replace(/^www\./, '')
  } catch {
    return source.title
  }
}
