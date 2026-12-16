import {lazy, Suspense} from 'react';
import {createRoot} from 'react-dom/client';
import {Access} from './Access';
import {copy} from './copy';
import './style.css';

const Workspace = lazy(() => import('./main').then(module => ({default: module.Workspace})));

createRoot(document.getElementById('root')!).render(
  <Access renderWorkspace={(identity, accountMenu) => (
    <Suspense fallback={<main className="access-page"><section className="access-card"><p role="status">{copy.openingWorkspace}</p></section></main>}>
      <Workspace key={identity?.id ?? 'local'} identity={identity} accountMenu={accountMenu} />
    </Suspense>
  )} />,
);
