import {useEffect, useId, useLayoutEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';

export interface CustomSelectOption<T extends string = string> {
  value: T;
  label: string;
  disabled?: boolean;
  /** Optional colors rendered as a 48x10px mini gradient bar on the right. */
  swatchColors?: string[];
  /** Optional explicit CSS background (e.g. `linear-gradient(...)`) for the mini swatch bar. */
  swatchGradient?: string;
}

export interface CustomSelectProps<T extends string = string> {
  value: T;
  options: CustomSelectOption<T>[];
  onChange: (value: T) => void;
  ariaLabel?: string;
  placeholder?: string;
  disabled?: boolean;
  className?: string;
  compact?: boolean;
}

const VIEWPORT_MARGIN = 8;
const ANCHOR_GAP = 6;

function gradientFor(option: CustomSelectOption): string | undefined {
  if (option.swatchGradient) return option.swatchGradient;
  if (option.swatchColors?.length) {
    if (option.swatchColors.length === 1) return option.swatchColors[0];
    return `linear-gradient(90deg, ${option.swatchColors.join(', ')})`;
  }
  return undefined;
}

export function CustomSelect<T extends string = string>({
  value,
  options,
  onChange,
  ariaLabel,
  placeholder = '请选择',
  disabled = false,
  className = '',
  compact = false,
}: CustomSelectProps<T>) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const listboxId = useId();
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const [coords, setCoords] = useState<{top: number; left: number; width: number; placed: boolean; originY: 'top' | 'bottom'}>({
    top: -9999,
    left: -9999,
    width: 180,
    placed: false,
    originY: 'top',
  });

  const selected = options.find(opt => opt.value === value);
  const selectedSwatch = selected ? gradientFor(selected) : undefined;

  useLayoutEffect(() => {
    if (!open) {
      setCoords(prev => (prev.placed ? {...prev, placed: false} : prev));
      return;
    }

    const computePosition = () => {
      const trigger = triggerRef.current;
      const list = listRef.current;
      if (!trigger || !list) return;
      const rect = trigger.getBoundingClientRect();
      const listRect = list.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const width = Math.max(rect.width, 168);

      let left = rect.left;
      if (left + width > vw - VIEWPORT_MARGIN) {
        left = Math.max(VIEWPORT_MARGIN, vw - VIEWPORT_MARGIN - width);
      }

      const spaceBelow = vh - rect.bottom - ANCHOR_GAP - VIEWPORT_MARGIN;
      const spaceAbove = rect.top - ANCHOR_GAP - VIEWPORT_MARGIN;
      let top = rect.bottom + ANCHOR_GAP;
      let originY: 'top' | 'bottom' = 'top';
      if (listRect.height > spaceBelow && spaceAbove > spaceBelow) {
        top = Math.max(VIEWPORT_MARGIN, rect.top - ANCHOR_GAP - listRect.height);
        originY = 'bottom';
      } else {
        top = Math.min(rect.bottom + ANCHOR_GAP, Math.max(VIEWPORT_MARGIN, vh - VIEWPORT_MARGIN - listRect.height));
      }

      setCoords({top, left: Math.max(VIEWPORT_MARGIN, left), width, placed: true, originY});
    };

    const currentIdx = options.findIndex(opt => opt.value === value && !opt.disabled);
    setActiveIndex(currentIdx >= 0 ? currentIdx : options.findIndex(opt => !opt.disabled));
    computePosition();
    window.addEventListener('resize', computePosition);
    window.addEventListener('scroll', computePosition, true);
    return () => {
      window.removeEventListener('resize', computePosition);
      window.removeEventListener('scroll', computePosition, true);
    };
  }, [open, options.length, value]);

  useEffect(() => {
    if (!open) return;

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (triggerRef.current?.contains(target) || listRef.current?.contains(target)) return;
      setOpen(false);
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      const enabledIndices = options.map((opt, idx) => (opt.disabled ? -1 : idx)).filter(idx => idx >= 0);
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      } else if (event.key === 'ArrowDown' && enabledIndices.length) {
        event.preventDefault();
        setActiveIndex(prev => {
          const pos = enabledIndices.indexOf(prev);
          return enabledIndices[(pos + 1) % enabledIndices.length];
        });
      } else if (event.key === 'ArrowUp' && enabledIndices.length) {
        event.preventDefault();
        setActiveIndex(prev => {
          const pos = enabledIndices.indexOf(prev);
          return enabledIndices[pos <= 0 ? enabledIndices.length - 1 : pos - 1];
        });
      } else if ((event.key === 'Enter' || event.key === ' ') && activeIndex >= 0) {
        const chosen = options[activeIndex];
        if (chosen && !chosen.disabled) {
          event.preventDefault();
          onChange(chosen.value);
          setOpen(false);
          triggerRef.current?.focus();
        }
      }
    };

    document.addEventListener('pointerdown', handlePointerDown, true);
    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown, true);
      document.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [open, options, activeIndex, onChange]);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        role="combobox"
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listboxId : undefined}
        disabled={disabled}
        className={`ui-select-trigger ${compact ? 'is-compact' : ''} ${open ? 'is-open' : ''} ${className}`.trim()}
        onClick={() => {
          if (!disabled) setOpen(prev => !prev);
        }}
      >
        <span className="ui-select-value">
          <span className="ui-select-text">{selected ? selected.label : placeholder}</span>
          {selectedSwatch ? <span className="ui-select-swatch" style={{background: selectedSwatch}} aria-hidden="true" /> : null}
        </span>
        <svg className="ui-select-chevron" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
          <path d="M4.25 6.25 8 10l3.75-3.75" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
      {open && createPortal(
        <div
          ref={listRef}
          id={listboxId}
          role="listbox"
          aria-label={ariaLabel}
          className={`ui-popover ui-select-list ${coords.placed ? 'is-placed' : ''} ${coords.originY === 'bottom' ? 'origin-bottom' : 'origin-top'}`.trim()}
          style={{
            top: coords.top,
            left: coords.left,
            minWidth: coords.width,
            maxWidth: Math.max(coords.width, 280),
          }}
        >
          {options.map((option, idx) => {
            const isSelected = option.value === value;
            const isActive = idx === activeIndex;
            const swatch = gradientFor(option);
            return (
              <button
                key={option.value}
                type="button"
                role="option"
                aria-selected={isSelected}
                disabled={option.disabled}
                className={`ui-select-option ${isSelected ? 'is-selected' : ''} ${isActive ? 'is-active' : ''}`.trim()}
                onMouseEnter={() => {
                  if (!option.disabled) setActiveIndex(idx);
                }}
                onClick={() => {
                  if (option.disabled) return;
                  onChange(option.value);
                  setOpen(false);
                  triggerRef.current?.focus();
                }}
              >
                <span className="ui-select-check" aria-hidden="true">{isSelected ? '✓' : ''}</span>
                <span className="ui-select-option-label">{option.label}</span>
                {swatch ? <span className="ui-select-swatch" style={{background: swatch}} aria-hidden="true" /> : null}
              </button>
            );
          })}
        </div>,
        document.body,
      )}
    </>
  );
}
