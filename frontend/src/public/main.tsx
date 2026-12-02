// Showcase (0284): the public build's entry. `vite build --mode public` swaps index.html's /src/main.tsx for this file,
// so the app's routes, its /api clients, settings and the Mark X lab are never imported and never bundled.
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '../index.css'
import { PublicApp } from './PublicApp'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <PublicApp />
  </StrictMode>,
)
