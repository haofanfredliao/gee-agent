import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import type {StyleMode} from '../api';
import {RASTER_RAMP_OPTIONS, type RampOption} from './brandColors';

export interface ColorRampPopoverProps {
  value: StyleMode;
  availableModes: StyleMode[];
  reverse: boolean;
  onChange: (mode: StyleMode) => void;
  onToggleReverse: () => void;
  disabled?: boolean;
}

const VIEWPORT_MARGIN = 8;

function gradientOf(colors: string[], reverse: boolean): string {
  if (!colors.length) return 'repeating-linear-gradient(45deg, #e2e8f0 0 4px, #f8fafc 4px 8px)';
  const ordered = reverse ? [...colors].reverse() : colors;
  return `linear-gradient(90deg, ${ordered.join(', ')})`;
}

export function ColorRampPopover({
  value,
  availableModes,
  reverse,
  onChange,
  onToggleReverse,
  disabled = false,
}: ColorRampPopoverProps) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [coords, setCoords] = useState({top: -9999, left: -9999, placed: false});

  const allowed = RASTER_RAMP_OPTIONS.filter(opt => availableModes.includes(opt.mode));
  const brandRamps = allowed.filter(opt => opt.group === 'brand');
  const analysisRamps = allowed.filter(opt => opt.group === 'analysis');
  const current = allowed.find(opt => opt.mode === value) ?? allowed[0];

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
      const modalRect = trigger.closest('.ui-modal')?.getBoundingClientRect();
      let left = (modalRect ? modalRect.right : rect.right) + 10;
      if (left + pRect.width > vw - VIEWPORT_MARGIN) {
        left = Math.max(VIEWPORT_MARGIN, (modalRect ? modalRect.left : rect.left) - pRect.width - 10);
      }
      if (left + pRect.width > vw - VIEWPORT_MARGIN) {
        left = Math.max(VIEWPORT_MARGIN, vw - VIEWPORT_MARGIN - pRect.width);
      }
      let top = rect.top - 12;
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
  }, [open]);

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

  function renderOption(opt: RampOption) {
    const selected = opt.mode === value;
    return (
      <button
        key={opt.mode}
        type="button"
        role="option"
        aria-selected={selected}
        className={`ui-select-option ui-ramp-option ${selected ? 'is-selected' : ''}`}
        onClick={() => {onChange(opt.mode); setOpen(false);}}
      >
        <span className="ui-select-check" aria-hidden="true">{selected ? '✓' : ''}</span>
        <span className="ui-select-option-label">{opt.label}</span>
        <span className="ui-select-swatch" style={{background: gradientOf(opt.colors, reverse)}} aria-hidden="true" />
      </button>
    );
  }

  return (
    <div className="ui-ramp-row">
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        aria-label="选择色带方案"
        aria-expanded={open}
        className={`ui-select-trigger ${open ? 'is-open' : ''}`}
        onClick={() => !disabled && setOpen(v => !v)}
      >
        <span className="ui-select-value">
          {current && <span className="ui-select-swatch" style={{background: gradientOf(current.colors, reverse)}} aria-hidden="true" />}
          <span className="ui-select-text">{current?.label ?? '原始显示'}</span>
        </span>
        <svg className="ui-select-chevron" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
          <path d="M4.25 6.25 8 10l3.75-3.75" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>

      <button
        type="button"
        className={`ui-ramp-reverse-btn ${reverse ? 'is-active' : ''}`}
        disabled={disabled || value === 'original'}
        title="反转色带"
        aria-label="反转色带"
        aria-pressed={reverse}
        onClick={onToggleReverse}
      >
        ⇅
      </button>

      {open && createPortal(
        <div
          ref={panelRef}
          role="listbox"
          aria-label="色带方案"
          className={`ui-popover ui-ramp-popover ${coords.placed ? 'is-placed' : ''}`}
          style={{top: coords.top, left: coords.left, width: 224}}
        >
          {analysisRamps.length > 0 && (
            <div className="ui-popover-group">
              <div className="ui-ramp-group-title">常用分析色带</div>
              {analysisRamps.map(renderOption)}
            </div>
          )}
          {brandRamps.length > 0 && (
            <div className="ui-popover-group">
              <div className="ui-ramp-group-title">单色渐变</div>
              {brandRamps.map(renderOption)}
            </div>
          )}
        </div>,
        document.body,
      )}
    </div>
  );
}
