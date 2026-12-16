import mark from './assets/earth-mark.svg';

export function BrandMark({running = false}: {running?: boolean}) {
  return <img className="brand-mark" data-running={running} src={mark} alt="" width={36} height={36} />;
}
