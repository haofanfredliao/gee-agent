import type {StyleMode} from '../api';

export interface BrandThemeRow {
  id: 'ocean' | 'vegetation' | 'desert' | 'urban' | 'glacier';
  label: string;
  /** 5-step light -> dark ladder derived from NADIR earth-mark.svg brand primaries */
  shades: [string, string, string, string, string];
}

export const NADIR_BRAND_MATRIX: BrandThemeRow[] = [
  {id: 'ocean', label: '海洋蓝', shades: ['#DBEAFE', '#8AB4DC', '#0F4C81', '#0B3B66', '#072442']},
  {id: 'vegetation', label: '植被绿', shades: ['#DCFCE7', '#7ED6A8', '#1E9E63', '#157649', '#0D4A2E']},
  {id: 'desert', label: '沙漠橙', shades: ['#FEF3C7', '#F2C97E', '#E09F3E', '#B4761F', '#784A0E']},
  {id: 'urban', label: '城市灰', shades: ['#F1F5F9', '#CBD5E1', '#6C7A89', '#3E4C59', '#0B111A']},
  {id: 'glacier', label: '冰川青', shades: ['#E0F7FE', '#A6E8FA', '#6AD4F5', '#0EA5E9', '#0369A1']},
];

export const NADIR_BRAND_PRIMARIES = NADIR_BRAND_MATRIX.map(row => row.shades[2]);

export interface RampOption {
  mode: StyleMode;
  label: string;
  group: 'brand' | 'analysis';
  colors: string[];
}

export const RASTER_RAMP_OPTIONS: RampOption[] = [
  {mode: 'ocean', label: '海洋蓝', group: 'brand', colors: NADIR_BRAND_MATRIX[0].shades},
  {mode: 'vegetation', label: '植被绿', group: 'brand', colors: NADIR_BRAND_MATRIX[1].shades},
  {mode: 'desert', label: '沙漠橙', group: 'brand', colors: NADIR_BRAND_MATRIX[2].shades},
  {mode: 'urban', label: '城市灰', group: 'brand', colors: NADIR_BRAND_MATRIX[3].shades},
  {mode: 'glacier', label: '冰川青', group: 'brand', colors: NADIR_BRAND_MATRIX[4].shades},
  {mode: 'diverging', label: '发散（蓝-白-红）', group: 'analysis', colors: ['#2166AC', '#67A9CF', '#F7F7F7', '#EF8A62', '#B2182B']},
  {mode: 'heat', label: '热力色带', group: 'analysis', colors: ['#181041', '#781E74', '#D44354', '#FA9A45', '#FFFFB5']},
  {mode: 'terrain', label: '地形色带', group: 'analysis', colors: ['#223C63', '#338562', '#A4BD73', '#D2AD79', '#F6F3EE']},
  {mode: 'sequential', label: '顺序色带', group: 'analysis', colors: ['#332288', '#4477AA', '#55B9AD', '#D6DB75', '#F6E8A5']},
  {mode: 'gray', label: '经典灰度', group: 'analysis', colors: ['#171A20', '#8B95A5', '#F5F7FA']},
  {mode: 'original', label: '原始显示', group: 'analysis', colors: []},
];

export function rampColorsFor(mode: StyleMode, reverse = false): string[] {
  const found = RASTER_RAMP_OPTIONS.find(item => item.mode === mode)?.colors ?? [];
  return reverse ? [...found].reverse() : found;
}
