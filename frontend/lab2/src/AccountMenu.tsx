import {useEffect, useId, useRef, useState, type RefObject} from 'react';
import {Icon} from './Icon';
import {copy} from './copy';

type Account = {name: string; email: string};

function accountName(account: Account) {
  return account.name.trim() || account.email.split('@')[0] || 'Google 账号';
}

export function AccountMenu({account, trigger, openSettings, manageProjects, logout}: {
  account: Account;
  trigger: RefObject<HTMLButtonElement | null>;
  openSettings: () => void;
  manageProjects?: () => void;
  logout: () => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const [error, setError] = useState('');
  const menu = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const name = accountName(account);
  const initials = name.split(/\s+/).slice(0, 2).map(word => Array.from(word)[0]).join('').toUpperCase();

  useEffect(() => {
    if (!open) return;
    function outside(event: PointerEvent) {
      if (event.target instanceof Node && !menu.current?.contains(event.target)) setOpen(false);
    }
    function escape(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        setOpen(false);
        trigger.current?.focus();
      }
    }
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [open, trigger]);

  function openDialog(action: () => void) {
    setOpen(false);
    trigger.current?.focus();
    action();
  }

  async function signOut() {
    setError('');
    setSigningOut(true);
    try {await logout();}
    catch (e) {setError(e instanceof Error ? e.message : '退出登录未完成，请重试。');}
    finally {setSigningOut(false);}
  }

  return <div className="account-control" ref={menu}
    onBlur={event => {if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);}}>
    <button type="button" className="account-avatar" ref={trigger} title="账号菜单" aria-label="账号菜单"
      aria-expanded={open} aria-controls={open ? menuId : undefined} onClick={() => setOpen(value => !value)}>
      <span aria-hidden="true">{initials}</span>
    </button>
    {open && <div className="account-dropdown surface" id={menuId} aria-label="账号操作">
      <div className="account-summary"><strong>{name}</strong><small>{account.email}</small></div>
      <button type="button" aria-haspopup="dialog" onClick={() => openDialog(openSettings)}>
        <Icon name="account" /> {copy.account.settings}
      </button>
      {manageProjects && <button type="button" aria-haspopup="dialog" onClick={() => openDialog(manageProjects)}>
        <Icon name="layers" /> {copy.account.projects}
      </button>}
      <button type="button" disabled={signingOut} onClick={() => void signOut()}>
        <Icon name="logout" /> {signingOut ? '正在退出…' : '退出登录'}
      </button>
      {error && <p className="error" role="alert">{error}</p>}
    </div>}
  </div>;
}

export function AccountSettings({account, earthConnected, reconnectHref}: {
  account: Account; earthConnected: boolean; reconnectHref: string;
}) {
  return <dl className="account-settings">
    <div><dt>Google 账号</dt><dd><strong>{accountName(account)}</strong>{account.email && <small>{account.email}</small>}</dd></div>
    <div><dt>Earth Engine</dt><dd>{earthConnected ? <span className="connection-status">
      <i className="connection-dot" aria-hidden="true" />已连接 · 只读权限</span> :
      <a href={reconnectHref}>连接 Earth Engine</a>}</dd></div>
  </dl>;
}
