import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const apiTarget = (env.VITE_API_URL || 'http://localhost:8000').replace('localhost', '127.0.0.1');

  return {
    plugins: [
      react(),
      {
        name: 'kce-portal-root-redirect',
        configureServer(server) {
          server.middlewares.use((req, res, next) => {
            if (req.url === '/' || req.url === '/index.html') {
              res.writeHead(302, { Location: '/chat' });
              res.end();
              return;
            }
            if (req.url === '/react' || req.url.startsWith('/react?')) {
              req.url = '/index.html';
            }
            next();
          });
        },
      },
    ],
    server: {
      host: '0.0.0.0',
      port: 5173,
      strictPort: true,
      proxy: {
        '/api': {
          target: apiTarget,
          changeOrigin: false,
          xfwd: true,
        },
        '/login': {
          target: apiTarget,
          changeOrigin: false,
          xfwd: true,
        },
        '/logout': {
          target: apiTarget,
          changeOrigin: false,
          xfwd: true,
        },
        '/chat': {
          target: apiTarget,
          changeOrigin: false,
          xfwd: true,
        },
        '/test': {
          target: apiTarget,
          changeOrigin: false,
          xfwd: true,
        },
        '/dashboard': {
          target: apiTarget,
          changeOrigin: false,
          xfwd: true,
        },
        '/static': {
          target: apiTarget,
          changeOrigin: false,
          xfwd: true,
        },
        '/docs': {
          target: apiTarget,
          changeOrigin: false,
          xfwd: true,
        },
        '/openapi.json': {
          target: apiTarget,
          changeOrigin: false,
          xfwd: true,
        },
      },
    },
  };
});
