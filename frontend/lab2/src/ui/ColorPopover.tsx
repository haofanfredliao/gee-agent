import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {NADIR_BRAND_MATRIX} from './brandColors';

export interface ColorPopoverProps {
  value: string;
  onChange: (hex: string) => void;
  /** Optional "no fill" support (shows diagonal slash button & invokes `onClear`). */
  allowNone?: boolean;
  isNone?: boolean;
  onSelectNone?: () => void;
  ariaLabel?: string;
  disabled?: boolean;
  /** Compact swatch-only trigger (used in unique-values class list). */
  swatchOnly?: boolean;
}

const VIEWPORT_MARGIN = 8;

function normalizeHex(raw: string): string | null {
  const s = raw.trim().replace(/^#/, '');
  if (/^[0-9a-fA-F]{6}$/.test(s)) return `#${s.toUpperCase()}`;
  if (/^[0-9a-fA-F]{3}$/.test(s)) {
    return `#${s[0]}${s[0]}${s[1]}${s[1]}${s[2]}${s[2]}`.toUpperCase();
  }
  return null;
}

export function ColorPopover({
  value,
  onChange,
  allowNone = false,
  isNone = false,
  onSelectNone,
  ariaLabel = '选择颜色',
  disabled = false,
  swatchOnly = false,
}: ColorPopoverProps) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [customHex, setCustomHex] = useState(value.toUpperCase());
  const [showCustomInput, setShowCustomInput] = useState(false);
  const [coords, setCoords] = useState({top: -9999, left: -9999, placed: false});

  useEffect(() => {
    setCustomHex(value.toUpperCase());
  }, [value]);

  useLayoutEffect(() => {
    if (!open) {
      setCoords(prev => (prev.placed ? {...prev, placed: false} : prev));
      return;
    }
    const compute = () => {
      const trigger = triggerRef.current;
      const panel = panelRef.current;
      if (!trigger || !panel) return;
      const rect = trigger.getBoundingClientRect();
      const pRect = panel.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;

      // Prefer opening to the right of the modal/trigger; flip left if clipped
      const modalRect = trigger.closest('.ui-modal')?.getBoundingClientRect();
      let left = (modalRect ? modalRect.right : rect.right) + 10;
      if (left + pRect.width > vw - VIEWPORT_MARGIN) {
        left = Math.max(VIEWPORT_MARGIN, (modalRect ? modalRect.left : rect.left) - pRect.width - 10);
      }
      if (left + pRect.width > vw - VIEWPORT_MARGIN) {
        left = Math.max(VIEWPORT_MARGIN, vw - VIEWPORT_MARGIN - pRect.width);
      }
      let top = rect.top - 16;
      if (top + pRect.height > vh - VIEWPORT_MARGIN) {
        top = Math.max(VIEWPORT_MARGIN, vh - VIEWPORT_MARGIN - pRect.height);
      }
      setCoords({top: Math.max(VIEWPORT_MARGIN, top), left, placed: true});
    };
    compute();
    window.addEventListener('resize', compute);
    window.addEventListener('scroll', compute, true);
    return () => {
      window.removeEventListener('resize', compute);
      window.removeEventListener('scroll', compute, true);
    };
  }, [open, showCustomInput]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (panelRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown, true);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown, true);
    };
  }, [open]);

  function pick(hex: string) {
    onChange(hex);
    setOpen(false);
  }

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        aria-label={ariaLabel}
        aria-expanded={open}
        className={swatchOnly ? 'ui-color-swatch-trigger' : 'ui-color-trigger'}
        onClick={() => !disabled && setOpen(v => !v)}
      >
        <span
          className={`ui-color-chip ${isNone ? 'is-none' : ''}`}
          style={isNone ? undefined : {background: value}}
          aria-hidden="true"
        />
        {!swatchOnly && (
          <>
            <span className="ui-color-hex">{isNone ? '无填充' : value.toUpperCase()}</span>
            <svg className="ui-color-caret" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
              <path d="M4.25 6.25 8 10l3.75-3.75" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </>
        )}
      </button>

      {open && createPortal(
        <div
          ref={panelRef}
          role="dialog"
          aria-label={ariaLabel}
          className={`ui-popover ui-color-popover ${coords.placed ? 'is-placed' : ''}`}
          style={{top: coords.top, left: coords.left, width: 230}}
        >
          <div className="ui-color-matrix">
            {NADIR_BRAND_MATRIX.map(row => (
              <div className="ui-color-row" key={row.id} title={row.label}>
                {row.shades.map(hex => {
                  const selected = !isNone && value.toUpperCase() === hex.toUpperCase();
                  return (
                    <button
                      key={hex}
                      type="button"
                      className={`ui-color-cell ${selected ? 'is-selected' : ''}`}
                      style={{background: hex}}
                      title={`${row.label} ${hex}`}
                      aria-label={`${row.label} ${hex}`}
                      onClick={() => pick(hex)}
                    />
                  );
                })}
              </div>
            ))}
          </div>

          <div className="ui-color-tools">
            <button
              type="button"
              className={`ui-color-cell ${!isNone && value.toUpperCase() === '#FFFFFF' ? 'is-selected' : ''}`}
              style={{background: '#FFFFFF'}}
              title="纯白 #FFFFFF"
              aria-label="纯白 #FFFFFF"
              onClick={() => pick('#FFFFFF')}
            />
            <button
              type="button"
              className={`ui-color-cell ${!isNone && value.toUpperCase() === '#E64848' ? 'is-selected' : ''}`}
              style={{background: '#E64848'}}
              title="警示红 #E64848"
              aria-label="警示红 #E64848"
              onClick={() => pick('#E64848')}
            />
            {allowNone && onSelectNone && (
              <button
                type="button"
                className={`ui-color-cell is-none ${isNone ? 'is-selected' : ''}`}
                title="无填充"
                aria-label="无填充"
                onClick={() => {onSelectNone(); setOpen(false);}}
              />
            )}
            <button
              type="button"
              className={`ui-color-custom-toggle ${showCustomInput ? 'is-open' : ''}`}
              title="自定义 Hex 颜色"
              aria-label="自定义 Hex 颜色"
              onClick={() => setShowCustomInput(v => !v)}
            >
              ＋
            </button>
          </div>

          {showCustomInput && (
            <form
              className="ui-color-hex-form"
              onSubmit={e => {
                e.preventDefault();
                const valid = normalizeHex(customHex);
                if (valid) pick(valid);
              }}
            >
              <input
                type="text"
                value={customHex}
                maxLength={7}
                aria-label="自定义 Hex 色值"
                placeholder="#6AD4F5"
                onChange={e => setCustomHex(e.target.value)}
              />
              <button type="submit" disabled={!normalizeHex(customHex)}>确定</button>
            </form>
          )}
        </div>,
        document.body,
      )}
    </>
  );
}
