import {useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties} from 'react';
import {AccessBrand} from './AccessBrand';
import {loginThemes} from './loginImagery';
import {SignInPetal} from './SignInPetal';
import {copy} from './copy';
import {compactPetal, cubicPath, openSector, petalFold, petalHitPath, PETAL_MOTION_MS, SECTOR_ANGLE,
  type StageGeometry} from './signInGeometry';
import './sign-in.css';

const HOVER_SETTLE_MS = 60;
const EXIT_LAYER_MS = PETAL_MOTION_MS + 50;
const reducedMotion = '(prefers-reduced-motion: reduce)';
const hoverAvailable = '(any-hover: hover)';

export function SignIn({href, issue}: {href: string; issue: string}) {
  const id = useId();
  const page = useRef<HTMLElement>(null);
  const logo = useRef<SVGSVGElement>(null);
  const hoverTimer = useRef<number>(undefined);
  const exitTimers = useRef(new Map<number, number>());
  const activePetal = useRef<number | null>(null);
  const pointerKind = useRef('');
  const pinned = useRef(false);
  const [geometry, setGeometry] = useState<StageGeometry | null>(null);
  const [selection, setSelection] = useState<{active: number | null; exits: number[]}>({active: null, exits: []});
  const [still, setStill] = useState(() => window.matchMedia(reducedMotion).matches);
  const selected = selection.active;
  const sectors = geometry && loginThemes.map((_, index) => openSector(geometry, index));
  const activeSector = selected === null ? null : sectors?.[selected] ?? null;
  const folds = loginThemes.map((_, index) => petalFold(index, selected, activeSector));
  const clearanceId = `${id}-foreground`;

  useLayoutEffect(() => {
    const scene = page.current;
    const mark = logo.current;
    if (!scene || !mark) return;
    const measure = () => {
      const outer = scene.getBoundingClientRect();
      const inner = mark.getBoundingClientRect();
      const x = inner.left + inner.width / 2 - outer.left;
      const y = inner.top + inner.height / 2 - outer.top;
      const radius = Math.ceil(Math.hypot(Math.max(x, outer.width - x), Math.max(y, outer.height - y))) + 12;
      scene.style.setProperty('--logo-x', `${x}px`);
      scene.style.setProperty('--logo-y', `${y}px`);
      setGeometry({width: outer.width, height: outer.height, x, y, scale: inner.width / 204, radius});
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(scene);
    observer.observe(mark);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const preference = window.matchMedia(reducedMotion);
    const timers = exitTimers.current;
    function update(event: MediaQueryListEvent) {setStill(event.matches);}
    preference.addEventListener('change', update);
    return () => {
      preference.removeEventListener('change', update);
      window.clearTimeout(hoverTimer.current);
      timers.forEach(timer => window.clearTimeout(timer));
    };
  }, []);

  function select(index: number | null) {
    const previous = activePetal.current;
    if (previous === index) return;
    activePetal.current = index;
    const timers = exitTimers.current;
    if (index !== null) {
      window.clearTimeout(timers.get(index));
      timers.delete(index);
    }
    if (previous !== null && !still) {
      timers.set(previous, window.setTimeout(() => {
        timers.delete(previous);
        setSelection(current => ({...current, exits: current.exits.filter(petal => petal !== previous)}));
      }, EXIT_LAYER_MS));
    }
    setSelection({active: index, exits: still ? [] : [...timers.keys()]});
  }

  function hover(index: number | null) {
    window.clearTimeout(hoverTimer.current);
    if (index === null && pinned.current) return;
    pinned.current = false;
    hoverTimer.current = window.setTimeout(() => select(index), HOVER_SETTLE_MS);
  }

  function close() {
    window.clearTimeout(hoverTimer.current);
    pinned.current = false;
    select(null);
  }

  function toggle(index: number) {
    window.clearTimeout(hoverTimer.current);
    if (selected === index) {
      close();
      return;
    }
    pinned.current = true;
    select(index);
  }

  return <main className="sign-in" ref={page} onKeyDown={event => {if (event.key === 'Escape') close();}}
    onPointerDown={event => {
      if (event.pointerType === 'touch' && event.target instanceof Node && !logo.current?.contains(event.target)) close();
    }}>
    <div className="sign-in-stage" aria-hidden="true">
      {geometry && <svg className="sign-in-motion-defs" viewBox={`0 0 ${geometry.width} ${geometry.height}`}>
        <defs>
          {loginThemes.map((theme, index) => <path key={theme.name} id={`${id}-compact-${index}`}
            className="sign-in-shape" d={cubicPath(compactPetal(geometry, index * SECTOR_ANGLE))}
            style={{'--petal-fold': folds[index]} as CSSProperties} />)}
          <mask id={clearanceId} maskUnits="userSpaceOnUse" x={0} y={0} width={geometry.width} height={geometry.height}>
            <rect width={geometry.width} height={geometry.height} fill="white"/>
            {loginThemes.map((theme, index) => index !== selected && <use key={theme.name}
              href={`#${id}-compact-${index}`} fill="black" stroke="black" strokeWidth="2"/>)}
          </mask>
        </defs>
      </svg>}
      {geometry && sectors && loginThemes.map((theme, index) => {
        const first = selected === null ? 0 : (selected + 1) % loginThemes.length;
        const layer = (index - first + loginThemes.length) % loginThemes.length;
        return <SignInPetal key={theme.name} theme={theme} index={index} geometry={geometry} still={still} sector={sectors[index]}
          isOpen={selected === index} underlay={selected === index || selection.exits.includes(index)}
          fold={folds[index]} foregroundMask={`url(#${clearanceId})`}
          stack={loginThemes.length - layer} weave={index === 0 && selected === null && !selection.exits.length} />;
      })}
    </div>
    <section className="sign-in-card" aria-labelledby={`${id}-title`}>
      <h1 id={`${id}-title`}>{copy.productName}</h1>
      <p>{copy.signIn.description}</p>
      {issue && <p className="error" role="alert">{issue}</p>}
      <a className="sign-in-action" href={href}>
        <AccessBrand name="google" />{copy.signIn.connect}
      </a>
    </section>
    <div className="sign-in-mark">
      <svg ref={logo} viewBox="-102 -102 204 204" role="group" aria-label="探索地球影像" onPointerLeave={() => hover(null)}>
        {loginThemes.map((theme, index) => <g key={theme.name} transform={`rotate(${index * SECTOR_ANGLE})`}>
          <path className="sign-in-petal" d={petalHitPath} fill="transparent"
            style={{'--touch-fold': folds[index]} as CSSProperties}
            role="button" tabIndex={0} aria-label={`查看${theme.name}影像`} aria-pressed={selected === index}
            onPointerEnter={event => {
              if (event.pointerType !== 'touch' && !event.buttons && window.matchMedia(hoverAvailable).matches) hover(index);
            }}
            onPointerLeave={event => {if (event.pointerType !== 'touch') hover(null);}}
            onPointerDown={event => {
              pointerKind.current = event.pointerType;
              event.currentTarget.setAttribute('data-pointer-focus', '');
            }}
            onClick={event => {
              if (!event.detail || pointerKind.current !== 'mouse' || !window.matchMedia(hoverAvailable).matches) toggle(index);
            }}
            onBlur={event => event.currentTarget.removeAttribute('data-pointer-focus')}
            onKeyDown={event => {
              event.currentTarget.removeAttribute('data-pointer-focus');
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                if (!event.repeat) toggle(index);
              }
            }} />
        </g>)}
      </svg>
    </div>
    <a className="sign-in-credit" href="https://science.nasa.gov/earth/earth-observatory/"
      target="_blank" rel="noreferrer">影像 · NASA Earth Observatory</a>
  </main>;
}
