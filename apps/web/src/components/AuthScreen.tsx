import type { FormEvent } from 'react'

interface Props {
  authMode: 'signin' | 'signup'
  email: string
  password: string
  busy: boolean
  error: string | undefined
  notice: string | undefined
  onEmail: (value: string) => void
  onPassword: (value: string) => void
  onSubmit: (event: FormEvent<HTMLFormElement>) => void
  onGoogle: () => void
  onToggleMode: () => void
}

export function AuthScreen({
  authMode,
  email: authEmail,
  password: authPassword,
  busy: authBusy,
  error: authError,
  notice: authNotice,
  onEmail,
  onPassword,
  onSubmit,
  onGoogle,
  onToggleMode,
}: Props) {
    return (
      <main className="auth-screen">
        <section className="auth-card" aria-label="Account sign in">
          <div className="auth-brand">
            <span className="auth-brand-mark" aria-hidden="true">A</span>
            <span className="auth-brand-name">AURA AI</span>
          </div>
          <h1 className="auth-greeting">
            {authMode === 'signin' ? 'Hi, Welcome Back!' : 'Create your AURA account'}
          </h1>

          <form className="auth-form" onSubmit={onSubmit}>
            <label className="auth-field" htmlFor="auth-email">
              <span>Username</span>
              <input
                id="auth-email"
                type="email"
                value={authEmail}
                onChange={(event) => onEmail(event.target.value)}
                placeholder="you@example.com"
                autoComplete="email"
                required
                disabled={authBusy}
              />
            </label>

            <label className="auth-field" htmlFor="auth-password">
              <span>Password</span>
              <input
                id="auth-password"
                type="password"
                value={authPassword}
                onChange={(event) => onPassword(event.target.value)}
                placeholder="Enter your password"
                autoComplete={authMode === 'signin' ? 'current-password' : 'new-password'}
                minLength={6}
                required
                disabled={authBusy}
              />
            </label>

            <button className="auth-submit" type="submit" disabled={authBusy}>
              {authBusy ? 'Please wait…' : authMode === 'signin' ? 'Login' : 'Create account'}
            </button>
          </form>

          <div className="auth-divider" aria-hidden="true">
            <span>Or</span>
          </div>

          <button
            className="auth-google"
            type="button"
            onClick={onGoogle}
            disabled={authBusy}
          >
            <svg className="auth-google-icon" viewBox="0 0 24 24" aria-hidden="true">
              <path
                fill="#4285F4"
                d="M23.49 12.27c0-.79-.07-1.54-.2-2.27H12v4.51h6.47a5.54 5.54 0 0 1-2.4 3.64v3.02h3.88c2.27-2.09 3.54-5.17 3.54-8.9z"
              />
              <path
                fill="#34A853"
                d="M12 24c3.24 0 5.95-1.07 7.94-2.91l-3.88-3.02c-1.07.72-2.44 1.15-4.06 1.15-3.12 0-5.77-2.11-6.72-4.96H1.28v3.11A12 12 0 0 0 12 24z"
              />
              <path
                fill="#FBBC05"
                d="M5.28 14.26A7.2 7.2 0 0 1 4.9 12c0-.78.14-1.54.38-2.26V6.63H1.28A12 12 0 0 0 0 12c0 1.94.46 3.77 1.28 5.37l4-3.11z"
              />
              <path
                fill="#EA4335"
                d="M12 4.78c1.76 0 3.34.61 4.58 1.8l3.44-3.44C17.95 1.19 15.24 0 12 0 7.31 0 3.26 2.69 1.28 6.63l4 3.11c.95-2.85 3.6-4.96 6.72-4.96z"
              />
            </svg>
            <span>Continue with Google</span>
          </button>

          <div className="auth-footer">
            <span>{authMode === 'signin' ? 'New to AURA?' : 'Already have an account?'}</span>
            <button
              className="auth-switch"
              type="button"
              disabled={authBusy}
              onClick={onToggleMode}
            >
              {authMode === 'signin' ? 'Create account' : 'Login'}
            </button>
          </div>

          {authError && <p className="auth-error" role="alert">{authError}</p>}
          {authNotice && <p className="auth-notice" role="status">{authNotice}</p>}
        </section>
      </main>
    )
}
