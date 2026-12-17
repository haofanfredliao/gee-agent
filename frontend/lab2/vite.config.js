import { defineConfig } from 'vite';
import { copy } from './src/copy.ts';

export default defineConfig({
  base: './',
  plugins: [{
    name: 'product-title',
    transformIndexHtml: html => html.replace('__PRODUCT_NAME__', copy.productName),
  }],
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
});
