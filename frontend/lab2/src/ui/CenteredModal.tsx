import {useEffect, useId, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode} from 'react';
import {createPortal} from 'react-dom';
import {IconButton} from '../Icon';

export interface CenteredModalProps {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle?: string;
  children: ReactNode;
  footer?: ReactNode;
  width?: number;
  className?: string;
  /** `'blur'` (default) dims & blurs backdrop; `'none'` leaves the live map clear & interactive. */
  backdrop?: 'blur' | 'none';
  /** Allows dragging the modal window by its header within viewport bounds. */
  draggable?: boolean;
}

export function CenteredModal({
  open,
  onClose,
  title,
  subtitle,
  children,
  footer,
  width = 440,
  className = '',
  backdrop = 'blur',
  draggable = false,
}: CenteredModalProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const [offset, setOffset] = useState({x: 0, y: 0});
  const [dragging, setDragging] = useState(false);
  const dragState = useRef<{startX: number; startY: number; origX: number; origY: number; minX: number; maxX: number; minY: number; maxY: number} | null>(null);

  useEffect(() => {
    if (!open) {
      setOffset({x: 0, y: 0});
      return;
    }
    const previousFocus = document.activeElement as HTMLElement | null;
    dialogRef.current?.focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      previousFocus?.focus?.();
    };
  }, [open, onClose]);

  function onHeaderPointerDown(event: ReactPointerEvent<HTMLElement>) {
    if (!draggable || event.button !== 0) return;
    if ((event.target as HTMLElement).closest('button, input, a')) return;
    const dialog = dialogRef.current;
    if (!dialog) return;
    const rect = dialog.getBoundingClientRect();
    const margin = 12;
    const minX = offset.x - (rect.left - margin);
    const maxX = offset.x + (window.innerWidth - margin - rect.right);
    const minY = offset.y - (rect.top - margin);
    const maxY = offset.y + (window.innerHeight - margin - rect.bottom);

    dragState.current = {
      startX: event.clientX,
      startY: event.clientY,
      origX: offset.x,
      origY: offset.y,
      minX,
      maxX,
      minY,
      maxY,
    };
    setDragging(true);
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function onHeaderPointerMove(event: ReactPointerEvent<HTMLElement>) {
    const state = dragState.current;
    if (!state) return;
    const nextX = Math.max(state.minX, Math.min(state.maxX, state.origX + (event.clientX - state.startX)));
    const nextY = Math.max(state.minY, Math.min(state.maxY, state.origY + (event.clientY - state.startY)));
    setOffset({x: nextX, y: nextY});
  }

  function onHeaderPointerUp(event: ReactPointerEvent<HTMLElement>) {
    if (!dragState.current) return;
    dragState.current = null;
    setDragging(false);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  }

  if (!open) return null;

  return createPortal(
    <div
      className={`ui-modal-backdrop ${backdrop === 'none' ? 'is-clear' : ''}`.trim()}
      role="presentation"
      onMouseDown={event => {
        if (backdrop !== 'none' && event.target === event.currentTarget) onClose();
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal={backdrop !== 'none'}
        aria-labelledby={titleId}
        tabIndex={-1}
        className={`ui-modal ${draggable ? 'is-draggable' : ''} ${dragging ? 'is-dragging' : ''} ${className}`.trim()}
        style={{
          width: `min(${width}px, calc(100vw - 32px))`,
          transform: offset.x || offset.y ? `translate3d(${offset.x}px, ${offset.y}px, 0)` : undefined,
        }}
      >
        <header
          className="ui-modal-header"
          onPointerDown={onHeaderPointerDown}
          onPointerMove={onHeaderPointerMove}
          onPointerUp={onHeaderPointerUp}
          onPointerCancel={onHeaderPointerUp}
        >
          <div className="ui-modal-heading">
            <h2 id={titleId}>{title}</h2>
            {subtitle ? <p className="ui-modal-subtitle">{subtitle}</p> : null}
          </div>
          <IconButton name="close" label="关闭弹窗" onClick={onClose} />
        </header>
        <div className="ui-modal-body">{children}</div>
        {footer ? <footer className="ui-modal-footer">{footer}</footer> : null}
      </div>
    </div>,
    document.body,
  );
}
