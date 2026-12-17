import {useRef} from 'react';

export function PanelResize({side, onWidth, onFinish}: {
  side: 'left' | 'right'; onWidth: (width: number) => void; onFinish: () => void;
}) {
  const start = useRef<{x: number; width: number} | null>(null);
  const direction = side === 'left' ? 1 : -1;
  const label = side === 'left' ? '调整资产面板宽度' : '调整对话面板宽度';
  const width = (value: number) => Math.round(Math.max(side === 'left' ? 225 : 265,
    Math.min(value, window.innerWidth * (side === 'left' ? .39 : .43))));
  return <button type="button" className={`panel-resize panel-resize-${side}`} aria-label={label} title={label}
    onPointerDown={event => {
      if (event.button !== 0) return;
      event.currentTarget.setPointerCapture(event.pointerId);
      start.current = {x: event.clientX, width: event.currentTarget.parentElement!.getBoundingClientRect().width};
    }} onPointerMove={event => {
      if (start.current) onWidth(width(start.current.width + direction * (event.clientX - start.current.x)));
    }} onLostPointerCapture={() => {if (start.current) {start.current = null; onFinish();}}}
    onKeyDown={event => {
      const delta = event.key === 'ArrowLeft' ? -16 : event.key === 'ArrowRight' ? 16 : 0;
      if (!delta) return;
      event.preventDefault();
      onWidth(width(event.currentTarget.parentElement!.getBoundingClientRect().width + direction * delta));
      onFinish();
    }} />;
}
