import type { ConversationSummary } from '../types/chat'
import type { ListStatus } from '../useConversations'
import { PlusIcon, SidebarIcon, TrashIcon } from './Icons'

export type ApiState = 'checking' | 'online' | 'offline'

interface Props {
  open: boolean
  onClose: () => void
  onNewChat: () => void
  conversations: ConversationSummary[]
  listStatus: ListStatus
  /** Past chats are listed only for signed-in users. */
  signedIn: boolean
  activeId: string | undefined
  onSelect: (conversationId: string) => void
  onDelete: (conversation: ConversationSummary) => void
  onReload: () => void
  apiState: ApiState
  serviceVersion: string | null
  onRetry: () => void
  userEmail: string | null
  onSignOut: () => void
  signOutBusy: boolean
}

export function Sidebar(props: Props) {
  const status =
    props.apiState === 'checking'
      ? 'Connecting to AURA'
      : props.apiState === 'online' ? 'AURA is ready' : 'API is offline'

  return (
    <>
      {props.open && <div className="backdrop" onClick={props.onClose} aria-hidden="true" />}
      <aside className={`sidebar${props.open ? ' is-open' : ''}`} aria-label="Chats">
        <div className="sidebar-top">
          <span className="brand">
            <span className="brand-mark" aria-hidden="true">A</span>
            AURA
          </span>
          <button type="button" className="icon-button" onClick={props.onClose} aria-label="Close sidebar">
            <SidebarIcon />
          </button>
        </div>
        <button type="button" className="new-chat" onClick={props.onNewChat}>
          <PlusIcon />
          New chat
          <kbd>Ctrl K</kbd>
        </button>

        <nav className="recents" aria-label="Recent chats">
          <p className="menu-heading">Recents</p>
          {!props.signedIn && <p className="recents-note">Sign-in is off, so past chats aren’t listed.</p>}
          {props.signedIn && props.listStatus === 'loading' && <p className="recents-note">Loading chats…</p>}
          {props.signedIn && props.listStatus === 'error' && (
            <p className="recents-note">
              Couldn’t load your chats.{' '}
              <button type="button" className="link-button" onClick={props.onReload}>Retry</button>
            </p>
          )}
          {props.signedIn && props.listStatus === 'ready' && props.conversations.length === 0 && (
            <p className="recents-note">No chats yet.</p>
          )}
          <ul>
            {props.conversations.map((item) => (
              <li key={item.conversation_id} className={item.conversation_id === props.activeId ? 'is-active' : ''}>
                <button
                  type="button"
                  className="recent-open"
                  aria-current={item.conversation_id === props.activeId ? 'page' : undefined}
                  onClick={() => props.onSelect(item.conversation_id)}
                  title={item.title}
                >
                  {item.title}
                </button>
                <button
                  type="button"
                  className="icon-button recent-delete"
                  onClick={() => props.onDelete(item)}
                  aria-label={`Delete chat: ${item.title}`}
                >
                  <TrashIcon />
                </button>
              </li>
            ))}
          </ul>
        </nav>

        <div className="sidebar-footer">
          <div className="connection" role="status" title={props.serviceVersion ?? undefined}>
            <span className={`status-dot ${props.apiState}`} />
            {status}
            {props.apiState === 'offline' && (
              <button type="button" className="link-button" onClick={props.onRetry}>Retry</button>
            )}
          </div>
          {props.userEmail !== null && (
            <div className="account">
              <span className="avatar" aria-hidden="true">{(props.userEmail[0] ?? 'A').toUpperCase()}</span>
              <span className="account-email" title={props.userEmail}>{props.userEmail}</span>
              <button type="button" className="link-button" onClick={props.onSignOut} disabled={props.signOutBusy}>
                Sign out
              </button>
            </div>
          )}
        </div>
      </aside>
    </>
  )
}
