import {useEffect, useLayoutEffect, useRef, useState, type ReactNode} from 'react';
import {createPortal} from 'react-dom';

export interface FloatingMenuItem {
  id: string;
  label: string;
  icon?: ReactNode;
  danger?: boolean;
  disabled?: boolean;
  shortcut?: string;
  onSelect?: () => void;
  /** Optional submenu items revealed on hover. */
  children?: FloatingMenuItem[];
}

export interface FloatingMenuGroup {
  id?: string;
  items: FloatingMenuItem[];
}

export interface FloatingPopoverProps {
  open: boolean;
  onClose: () => void;
  /** Element to anchor to (for `...` overflow triggers). */
  anchorEl?: HTMLElement | null;
  /** Viewport coordinates (for right-click context menus). Takes precedence over `anchorEl`. */
  point?: {x: number; y: number} | null;
  /** Horizontal alignment relative to `anchorEl`. Defaults to `'end'` (right-aligned). */
  align?: 'start' | 'end';
  /** Structured 3-section grouped menu items. */
  groups?: FloatingMenuGroup[];
  /** Optional custom content instead of `groups`. */
  children?: ReactNode;
  ariaLabel?: string;
  className?: string;
  minWidth?: number;
  maxWidth?: number;
}

const VIEWPORT_MARGIN = 8;
const ANCHOR_GAP = 6;

export function FloatingPopover({
  open,
  onClose,
  anchorEl,
  point,
  align = 'end',
  groups,
  children,
  ariaLabel = '操作菜单',
  className = '',
  minWidth = 168,
  maxWidth = 220,
}: FloatingPopoverProps) {
  const panelRef = useRef<HTMLDivElement>(null);
  const subPanelRef = useRef<HTMLDivElement>(null);
  const [coords, setCoords] = useState<{top: number; left: number; placed: boolean; originY: 'top' | 'bottom'}>({
    top: -9999,
    left: -9999,
    placed: false,
    originY: 'top',
  });
  const [activeIndex, setActiveIndex] = useState(-1);
  const [submenu, setSubmenu] = useState<{item: FloatingMenuItem; anchorRect: DOMRect} | null>(null);
  const [subCoords, setSubCoords] = useState<{top: number; left: number; placed: boolean}>({top: -9999, left: -9999, placed: false});

  const visibleGroups = (groups ?? [])
    .map(group => ({...group, items: group.items.filter(Boolean)}))
    .filter(group => group.items.length > 0);
  const flatItems = visibleGroups.flatMap(group => group.items);

  useLayoutEffect(() => {
    if (!open) {
      setCoords(prev => (prev.placed ? {...prev, placed: false} : prev));
      setActiveIndex(-1);
      setSubmenu(null);
      return;
    }

    const computePosition = () => {
      const panel = panelRef.current;
      if (!panel) return;
      const panelRect = panel.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;

      let left = VIEWPORT_MARGIN;
      let top = VIEWPORT_MARGIN;
      let originY: 'top' | 'bottom' = 'top';

      if (point) {
        left = point.x;
        top = point.y;
        if (left + panelRect.width > vw - VIEWPORT_MARGIN) {
          left = Math.max(VIEWPORT_MARGIN, point.x - panelRect.width);
        }
        if (top + panelRect.height > vh - VIEWPORT_MARGIN) {
          top = Math.max(VIEWPORT_MARGIN, point.y - panelRect.height);
          originY = 'bottom';
        }
      } else if (anchorEl) {
        const rect = anchorEl.getBoundingClientRect();
        left = align === 'end' ? rect.right - panelRect.width : rect.left;
        if (left + panelRect.width > vw - VIEWPORT_MARGIN) {
          left = vw - VIEWPORT_MARGIN - panelRect.width;
        }
        if (left < VIEWPORT_MARGIN) {
          left = VIEWPORT_MARGIN;
        }

        const spaceBelow = vh - rect.bottom - ANCHOR_GAP - VIEWPORT_MARGIN;
        const spaceAbove = rect.top - ANCHOR_GAP - VIEWPORT_MARGIN;
        if (panelRect.height <= spaceBelow || spaceBelow >= spaceAbove) {
          top = Math.min(rect.bottom + ANCHOR_GAP, vh - VIEWPORT_MARGIN - panelRect.height);
          originY = 'top';
        } else {
          top = Math.max(VIEWPORT_MARGIN, rect.top - ANCHOR_GAP - panelRect.height);
          originY = 'bottom';
        }
      }

      setCoords({top: Math.max(VIEWPORT_MARGIN, top), left: Math.max(VIEWPORT_MARGIN, left), placed: true, originY});
    };

    computePosition();
    window.addEventListener('resize', computePosition);
    window.addEventListener('scroll', computePosition, true);
    return () => {
      window.removeEventListener('resize', computePosition);
      window.removeEventListener('scroll', computePosition, true);
    };
  }, [open, anchorEl, point?.x, point?.y, align, flatItems.length]);

  useLayoutEffect(() => {
    if (!submenu) {
      setSubCoords(prev => (prev.placed ? {...prev, placed: false} : prev));
      return;
    }
    const subPanel = subPanelRef.current;
    const parentPanel = panelRef.current;
    if (!subPanel || !parentPanel) return;
    const subRect = subPanel.getBoundingClientRect();
    const parentRect = parentPanel.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    let left = parentRect.right + 4;
    if (left + subRect.width > vw - VIEWPORT_MARGIN) {
      left = Math.max(VIEWPORT_MARGIN, parentRect.left - subRect.width - 4);
    }
    let top = submenu.anchorRect.top - 4;
    if (top + subRect.height > vh - VIEWPORT_MARGIN) {
      top = Math.max(VIEWPORT_MARGIN, vh - VIEWPORT_MARGIN - subRect.height);
    }
    setSubCoords({top: Math.max(VIEWPORT_MARGIN, top), left, placed: true});
  }, [submenu]);

  useEffect(() => {
    if (!open) return;

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (panelRef.current?.contains(target) || subPanelRef.current?.contains(target)) return;
      if (!point && anchorEl?.contains(target)) return;
      onClose();
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        onClose();
        anchorEl?.focus();
        return;
      }
      if (!flatItems.length) return;
      const enabledIndices = flatItems
        .map((item, idx) => (item.disabled ? -1 : idx))
        .filter(idx => idx >= 0);
      if (!enabledIndices.length) return;

      if (event.key === 'ArrowDown') {
        event.preventDefault();
        setActiveIndex(prev => {
          const pos = enabledIndices.indexOf(prev);
          return enabledIndices[(pos + 1) % enabledIndices.length];
        });
      } else if (event.key === 'ArrowUp') {
        event.preventDefault();
        setActiveIndex(prev => {
          const pos = enabledIndices.indexOf(prev);
          return enabledIndices[(pos <= 0 ? enabledIndices.length - 1 : pos - 1)];
        });
      } else if (event.key === 'Home') {
        event.preventDefault();
        setActiveIndex(enabledIndices[0]);
      } else if (event.key === 'End') {
        event.preventDefault();
        setActiveIndex(enabledIndices[enabledIndices.length - 1]);
      } else if ((event.key === 'Enter' || event.key === ' ') && activeIndex >= 0) {
        const chosen = flatItems[activeIndex];
        if (chosen && !chosen.disabled && chosen.onSelect) {
          event.preventDefault();
          onClose();
          chosen.onSelect();
        }
      }
    };

    document.addEventListener('pointerdown', handlePointerDown, true);
    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown, true);
      document.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [open, onClose, anchorEl, point, flatItems, activeIndex]);

  if (!open) return null;

  let runningIndex = 0;

  return createPortal(
    <>
      <div
        ref={panelRef}
        role={groups ? 'menu' : 'dialog'}
        aria-label={ariaLabel}
        className={`ui-popover ${coords.placed ? 'is-placed' : ''} ${coords.originY === 'bottom' ? 'origin-bottom' : 'origin-top'} ${className}`.trim()}
        style={{
          top: coords.top,
          left: coords.left,
          minWidth,
          maxWidth,
        }}
        onContextMenu={event => event.preventDefault()}
      >
        {groups ? (
          visibleGroups.map((group, groupIdx) => (
            <div className="ui-popover-group" role="group" key={group.id ?? groupIdx}>
              {group.items.map(item => {
                const itemIndex = runningIndex++;
                const hasSub = Boolean(item.children?.length);
                const isActive = itemIndex === activeIndex || submenu?.item.id === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    role="menuitem"
                    aria-haspopup={hasSub ? 'menu' : undefined}
                    aria-expanded={hasSub ? submenu?.item.id === item.id : undefined}
                    disabled={item.disabled}
                    className={`ui-popover-item ${item.danger ? 'is-danger' : ''} ${isActive ? 'is-active' : ''}`.trim()}
                    onMouseEnter={event => {
                      if (item.disabled) return;
                      setActiveIndex(itemIndex);
                      if (hasSub) {
                        setSubmenu({item, anchorRect: event.currentTarget.getBoundingClientRect()});
                      } else {
                        setSubmenu(null);
                      }
                    }}
                    onClick={event => {
                      if (item.disabled) return;
                      if (hasSub) {
                        setSubmenu({item, anchorRect: event.currentTarget.getBoundingClientRect()});
                        return;
                      }
                      onClose();
                      item.onSelect?.();
                    }}
                  >
                    {item.icon ? <span className="ui-popover-icon" aria-hidden="true">{item.icon}</span> : null}
                    <span className="ui-popover-label">{item.label}</span>
                    {item.shortcut ? <span className="ui-popover-shortcut">{item.shortcut}</span> : null}
                    {hasSub ? (
                      <svg className="ui-popover-submenu-arrow" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                        <path d="M5.5 3.75 10.25 8 5.5 12.25" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                      </svg>
                    ) : null}
                  </button>
                );
              })}
            </div>
          ))
        ) : (
          children
        )}
      </div>

      {submenu && submenu.item.children?.length ? (
        <div
          ref={subPanelRef}
          role="menu"
          aria-label={submenu.item.label}
          className={`ui-popover ui-popover-sub ${subCoords.placed ? 'is-placed' : ''}`}
          style={{
            top: subCoords.top,
            left: subCoords.left,
            minWidth: 148,
            maxWidth: 200,
          }}
          onContextMenu={event => event.preventDefault()}
        >
          {submenu.item.children.map(child => (
            <button
              key={child.id}
              type="button"
              role="menuitem"
              disabled={child.disabled}
              className={`ui-popover-item ${child.danger ? 'is-danger' : ''}`.trim()}
              onClick={() => {
                if (child.disabled) return;
                onClose();
                child.onSelect?.();
              }}
            >
              {child.icon ? <span className="ui-popover-icon" aria-hidden="true">{child.icon}</span> : null}
              <span className="ui-popover-label">{child.label}</span>
            </button>
          ))}
        </div>
      ) : null}
    </>,
    document.body,
  );
}
