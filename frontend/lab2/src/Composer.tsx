import {useEffect, useRef, useState, type FormEvent, type KeyboardEvent} from 'react';
import type {ComposerReference} from './api';
import {copy} from './copy';

interface Props {
  message: string;
  disabled: boolean;
  error: string;
  refs: ComposerReference[];
  options: ComposerReference[];
  onMessage: (value: string) => void;
  onReference: (value: ComposerReference) => void;
  onViewReference: (value: ComposerReference) => void;
  removeRef: (id: string) => void;
  send: (event: FormEvent) => void;
}

type Menu = {mode: 'mention'; start: number; end: number; query: string} | {mode: 'plus'};
function mentionAt(text: string, caret: number): Menu | null {
  const match = /(?:^|[\s，。；：！？（(])@([^@\n]*)$/u.exec(text.slice(0, caret));
  if (!match) return null;
  return {mode: 'mention', start: caret - match[1].length - 1, end: caret, query: match[1]};
}

export function Composer(props: Props) {
  const [menu, setMenu] = useState<Menu | null>(null);
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState(0);
  const form = useRef<HTMLFormElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const composing = useRef(false);
  const suppressed = useRef<number | null>(null);
  const query = (menu?.mode === 'mention' ? menu.query : search).trim().toLocaleLowerCase();
  const referenced = new Set(props.refs.map(item => item.id));
  const results = props.options.filter(item => !referenced.has(item.id) &&
    `${item.title} ${item.detail}`.toLocaleLowerCase().includes(query)).slice(0, 30);
  const active = Math.min(selected, Math.max(0, results.length - 1));

  useEffect(() => {
    if (menu?.mode === 'plus') searchInput.current?.focus();
  }, [menu?.mode]);

  useEffect(() => {
    if (menu) document.getElementById(`composer-option-${active}`)?.scrollIntoView({block: 'nearest'});
  }, [menu, active]);

  function track(text: string, caret: number) {
    if (composing.current) return;
    const next = mentionAt(text, caret);
    setMenu(next?.mode === 'mention' && next.start !== suppressed.current ? next : null);
    setSelected(0);
  }

  function close() {
    if (menu?.mode === 'mention') suppressed.current = menu.start;
    if (menu?.mode === 'plus') toggle.current?.focus();
    setMenu(null);
  }

  function choose(reference: ComposerReference) {
    props.onReference(reference);
    if (menu?.mode === 'mention') {
      const {start, end} = menu;
      const next = props.message.slice(0, start) + props.message.slice(end);
      props.onMessage(next);
      requestAnimationFrame(() => {
        textarea.current?.focus();
        textarea.current?.setSelectionRange(start, start);
      });
    } else textarea.current?.focus();
    setMenu(null);
  }

  function keyboard(event: KeyboardEvent<HTMLTextAreaElement | HTMLInputElement>) {
    if (composing.current || event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (menu && event.key === 'Escape') {
      event.preventDefault();
      close();
    } else if (menu && ['ArrowDown', 'ArrowUp'].includes(event.key) && results.length) {
      event.preventDefault();
      setSelected((active + (event.key === 'ArrowDown' ? 1 : -1) + results.length) % results.length);
    } else if (menu && event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      if (results[active]) choose(results[active]);
    } else if (event.currentTarget === textarea.current && event.key === 'Enter' && (!event.shiftKey || event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      if (!props.disabled && props.message.trim()) form.current?.requestSubmit();
    }
  }

  return <form ref={form} className="composer" onSubmit={props.send} onBlur={event => {
    if (event.relatedTarget instanceof Node && form.current?.contains(event.relatedTarget)) return;
    setMenu(null);
  }}>
    {props.refs.length > 0 && <div className="references" aria-label={copy.conversation.attached}>
      {props.refs.map(item => <span className="chip" key={item.id}>
        <button type="button" className="chip-title" title={item.detail} onClick={() => props.onViewReference(item)}>{item.title}</button>
        <button type="button" onClick={() => props.removeRef(item.id)} aria-label={`移除引用 ${item.title}`}>×</button>
      </span>)}
    </div>}
    <label className="sr-only" htmlFor="message">{copy.conversation.title}</label>
    <textarea ref={textarea} id="message" value={props.message} onChange={event => {
      suppressed.current = null;
      props.onMessage(event.target.value);
      track(event.target.value, event.target.selectionStart);
    }} onClick={event => track(event.currentTarget.value, event.currentTarget.selectionStart)}
      onKeyUp={event => {
        if (menu?.mode === 'mention' && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key))
          track(event.currentTarget.value, event.currentTarget.selectionStart);
      }}
      onKeyDown={keyboard} onCompositionStart={() => {composing.current = true;}}
      onCompositionEnd={event => {composing.current = false; track(event.currentTarget.value, event.currentTarget.selectionStart);}}
      aria-autocomplete="list" aria-controls={menu?.mode === 'mention' ? 'composer-options' : undefined}
      aria-activedescendant={menu?.mode === 'mention' && results.length ? `composer-option-${active}` : undefined}
      maxLength={8000} placeholder={copy.conversation.placeholder} />
    {menu && <div className="composer-picker surface" aria-label="添加引用">
      {menu.mode === 'plus' && <input ref={searchInput} type="search" aria-label="搜索可引用对象"
        placeholder="搜索资产、绘图或运行结果" value={search} onChange={event => {setSearch(event.target.value); setSelected(0);}}
        onKeyDown={keyboard} onCompositionStart={() => {composing.current = true;}} onCompositionEnd={() => {composing.current = false;}}
        aria-controls="composer-options" aria-activedescendant={results.length ? `composer-option-${active}` : undefined} />}
      <div className="reference-options" id="composer-options" role="listbox" aria-label="可引用对象">
        {results.map((item, index) => <button type="button" role="option" id={`composer-option-${index}`} key={item.id}
          aria-selected={active === index} onMouseDown={event => event.preventDefault()}
          onMouseEnter={() => setSelected(index)} onClick={() => choose(item)}>
          <strong>{item.title}</strong><small>{item.detail}</small>
        </button>)}
        {!results.length && <p className="small muted">没有匹配的对象。</p>}
      </div>
    </div>}
    <div className="actions composer-actions">
      <button ref={toggle} className="icon" type="button" aria-label="添加引用" aria-expanded={Boolean(menu)} onClick={() => {
        if (menu?.mode === 'plus') close();
        else {setSelected(0); setSearch(''); setMenu({mode: 'plus'});}
      }}>＋</button>
      <span className="small muted grow">
        Enter 发送 · Shift+Enter 换行
        {props.message.length >= 6000 && ` · ${props.message.length.toLocaleString()} / 8,000`}
      </span>
      <button className="primary" disabled={props.disabled || !props.message.trim()} type="submit">{copy.conversation.send} ↑</button>
    </div>
    {props.error && <p className="error small" role="alert">{props.error}</p>}
  </form>;
}
