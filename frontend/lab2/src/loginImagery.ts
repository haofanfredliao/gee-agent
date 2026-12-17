import bahamas from './assets/login/bahamas.webp';
import oman from './assets/login/oman.webp';
import amazon from './assets/login/amazon.webp';
import kansas from './assets/login/kansas.webp';
import namib from './assets/login/namib.webp';
import colorado from './assets/login/colorado.webp';
import newYork from './assets/login/new-york.webp';
import dubai from './assets/login/dubai.webp';
import greenland from './assets/login/greenland.webp';
import petermann from './assets/login/petermann.webp';

export const loginThemes = [
  {name: '海洋', color: '#0F4C81', light: '#3970A2', photos: [bahamas, oman]},
  {name: '植被', color: '#1E9E63', light: '#48B47E', photos: [amazon, kansas]},
  {name: '沙漠', color: '#E09F3E', light: '#EBB863', photos: [namib, colorado]},
  {name: '城市', color: '#6C7A89', light: '#8896A8', photos: [newYork, dubai]},
  {name: '冰川', color: '#6AD4F5', light: '#93E4FA', photos: [greenland, petermann]},
] as const;
