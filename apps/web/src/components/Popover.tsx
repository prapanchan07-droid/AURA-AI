import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { ChevronIcon } from './Icons'

interface Props {
  /** Text on the pill. */
  label: ReactNode
  title: string
  /** Which way the panel opens. */
  direction: 'up' | 'down'
  children: ReactNode
}

/** A pill button with a floating panel; closes on outside click and Escape. */
export function Popover({ label, title, direction, children }: Props) {
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const panelId = useId()

  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      setOpen(false)
      buttonRef.current?.focus()
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  return (
    <div className="popover" ref={rootRef}>
      <button
        ref={buttonRef}
        type="button"
        className="pill"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => setOpen((current) => !current)}
      >
        <span className="pill-label">{label}</span>
        <ChevronIcon />
      </button>
      {open && (
        <div id={panelId} className={`popover-panel popover-${direction}`} role="dialog" aria-label={title}>
          {children}
        </div>
      )}
    </div>
  )
}
