import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { resolve } from 'node:path';

const backend = `127.0.0.1:${process.env.DEPLOY_PORT || 18527}`;

export default defineConfig({
  root: 'frontend',
  base: '/static/react/',
  plugins: [react()],
  build: {
    outDir: '../static/react',
    emptyOutDir: true,
    rollupOptions: {
      input: resolve(__dirname, 'frontend/index.html'),
      output: {
        entryFileNames: 'app.js',
        chunkFileNames: 'chunks/[name]-[hash].js',
        assetFileNames: (assetInfo) => (
          assetInfo.name && assetInfo.name.endsWith('.css')
            ? 'app.css'
            : 'assets/[name]-[hash][extname]'
        )
      }
    }
  },
  server: {
    proxy: {
      '/api': { target: `http://${backend}`, changeOrigin: true },
      '/static': { target: `http://${backend}`, changeOrigin: true },
      '/socket.io': {
        target: `ws://${backend}`,
        changeOrigin: true,
        ws: true
      }
    }
  }
});
