import {useEffect, useId, useRef, useState, type FormEvent, type ReactNode, type RefObject} from 'react';
import {api, ApiError} from './api';
import {AccessBrand} from './AccessBrand';
import {AccountMenu, AccountSettings} from './AccountMenu';
import {IconButton} from './Icon';
import {SignIn} from './SignIn';
import {copy} from './copy';

type Project = {id: string; project_id: string; display_name: string; can_compute: boolean; can_map: boolean};
type Session = {
  enabled: boolean;
  account: {name: string; email: string} | null;
  earth_connected?: boolean;
  discovery_connected?: boolean;
  active_workspace?: string | null;
  workspaces?: Project[];
};
type Candidate = {id: string; name: string};
type ProjectDiscovery = {projects: Candidate[]; next: string | null};
const AUTH = '/api/auth';
const start = (kind: 'connect' | 'earth' | 'projects', consent = false) =>
  `${AUTH}/google/start/${kind}${consent ? '?consent=true' : ''}`;
const message = (error: unknown) => error instanceof Error ? error.message : '请求未完成，请重试。';

export type WorkspaceIdentity = {
  id: string;
  project: string;
  reconnect: boolean;
  onAuthError: (error: ApiError) => void;
};

function AccessDialog({title, onClose, returnFocus, children}: {
  title: string; onClose: () => void; returnFocus: RefObject<HTMLButtonElement | null>; children: ReactNode;
}) {
  const titleId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    element.showModal();
    heading.current?.focus();
    return () => {
      element.close();
      returnFocus.current?.focus();
    };
  }, [returnFocus]);

  return <dialog ref={dialog} className="access-dialog" aria-labelledby={titleId} onCancel={event => {
    event.preventDefault();
    onClose();
  }}>
    <section className="access-card">
      <header className="access-top">
        <h2 id={titleId} ref={heading} tabIndex={-1}>{title}</h2>
        <IconButton name="close" label={copy.account.closeDialog} onClick={onClose} />
      </header>
      {children}
    </section>
  </dialog>;
}

function ProjectSelector({session, active, error, oauthResult, reconnect, discoverOnOpen, selecting, onSelect,
  discovered, onDiscover}: {
  session: Session; active: Project | null; error: string; oauthResult: string; reconnect: boolean;
  discoverOnOpen: boolean; selecting: string; discovered: ProjectDiscovery | null;
  onDiscover: (results: ProjectDiscovery | null) => void;
  onSelect: (id: string, name?: string, savedId?: string) => Promise<void>;
}) {
  const [id, setId] = useState('');
  const [discovering, setDiscovering] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const candidates = discovered?.projects ?? null;
  const next = discovered?.next ?? null;
  const [discovery, setDiscovery] = useState(oauthResult === 'projects_consent_required' ? 'reconnect' :
    session.discovery_connected ? 'connected' : 'connect');
  const discoveryRequest = useRef<AbortController | null>(null);
  const busy = Boolean(selecting);

  async function discover(page?: string, refresh = false) {
    if (discoveryRequest.current) return;
    const request = new AbortController();
    discoveryRequest.current = request;
    setDiscovering(true);
    setProblem('');
    try {
      const params = new URLSearchParams(page ? {page} : refresh ? {refresh: 'true'} : {});
      const response = await api<ProjectDiscovery>(`${AUTH}/projects/discover?${params}`, undefined, request.signal);
      if (request.signal.aborted) return;
      onDiscover({projects: page ? [...(candidates ?? []), ...response.projects] : response.projects,
        next: response.next ?? null});
    } catch (e) {
      if (request.signal.aborted) return;
      if (e instanceof ApiError && e.status === 401) {setDiscovery('reconnect'); onDiscover(null);}
      setProblem(message(e));
    } finally {
      if (discoveryRequest.current === request) {
        discoveryRequest.current = null;
        setDiscovering(false);
      }
    }
  }

  useEffect(() => {
    if (discoverOnOpen && session.discovery_connected) void discover();
    return () => {
      discoveryRequest.current?.abort();
      discoveryRequest.current = null;
    };
  }, []);

  function select(projectId: string, name?: string, savedId?: string) {
    setProblem(null);
    void onSelect(projectId, name, savedId);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const value = id.trim();
    if (!/^[a-z][a-z0-9-]{4,28}[a-z0-9]$/.test(value)) {
      setProblem('请输入 Google Cloud Project ID，例如 my-earth-project。');
      return;
    }
    select(value);
  }

  const extra = candidates?.filter(project => !session.workspaces?.some(saved => saved.project_id === project.id));
  const displayedProblem = problem ?? error;
  return <>
    {!active && !session.workspaces?.length && session.earth_connected && candidates === null && <p>{copy.account.projectRequired}</p>}
    {displayedProblem && <p className="error" role="alert">{displayedProblem}</p>}
    {!session.earth_connected && <>
      <p>{copy.account.permissions}</p>
      <a className="button primary access-authorize"
        href={start('earth', reconnect || oauthResult === 'earth_consent_required')}>
        <AccessBrand name="earth" />{copy.account.authorizeEarth}
      </a>
    </>}
    {Boolean(session.workspaces?.length) && <div className="access-list">
      {session.workspaces?.map(project => <button key={project.id} disabled={busy || !session.earth_connected}
        aria-current={project.id === active?.id ? 'true' : undefined}
        onClick={() => select(project.project_id, project.display_name, project.id)}>
        <span><strong>{project.display_name}</strong>{project.display_name !== project.project_id && <small>{project.project_id}</small>}</span>
        <small>{selecting === project.project_id ? '验证中…' : project.can_map ? '可计算、可上图' : '可计算，缺少上图权限'}</small>
      </button>)}
    </div>}
    {session.earth_connected && <div className="access-discover">
      {discovery === 'connected' ?
        <button disabled={busy || discovering} aria-busy={discovering} onClick={() => void discover(undefined, Boolean(discovered))}>
          {discovering ? '查找中…' : discovered ? '刷新项目列表' : '查找我的项目'}</button> :
        <a className="button" href={start('projects', discovery === 'reconnect')}>授权查找我的项目</a>}
      {extra && (extra.length || next ? <div className="access-list" aria-label="发现的云项目">
        {extra.map(project => <button key={project.id} disabled={busy}
          onClick={() => select(project.id, project.name)}>
          <span><strong>{project.name}</strong><small>{project.id}</small></span>
          <small>{selecting === project.id ? '验证中…' : '待验证'}</small>
        </button>)}
        {next && <button disabled={busy || discovering} onClick={() => void discover(next)}>加载更多</button>}
      </div> : <p role="status">{copy.account.noProjects}</p>)}
    </div>}
    {session.earth_connected && <form className="access-input" onSubmit={submit}>
      <label htmlFor="access-project-id">Project ID</label>
      <div><input id="access-project-id" value={id} autoComplete="off" spellCheck={false}
        onChange={event => setId(event.target.value)} placeholder="粘贴 Project ID" />
        <button className="primary" disabled={busy || !id.trim()}>{selecting && selecting === id.trim() ? '验证中…' : '连接项目'}</button></div>
    </form>}
    <div className="access-footer">
      <a href="https://code.earthengine.google.com/register" target="_blank" rel="noreferrer">注册 Earth Engine 项目</a>
    </div>
  </>;
}

const notices: Record<string, string> = {
  cancelled: 'Google 授权已取消，可以重试。',
  wrong_account: '请选择与当前工作台登录相同的 Google 账号。',
  failed: 'Google 授权未能完成，请重试。',
  invalid: '这次授权链接已过期，请重试。',
  earth_scope_missing: '已登录 Google。连接项目需要授予 Earth Engine 只读权限。',
  earth_consent_required: '已登录 Google。请再确认一次 Earth Engine 权限，让工作台可以持续连接。',
  projects_scope_missing: '查找项目需要授权读取云项目列表。你也可以粘贴 Project ID。',
  projects_consent_required: '请再确认一次查找项目的权限。你也可以粘贴 Project ID。',
};

export function Access({renderWorkspace}: {renderWorkspace: (identity?: WorkspaceIdentity, accountMenu?: ReactNode) => ReactNode}) {
  const [session, setSession] = useState<Session | null>(null);
  const [active, setActive] = useState<Project | null>(null);
  const [panel, setPanel] = useState<'account' | 'projects' | 'discover' | null>(null);
  const [selecting, setSelecting] = useState('');
  const [issue, setIssue] = useState('');
  const [reconnect, setReconnect] = useState(false);
  const [retry, setRetry] = useState(0);
  const [discovered, setDiscovered] = useState<ProjectDiscovery | null>(null);
  const [signingOut, setSigningOut] = useState<{error: string} | null>(null);
  const avatar = useRef<HTMLButtonElement>(null);
  const restoration = useRef<AbortController | null>(null);
  const selection = useRef<AbortController | null>(null);
  const logoutInFlight = useRef(false);
  const [callback] = useState(() => new URLSearchParams(location.search).get('auth') ?? '');

  useEffect(() => {
    const controller = new AbortController();
    restoration.current = controller;
    if (callback) history.replaceState(null, '', location.pathname);
    async function restore() {
      try {
        const info = await api<Session>(`${AUTH}/session`, undefined, controller.signal);
        if (controller.signal.aborted) return;
        const previous = info.workspaces?.find(project => project.id === info.active_workspace) ?? null;
        setActive(previous);
        if (info.account && callback === 'discover') setPanel('discover');
        else if (info.account && previous && notices[callback]) setPanel('projects');
        setIssue(notices[callback] ?? '');
        setReconnect(Boolean(previous && !info.earth_connected));
        setSession(info);
      } catch (e) {if (!controller.signal.aborted) setIssue(message(e));}
    }
    void restore();
    return () => controller.abort();
  }, [callback, retry]);

  async function select(projectId: string, name?: string, savedId?: string) {
    if (selection.current || logoutInFlight.current) return;
    restoration.current?.abort();
    const controller = new AbortController();
    selection.current = controller;
    setSelecting(projectId);
    setIssue('');
    try {
      const selected = savedId
        ? await api<Project>(`${AUTH}/projects/activate`, {workspace_id: savedId}, controller.signal)
        : await api<Project>(`${AUTH}/projects/select`, {project_id: projectId, display_name: name}, controller.signal);
      if (controller.signal.aborted) return;
      setSession(current => current ? {...current, active_workspace: selected.id, earth_connected: true,
        workspaces: [...(current.workspaces ?? []).filter(project => project.id !== selected.id), selected]} : current);
      setActive(selected);
      setReconnect(false);
      setPanel(null);
    } catch (e) {
      if (controller.signal.aborted) return;
      if (e instanceof ApiError && e.status === 401) {
        setReconnect(true);
        setSession(current => current ? {...current, earth_connected: false} : current);
      }
      setIssue(message(e));
    } finally {
      if (selection.current === controller) {selection.current = null; setSelecting('');}
    }
  }

  async function logout() {
    if (logoutInFlight.current) return;
    logoutInFlight.current = true;
    setSigningOut({error: ''});
    restoration.current?.abort();
    selection.current?.abort();
    selection.current = null;
    setSelecting('');
    setPanel(null);
    setDiscovered(null);
    try {
      await api(`${AUTH}/logout`, {}, AbortSignal.timeout(8000));
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 401)) {
        setSigningOut({error: '暂未确认退出，请重试。'});
        return;
      }
    } finally {logoutInFlight.current = false;}
    setSession({enabled: true, account: null});
    setActive(null);
    setIssue('');
    setSigningOut(null);
  }

  if (signingOut) return <main className="access-page"><section className="access-card">
    {signingOut.error ? <><p role="alert" className="error">{signingOut.error}</p>
      <button onClick={() => void logout()}>重试退出</button></> : <p role="status">正在退出…</p>}
  </section></main>;
  if (!session) return <main className="access-page"><section className="access-card">
    {issue ? <><p className="error" role="alert">{issue}</p><button onClick={() => setRetry(value => value + 1)}>重试</button></>
      : <p role="status">{copy.openingWorkspace}</p>}
  </section></main>;
  if (!session.enabled) return renderWorkspace();
  if (!session.account) return <SignIn href={start('connect')} issue={issue} />;

  const projectPicker = <ProjectSelector session={session} active={active} error={issue}
    oauthResult={callback} reconnect={reconnect} discoverOnOpen={panel === 'discover' ||
      (!active && !discovered && session.earth_connected === true)} selecting={selecting}
    onSelect={select} discovered={discovered} onDiscover={setDiscovered} />;
  const accountMenu = <AccountMenu account={session.account} trigger={avatar} openSettings={() => setPanel('account')}
    manageProjects={active ? () => setPanel('projects') : undefined} logout={logout} />;
  const accountDialog = panel === 'account' && <AccessDialog title={copy.account.settings}
    onClose={() => setPanel(null)} returnFocus={avatar}>
    <AccountSettings account={session.account} earthConnected={Boolean(session.earth_connected)}
      reconnectHref={start('earth', reconnect || callback === 'earth_consent_required')} />
  </AccessDialog>;
  if (!active) return <>
    <main className="access-page"><div className="access-account">{accountMenu}</div>
      <section className="access-card" aria-labelledby="access-project-title">
        <h1 id="access-project-title">{copy.account.connectProject}</h1>
        {projectPicker}
      </section>
    </main>
    {accountDialog}
  </>;
  return <>
    {renderWorkspace({id: active.id, project: active.project_id, reconnect, onAuthError: error => {
        if (error.code === 'login_required') {
          setDiscovered(null);
          setSession({enabled: true, account: null});
          setActive(null);
          setIssue('登录已过期，请重新登录。');
          setPanel(null);
        } else if (error.code === 'gee_reconnect' || error.code === 'gee_auth_required') {
          setReconnect(true);
          setSession(current => current ? {...current, earth_connected: false} : current);
        }
      }}, accountMenu)}
    {accountDialog}
    {(panel === 'projects' || panel === 'discover') && <AccessDialog title={copy.account.projects}
      onClose={() => setPanel(null)} returnFocus={avatar}>{projectPicker}</AccessDialog>}
  </>;
}
