import type { ReactNode } from 'react'

function Icon({ children, size = 18 }: { children: ReactNode; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {children}
    </svg>
  )
}

export const SidebarIcon = () => (
  <Icon><rect x="3" y="4" width="18" height="16" rx="2.5" /><path d="M9 4v16" /></Icon>
)
export const PlusIcon = () => <Icon><path d="M12 5v14M5 12h14" /></Icon>
export const TrashIcon = () => (
  <Icon size={15}><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3" /></Icon>
)
export const ChevronIcon = () => <Icon size={14}><path d="m6 9 6 6 6-6" /></Icon>
export const MicIcon = () => (
  <Icon><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></Icon>
)
export const SendIcon = () => <Icon><path d="M12 19V5M5.5 11.5 12 5l6.5 6.5" /></Icon>
export const CopyIcon = () => (
  <Icon size={15}><rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15V5a1 1 0 0 1 1-1h9" /></Icon>
)
export const CheckIcon = () => <Icon size={15}><path d="m5 13 4 4L19 7" /></Icon>
export const SpeakerIcon = () => (
  <Icon size={15}><path d="M11 5 6 9H3v6h3l5 4zM15.5 9a4 4 0 0 1 0 6M18.5 6.5a8 8 0 0 1 0 11" /></Icon>
)
export const StopIcon = () => <Icon size={15}><rect x="6" y="6" width="12" height="12" rx="2" /></Icon>
export const CloseIcon = () => <Icon size={15}><path d="M6 6l12 12M18 6 6 18" /></Icon>
