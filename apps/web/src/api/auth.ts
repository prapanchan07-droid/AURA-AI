import { createClient, type Session, type SupabaseClient, type SupportedStorage } from '@supabase/supabase-js'
import { sanitizeErrorText } from './errors'

export interface AuthUserSummary {
  id: string
  email: string | null
}

/**
 * In-memory storage adapter for Supabase Auth so access/refresh tokens never touch
 * localStorage, sessionStorage, or cookies.
 */
export function createMemoryAuthStorage(): SupportedStorage {
  const store = new Map<string, string>()
  return {
    getItem: (key) => store.get(key) ?? null,
    setItem: (key, value) => {
      store.set(key, value)
    },
    removeItem: (key) => {
      store.delete(key)
    },
  }
}

const supabaseUrl = (import.meta.env.VITE_SUPABASE_URL as string | undefined)?.trim() ?? ''
const supabaseAnonKey = (import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined)?.trim() ?? ''

let cachedClient: SupabaseClient | null = null
let currentAccessToken: string | null = null
const memoryStorage = createMemoryAuthStorage()

export function isSupabaseConfigured(): boolean {
  return Boolean(supabaseUrl && supabaseAnonKey)
}

export function hasOAuthCallbackParams(
  locationLike?: { search?: string; hash?: string } | null,
): boolean {
  const loc = locationLike ?? (typeof window !== 'undefined' ? window.location : null)
  if (!loc) return false
  const search = loc.search ?? ''
  const hash = loc.hash ?? ''
  return (
    /(?:^|[?&])(?:code|error|error_description)=/i.test(search) ||
    /(?:^|[#&])(?:access_token|refresh_token|error|error_description|code)=/i.test(hash)
  )
}

export function shouldDetectSessionInUrl(
  locationLike?: { search?: string; hash?: string } | null,
): boolean {
  if (hasOAuthCallbackParams(locationLike)) return true
  return typeof window !== 'undefined'
}

export function getSupabaseClient(): SupabaseClient | null {
  if (!isSupabaseConfigured()) return null
  if (!cachedClient) {
    cachedClient = createClient(supabaseUrl, supabaseAnonKey, {
      auth: {
        storage: memoryStorage,
        flowType: 'implicit',
        persistSession: true,
        autoRefreshToken: true,
        detectSessionInUrl: shouldDetectSessionInUrl(),
      },
    })
  }
  return cachedClient
}

function applySession(session: Session | null): AuthUserSummary | null {
  currentAccessToken = session?.access_token ?? null
  if (!session?.user) return null
  return {
    id: session.user.id,
    email: session.user.email ?? null,
  }
}

export function setAccessTokenForTesting(token: string | null): void {
  currentAccessToken = token
}

export function getAuthHeaders(): Record<string, string> {
  return currentAccessToken ? { Authorization: `Bearer ${currentAccessToken}` } : {}
}

export async function getInitialAuthUser(): Promise<AuthUserSummary | null> {
  const client = getSupabaseClient()
  if (!client) {
    currentAccessToken = null
    return null
  }
  const { data, error } = await client.auth.getSession()
  if (error) {
    currentAccessToken = null
    return null
  }
  return applySession(data.session)
}

export function subscribeAuthChanges(
  onUserChange: (user: AuthUserSummary | null) => void,
): () => void {
  const client = getSupabaseClient()
  if (!client) return () => undefined
  const {
    data: { subscription },
  } = client.auth.onAuthStateChange((_event, session) => {
    onUserChange(applySession(session))
  })
  return () => {
    subscription.unsubscribe()
  }
}

export async function signInWithEmail(
  email: string,
  password: string,
): Promise<{ user: AuthUserSummary | null; error?: string }> {
  const client = getSupabaseClient()
  if (!client) return { user: null, error: 'Authentication is not configured.' }
  const { data, error } = await client.auth.signInWithPassword({
    email: email.trim(),
    password,
  })
  if (error) {
    return { user: null, error: sanitizeErrorText(error.message) || 'Could not sign in.' }
  }
  return { user: applySession(data.session) }
}

export async function signUpWithEmail(
  email: string,
  password: string,
): Promise<{ user: AuthUserSummary | null; needsConfirmation: boolean; error?: string }> {
  const client = getSupabaseClient()
  if (!client) {
    return { user: null, needsConfirmation: false, error: 'Authentication is not configured.' }
  }
  const { data, error } = await client.auth.signUp({
    email: email.trim(),
    password,
  })
  if (error) {
    return {
      user: null,
      needsConfirmation: false,
      error: sanitizeErrorText(error.message) || 'Could not create account.',
    }
  }
  const user = applySession(data.session)
  return {
    user,
    needsConfirmation: Boolean(data.user && !data.session),
  }
}

export async function signInWithGoogle(): Promise<{ error?: string }> {
  const client = getSupabaseClient()
  if (!client) return { error: 'Authentication is not configured.' }
  const redirectTo = typeof window !== 'undefined' ? window.location.origin : undefined
  const { error } = await client.auth.signInWithOAuth({
    provider: 'google',
    ...(redirectTo ? { options: { redirectTo } } : {}),
  })
  if (error) {
    return { error: sanitizeErrorText(error.message) || 'Could not start Google sign-in.' }
  }
  return {}
}

export async function signOutUser(): Promise<{ error?: string }> {
  const client = getSupabaseClient()
  currentAccessToken = null
  if (!client) return {}
  const { error } = await client.auth.signOut()
  if (error) {
    return { error: sanitizeErrorText(error.message) || 'Could not sign out cleanly.' }
  }
  return {}
}
