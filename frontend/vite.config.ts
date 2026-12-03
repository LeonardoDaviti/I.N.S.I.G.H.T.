import { defineConfig, loadEnv, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'

// The dev server answers only localhost and raw IPs unless more host names are allowed:
// VITE_ALLOWED_HOSTS, comma separated (".example.net" allows every subdomain), from the
// environment, frontend/.env or the repo's .env. Empty or unset: Vite's default.
function allowedHosts(mode: string): string[] {
  const env = {
    ...loadEnv(mode, path.resolve(__dirname, '..'), ''),
    ...loadEnv(mode, __dirname, ''),
    ...process.env,
  }
  return (env.VITE_ALLOWED_HOSTS ?? '').split(',').map((h) => h.trim()).filter(Boolean)
}

// Showcase (0284): `vite build --mode public` points index.html at the public entry, so nothing private is imported,
// adds noindex (and the Web Analytics beacon when VITE_SHOWCASE_ANALYTICS_TOKEN is set at build time), takes its
// static files (robots.txt, _headers, sample data/) from public-data/ and writes to dist-public/.
function publicEntry(mode: string): Plugin {
  const env = { ...loadEnv(mode, path.resolve(__dirname, '..'), 'VITE_'), ...loadEnv(mode, __dirname, 'VITE_'), ...process.env }
  const beaconId = (env.VITE_SHOWCASE_ANALYTICS_TOKEN ?? '').replace(/[^A-Za-z0-9]/g, '')
  const beacon = beaconId
    ? `\n    <script defer src="https://static.cloudflareinsights.com/beacon.min.js" data-cf-beacon='{"token": "${beaconId}"}'></script>`
    : ''
  return {
    name: 'showcase-public-entry',
    // 'pre': before Vite reads the page's script tags, else the private entry is bundled.
    transformIndexHtml: {
      order: 'pre',
      handler: (html) =>
        html
          .replace('/src/main.tsx', '/src/public/main.tsx')
          .replace('<title>INSIGHT</title>', '<title>INSIGHT Showcase</title>')
          .replace('<head>', '<head>\n    <meta name="robots" content="noindex, nofollow" />')
          .replace('</head>', `${beacon}\n  </head>`),
    },
  }
}

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  // tailwind.config.cjs reads this to scan only src/public and index.html (a smaller stylesheet).
  if (mode === 'public') process.env.INSIGHT_SHOWCASE_BUILD = '1'
  return {
  plugins: mode === 'public' ? [react(), publicEntry(mode)] : [react()],
  publicDir: mode === 'public' ? 'public-data' : 'public',
  // dist/.vite/manifest.json: the bundle check (scripts/bundle-check.mjs) reads the chunk graph from it.
  build: mode === 'public' ? { outDir: 'dist-public' } : {
    manifest: true,
  },
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    host: "0.0.0.0",
    port: 5173,
    allowedHosts: allowedHosts(mode),
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
        secure: false,
  // Increase timeouts to accommodate longer backend processing (e.g., Telegram throttling)
  // Values are in milliseconds and are passed to http-proxy
  timeout: 180000,        // socket inactivity timeout (3 minutes)
  proxyTimeout: 180000,   // upstream response timeout (3 minutes)
      },
    },
  },
  }
})
