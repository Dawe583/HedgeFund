import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import './fund.css'
import App from './App.tsx'
import { followTheme } from './themeRoot.ts'
import { registerPwa } from './registerPwa.ts'

// index.html chose the theme before the first paint; from here on it follows
// the system and the reader's choice.
followTheme()
if (new URLSearchParams(window.location.search).get("kiosk") === "1") document.body.classList.add("kiosk");

registerPwa()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
