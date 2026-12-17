import type {ButtonHTMLAttributes} from 'react';

const paths = {
  navigate: 'M8 13V6a1.5 1.5 0 0 1 3 0v5-7a1.5 1.5 0 0 1 3 0v7-6a1.5 1.5 0 0 1 3 0v7-4a1.5 1.5 0 0 1 3 0v7a7 7 0 0 1-7 7h-1a5 5 0 0 1-4-2l-4-5a2 2 0 0 1 3-2l1 1',
  inspect: 'M12 2v4m0 12v4M2 12h4m12 0h4 M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
  point: 'M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 1 1 16 0z M12 10m-2 0a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
  line: 'm3 18 6-8 5 3 7-9 M3 18h.01M9 10h.01M14 13h.01M21 4h.01',
  polygon: 'M3 4l7 5 10-5-3 15H6z',
  rectangle: 'M4 5h16v14H4z',
  layers: 'm12 3 9 5-9 5-9-5z M3 12l9 5 9-5 M3 16l9 5 9-5',
  edit: 'm4 18-1 3 3-1L20 6a2 2 0 0 0-3-3L4 16z M15 5l4 4',
  style: 'M12 3a9 9 0 1 0 0 18h1a2 2 0 0 0 1-3.7 1.4 1.4 0 0 1 .7-2.6h2.8a3.5 3.5 0 0 0 3.5-3.5C21 6.6 17 3 12 3z M7.5 12h.01M10 7.5h.01M15 7.5h.01M17.5 11h.01',
  bands: 'M3 7h18M3 12h18M3 17h18M8 5v4m8 1v4m-6 1v4',
  fit: 'M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5M9 9h6v6H9z',
  lock: 'M7 11V7a5 5 0 0 1 10 0v4 M5 11h14v10H5z M12 15v2',
  unlock: 'M7 11V7a5 5 0 0 1 9-3 M5 11h14v10H5z M12 15v2',
  close: 'm6 6 12 12M6 18 18 6',
  back: 'M19 12H5m6-6-6 6 6 6',
  add: 'M12 5v14M5 12h14',
  collapse: 'm9 6 6 6-6 6',
  trash: 'M4 6h16M9 6V3h6v3M6 6l1 14h10l1-14 M10 10v6m4-6v6',
  attach: 'M7 17 17 7M9 7h8v8',
  more: 'M4 12h.01M12 12h.01M20 12h.01',
  account: 'M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z M4 21v-2a5 5 0 0 1 5-5h6a5 5 0 0 1 5 5v2',
  logout: 'M10 4H5v16h5 M9 12h12 m-4-4 4 4-4 4',
} as const;

export function Icon({name}: {name: keyof typeof paths}) {
  return <svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor"
    strokeWidth={name === 'more' ? 3 : 1.65} strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>;
}

export function IconButton({name, label, className = '', ...props}: ButtonHTMLAttributes<HTMLButtonElement> &
  {name: keyof typeof paths; label: string}) {
  return <button {...props} type="button" className={`icon ${className}`} title={label} aria-label={label}>
    <Icon name={name} />
  </button>;
}
