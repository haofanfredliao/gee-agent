import {useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties} from 'react';
import type {loginThemes} from './loginImagery';
import {compactPetal, cubicPath, expandedPetal, petalEase, PETAL_MOTION_MS, SECTOR_ANGLE, SECTOR_FEATHER,
  type OpenSector, type Point, type StageGeometry} from './signInGeometry';

const FIRST_PHOTO_MS = 1800;
const PHOTO_HOLD_MS = 3300;

function usePetalPath(points: Point[], still: boolean) {
  const clipped = useRef<SVGPathElement>(null);
  const shadow = useRef<SVGPathElement>(null);
  const drawn = useRef(points);
  const cssPath = useRef(CSS.supports('d', 'path("M 0 0 L 1 1")'));

  useLayoutEffect(() => {
    if (cssPath.current) return;
    const start = drawn.current;
    function draw(current: Point[]) {
      drawn.current = current;
      const path = cubicPath(current);
      clipped.current?.setAttribute('d', path);
      shadow.current?.setAttribute('d', path);
    }
    if (still || start === points) {
      draw(points);
      return;
    }

    const startTime = performance.now();
    let frameId: number;
    function frame(now: number) {
      const time = Math.min(1, (now - startTime) / PETAL_MOTION_MS);
      if (time >= 1) {
        draw(points);
        return;
      }
      const progress = petalEase(time);
      draw(points.map(([x, y], index) => [start[index][0] + (x - start[index][0]) * progress,
        start[index][1] + (y - start[index][1]) * progress]));
      frameId = requestAnimationFrame(frame);
    }
    draw(start);
    frameId = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(frameId);
  }, [points, still]);
  return {clipped, shadow, cssPath: cssPath.current};
}

export function SignInPetal({theme, index, geometry, sector, isOpen, underlay, still, fold, stack, weave, foregroundMask}: {
  theme: (typeof loginThemes)[number]; index: number; geometry: StageGeometry; sector: OpenSector;
  isOpen: boolean; underlay: boolean; still: boolean; fold: string; stack: number; weave: boolean; foregroundMask: string;
}) {
  const id = useId();
  const [loaded, setLoaded] = useState<boolean[]>([]);
  const [photo, setPhoto] = useState(0);
  const canCycle = loaded.filter(Boolean).length === theme.photos.length;
  const visible = !still && loaded[photo] ? photo : loaded.findIndex(Boolean);

  useEffect(() => {
    if (!isOpen || still || !canCycle) return;
    let cycle = 0;
    const advance = () => setPhoto(current => (current + 1) % theme.photos.length);
    const first = window.setTimeout(() => {
      advance();
      cycle = window.setInterval(advance, PHOTO_HOLD_MS);
    }, FIRST_PHOTO_MS);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(cycle);
    };
  }, [isOpen, still, canCycle, theme.photos.length]);

  const {x, y, width, height, scale, radius} = geometry;
  const angle = index * SECTOR_ANGLE;
  const {center, sweep} = sector;
  const points = useMemo(() => isOpen ? expandedPetal(geometry, {center, sweep}) : compactPetal(geometry, angle),
    [geometry, angle, center, sweep, isOpen]);
  const shape = cubicPath(points);
  const {clipped, shadow, cssPath} = usePetalPath(points, still);
  const style = {
    zIndex: isOpen ? 1 : underlay ? 0 : stack + 1,
    '--petal-shape': cssPath ? `path("${shape}")` : undefined,
    '--petal-fold': fold,
    '--sector-start': `${center - sweep / 2}deg`,
    '--sector-width': `${sweep}deg`,
    '--sector-feather': `${SECTOR_FEATHER}deg`,
    '--sector-solid-end': `${sweep - SECTOR_FEATHER}deg`,
  } as CSSProperties;
  const clip = `url(#${id}-clip)`;
  const seam = weave ? `url(#${id}-seam)` : undefined;
  return <svg className={`sign-in-petal-layer${isOpen ? ' is-open' : ''}${underlay ? ' is-underlay' : ''}${visible >= 0 ? ' has-photo' : ''}`}
    viewBox={`0 0 ${width} ${height}`} style={style} data-theme={theme.name}
    data-path-mode={cssPath ? 'css' : 'attribute'}>
    <defs>
      <clipPath id={`${id}-clip`} clipPathUnits="userSpaceOnUse">
        <path ref={clipped} className="sign-in-shape" d={shape} />
      </clipPath>
      {weave && <mask id={`${id}-seam`} x={0} y={0} width={width} height={height} maskUnits="userSpaceOnUse">
        <rect width={width} height={height} fill="white"/>
        <path fill="black" d={cubicPath(compactPetal(geometry, 4 * SECTOR_ANGLE))}/>
      </mask>}
      <radialGradient id={`${id}-color`} gradientUnits="userSpaceOnUse" cx={x} cy={y} r={scale * 92}>
        <stop stopColor={theme.light}/><stop offset="1" stopColor={theme.color}/>
      </radialGradient>
      <radialGradient id={`${id}-tint`} gradientUnits="userSpaceOnUse" cx={x} cy={y} r={radius}>
        <stop stopColor={theme.color} stopOpacity=".44"/>
        <stop offset=".35" stopColor={theme.color} stopOpacity=".30"/>
        <stop offset="1" stopColor={theme.color} stopOpacity=".20"/>
      </radialGradient>
    </defs>
    <g mask={seam}>
      <path ref={shadow} className="sign-in-shape sign-in-petal-shadow" d={shape} fill={theme.color}/>
      <g clipPath={clip} mask={isOpen ? foregroundMask : undefined}>
        {theme.photos.map((src, frame) => <image key={src} href={src} width={width} height={height}
          preserveAspectRatio="xMidYMid slice"
          className={`sign-in-photo${frame === visible ? ' is-visible' : ''}`} data-ready={Boolean(loaded[frame])}
          onLoad={() => setLoaded(current => {
            if (current[frame]) return current;
            const next = [...current];
            next[frame] = true;
            return next;
          })} />)}
        <rect className="sign-in-petal-color" width={width} height={height} fill={`url(#${id}-color)`}/>
        <rect className="sign-in-petal-tint" width={width} height={height} fill={`url(#${id}-tint)`}/>
      </g>
    </g>
  </svg>;
}
